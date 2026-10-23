"""真实 UpdateRuntime 的启动检查回归；仅使用内存客户端和延迟门，不导入 main。"""
import asyncio
import json
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'source'))
import update_runtime as runtime


class FixtureClient:
    def __init__(self, source, current, directory, *, share_source=None):
        self.source = source
        self.value = dict(state='idle', busy=False, available=False)
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.calls = 0
        self.cancel_calls = 0
        self.failure = None
        self.result = 'available'

    def status(self):
        return dict(self.value)

    async def check(self):
        self.calls += 1
        self.value.update(state='checking', busy=True)
        self.started.set()
        try:
            await self.release.wait()
            if self.failure:
                raise self.failure
            self.value.update(state=self.result, available=self.result == 'available')
        finally:
            self.value['busy'] = False

    def cancel(self):
        self.cancel_calls += 1


class StartupCheckTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.sleeps = asyncio.Queue()
        # 只替换运行时模块使用的 sleep，不干扰 unittest 或其它 asyncio 使用者。
        clock = types.SimpleNamespace(**vars(asyncio))
        clock.sleep = self.sleep_gate
        for patch in (mock.patch.object(runtime.updater, 'UpdateClient', FixtureClient),
                      mock.patch.object(runtime, 'asyncio', clock),
                      mock.patch.object(runtime, 'boot_log')):
            patch.start()
            self.addCleanup(patch.stop)
        self.rt = self.make_runtime()

    def make_runtime(self, enabled=True):
        rt = runtime.UpdateRuntime(types.SimpleNamespace(_sessions={}), self.temp.name,
                                   {'auto_update_check': enabled}, lambda: '2.10.2026.1013',
                                   lambda: None, lambda: None)
        self.addAsyncCleanup(rt.close)
        return rt

    async def sleep_gate(self, delay):
        gate = asyncio.Event()
        self.sleeps.put_nowait((delay, gate))
        await gate.wait()

    async def next_sleep(self, expected):
        delay, gate = await asyncio.wait_for(self.sleeps.get(), 1)
        self.assertEqual(delay, expected)
        return gate

    async def start_delay(self, rt=None):
        rt = rt or self.rt
        rt.start()
        task = rt._auto_task
        rt.start()
        self.assertIs(rt._auto_task, task)
        return await self.next_sleep(3.0)

    async def begin_check(self):
        gate = await self.start_delay()
        self.assertEqual(self.rt.status()['startup_check'], 'pending')
        self.assertFalse(self.rt.status()['busy'])
        self.assertEqual(self.rt.client.calls, 0)
        gate.set()
        await asyncio.wait_for(self.rt.client.started.wait(), 1)
        self.assertEqual(self.rt.status()['startup_check'], 'checking')
        self.assertTrue(self.rt.status()['busy'])
        self.assertEqual(self.rt.client.calls, 1)

    async def finish_check(self, expected):
        self.rt.client.release.set()
        interval = await self.next_sleep(24 * 60 * 60)
        self.assertEqual(self.rt.status()['startup_check'], expected)
        self.assertFalse(self.rt.status()['busy'])
        self.assertFalse(self.rt._auto_task.done())
        return interval

    async def test_pending_visible_before_start_and_service(self):
        self.assertIsNone(self.rt._auto_task)
        self.assertFalse(self.rt._installed)
        status = self.rt.status()
        self.assertEqual(status['startup_check'], 'pending')
        self.assertEqual(status['state'], 'idle')
        self.assertFalse(status['busy'])
        response = await self.rt._get_status(None)
        self.assertEqual(json.loads(response.body)['data']['startup_check'], 'pending')
        self.assertEqual(self.rt.client.calls, 0)

    async def test_delay_checking_then_done_available(self):
        await self.begin_check()
        await self.finish_check('done')
        self.assertEqual(self.rt.status()['state'], 'available')
        self.assertTrue(self.rt.status()['available'])

    async def test_done_current(self):
        self.rt.client.result = 'current'
        await self.begin_check()
        await self.finish_check('done')
        self.assertFalse(self.rt.status()['available'])

    async def test_network_failure_is_error_not_task_success(self):
        self.rt.client.failure = OSError('模拟网络不可达')
        await self.begin_check()
        await self.finish_check('error')
        self.assertEqual(self.rt.status()['state'], 'error')
        self.assertIsNone(self.rt._client_task.exception())
        runtime.boot_log.assert_called_once()

    async def test_client_reported_error_without_exception(self):
        self.rt.client.result = 'error'
        await self.begin_check()
        await self.finish_check('error')

    async def test_disabled_at_initialization_is_skipped(self):
        rt = self.make_runtime(enabled=False)
        self.assertEqual(rt.status()['startup_check'], 'skipped')
        self.assertFalse(rt.status()['busy'])
        gate = await self.start_delay(rt)
        gate.set()
        await self.next_sleep(rt.auto_interval)
        self.assertEqual(rt.client.calls, 0)
        self.assertEqual(rt.status()['startup_check'], 'skipped')

    async def test_disabled_during_delay_is_skipped(self):
        gate = await self.start_delay()
        self.rt.settings['auto_update_check'] = False
        gate.set()
        await self.next_sleep(self.rt.auto_interval)
        self.assertEqual(self.rt.status()['startup_check'], 'skipped')
        self.assertEqual(self.rt.client.calls, 0)
        self.assertFalse(self.rt.status()['busy'])

    async def test_initial_busy_is_skipped_without_replacing_client_task(self):
        self.rt._launch_client('check')
        task = self.rt._client_task
        await asyncio.wait_for(self.rt.client.started.wait(), 1)
        gate = await self.start_delay()
        gate.set()
        await self.next_sleep(self.rt.auto_interval)
        self.assertEqual(self.rt.status()['startup_check'], 'skipped')
        self.assertTrue(self.rt.status()['busy'])
        self.assertIs(self.rt._client_task, task)
        self.assertEqual(self.rt.client.calls, 1)
        self.rt.client.release.set()
        await task

    async def test_downloaded_is_skipped_without_check(self):
        self.rt.client.value.update(state='downloaded', available=True)
        gate = await self.start_delay()
        gate.set()
        await self.next_sleep(self.rt.auto_interval)
        self.assertEqual(self.rt.status()['startup_check'], 'skipped')
        self.assertEqual(self.rt.status()['state'], 'downloaded')
        self.assertFalse(self.rt.status()['busy'])
        self.assertEqual(self.rt.client.calls, 0)

    async def test_close_before_start_is_terminal(self):
        await self.rt.close()
        self.assertEqual(self.rt.status()['startup_check'], 'skipped')
        self.rt.start()
        self.assertIsNone(self.rt._auto_task)

    async def test_close_before_auto_task_runs_is_terminal(self):
        self.rt.start()
        await self.rt.close()
        self.assertEqual(self.rt.status()['startup_check'], 'skipped')
        self.assertTrue(self.rt._auto_task.done())
        self.assertEqual(self.rt.client.calls, 0)

    async def test_close_during_delay_is_terminal(self):
        await self.start_delay()
        await self.rt.close()
        self.assertEqual(self.rt.status()['startup_check'], 'skipped')
        self.assertFalse(self.rt.status()['busy'])

    async def test_close_during_check_is_terminal(self):
        await self.begin_check()
        await self.rt.close()
        self.assertEqual(self.rt.status()['startup_check'], 'error')
        self.assertFalse(self.rt.status()['busy'])
        self.assertTrue(self.rt._client_task.done())
        self.assertTrue(self.rt._auto_task.done())
        self.assertEqual(self.rt.client.cancel_calls, 1)

    async def test_cancel_client_is_terminal_and_daily_task_survives(self):
        await self.begin_check()
        self.rt._client_task.cancel()
        await self.next_sleep(self.rt.auto_interval)
        self.assertEqual(self.rt.status()['startup_check'], 'error')
        self.assertEqual(self.rt.status()['state'], 'cancelled')
        self.assertFalse(self.rt.status()['busy'])
        self.assertFalse(self.rt._auto_task.done())

    async def test_cancel_request_is_immediately_terminal(self):
        await self.begin_check()
        request = types.SimpleNamespace(json=mock.AsyncMock(return_value={}))
        response = await self.rt._post_cancel(request)
        self.assertEqual(json.loads(response.body)['data']['startup_check'], 'error')
        await self.next_sleep(self.rt.auto_interval)
        self.assertEqual(self.rt.status()['startup_check'], 'error')

    async def test_cancel_auto_during_delay_is_terminal(self):
        await self.start_delay()
        self.rt._auto_task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await self.rt._auto_task
        self.assertEqual(self.rt.status()['startup_check'], 'skipped')
        self.assertEqual(self.rt.client.calls, 0)

    async def test_cancel_auto_during_check_is_terminal_without_cancelling_client(self):
        await self.begin_check()
        self.rt._auto_task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await self.rt._auto_task
        self.assertEqual(self.rt.status()['startup_check'], 'error')
        self.assertFalse(self.rt._client_task.done())
        self.assertTrue(self.rt.status()['busy'])
        self.rt.client.release.set()
        await self.rt._client_task
        self.assertEqual(self.rt.status()['startup_check'], 'error')

    async def test_cancel_auto_before_first_execution_is_terminal(self):
        self.rt.start()
        self.rt._auto_task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await self.rt._auto_task
        self.assertEqual(self.rt.status()['startup_check'], 'skipped')

    async def test_auto_exception_is_terminal(self):
        gate = await self.start_delay()
        with mock.patch.object(self.rt, '_launch_client', side_effect=RuntimeError('启动失败')):
            gate.set()
            with self.assertRaisesRegex(RuntimeError, '启动失败'):
                await self.rt._auto_task
        self.assertEqual(self.rt.status()['startup_check'], 'error')

    async def test_daily_check_does_not_reset_done(self):
        await self.begin_check()
        interval = await self.finish_check('done')
        self.rt.client.started.clear()
        self.rt.client.release.clear()
        interval.set()
        await asyncio.wait_for(self.rt.client.started.wait(), 1)
        self.assertEqual(self.rt.client.calls, 2)
        self.assertEqual(self.rt.status()['startup_check'], 'done')
        self.assertTrue(self.rt.status()['busy'])
        await self.finish_check('done')

    async def test_daily_success_does_not_reset_startup_error(self):
        self.rt.client.failure = OSError('模拟网络故障')
        await self.begin_check()
        interval = await self.finish_check('error')
        self.rt.client.failure = None
        interval.set()
        await self.next_sleep(self.rt.auto_interval)
        self.assertEqual(self.rt.client.calls, 2)
        self.assertEqual(self.rt.status()['state'], 'available')
        self.assertEqual(self.rt.status()['startup_check'], 'error')

    async def test_reenable_daily_check_does_not_reset_skipped(self):
        gate = await self.start_delay()
        self.rt.settings['auto_update_check'] = False
        gate.set()
        interval = await self.next_sleep(self.rt.auto_interval)
        self.assertEqual(self.rt.status()['startup_check'], 'skipped')
        self.rt.settings['auto_update_check'] = True
        self.rt.client.release.set()
        interval.set()
        await self.next_sleep(self.rt.auto_interval)
        self.assertEqual(self.rt.client.calls, 1)
        self.assertEqual(self.rt.status()['startup_check'], 'skipped')
        self.assertEqual(self.rt.status()['state'], 'available')


if __name__ == '__main__':
    unittest.main()

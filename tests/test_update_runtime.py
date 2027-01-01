"""仅使用 loopback HTTP、Fake SSH 和 mock 交接，不连接 NAS、不启动 GUI/EXE。"""
import asyncio
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest import mock

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer, make_mocked_request

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'source'))
import update_runtime as runtime


class FakeConnection:
    def __init__(self, events):
        self.events = events
        self.closed = False
        self.failure = None

    def is_closed(self):
        return self.closed

    async def wait_closed(self):
        self.events.append('wait_closed')
        if self.failure:
            raise self.failure
        self.closed = True


class FakeSession:
    def __init__(self, events):
        self.conn = FakeConnection(events)
        self.restore_job = {}
        self.balance = {'ok': True, 'state': 'none'}
        self.balance_calls = []

    async def btrfs_balance_status(self, mount):
        self.balance_calls.append(mount)
        if isinstance(self.balance, Exception):
            raise self.balance
        return dict(self.balance)


class FakeManager:
    def __init__(self, events):
        self.events = events
        self._sessions = {'s1': FakeSession(events)}
        self.close_calls = 0
        self.failure = None

    async def close_all(self):
        self.events.append('close_all')
        self.close_calls += 1
        if self.failure:
            raise self.failure
        for session in self._sessions.values():
            session.conn = None
        self._sessions.clear()


class FakeClient:
    def __init__(self, source, current, directory, *, share_source=None):
        self.share_source = share_source
        self.source = source
        self.current = current
        self.directory = directory
        self.manifest = {'version': '2.11'}
        self.downloaded_path = None
        self.value = dict(busy=False, state='idle', message='尚未检查更新',
                          progress=0.0, available=True)
        self.hold = None
        self.started = asyncio.Event()
        self.failure = None
        self.calls = []
        self.cancel_calls = 0
        self.cancel_cleanup = None

    def status(self):
        return dict(self.value)

    def cancel(self):
        self.cancel_calls += 1

    async def operate(self, name):
        self.calls.append(name)
        self.value.update(busy=True, state=name + 'ing')
        self.started.set()
        try:
            if self.hold:
                await self.hold.wait()
            if self.failure:
                raise self.failure
            self.value.update(state='available' if name == 'check' else 'downloaded',
                              progress=1.0)
        except asyncio.CancelledError:
            if self.cancel_cleanup:
                await self.cancel_cleanup.wait()
            raise
        finally:
            self.value['busy'] = False

    async def check(self):
        await self.operate('check')

    async def download(self):
        await self.operate('download')


class RuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.events = []
        self.manager = FakeManager(self.events)
        self.session = self.manager._sessions['s1']
        self.connection = self.session.conn
        self.logs = mock.Mock()
        self.patches = [mock.patch.object(runtime.updater, 'UpdateClient', FakeClient),
                        mock.patch.object(runtime, 'boot_log', self.logs),
                        mock.patch.object(runtime.updater, 'prepare_handoff',
                                          side_effect=self.prepare),
                        mock.patch.object(runtime.updater, 'wait_ready', side_effect=self.ready),
                        mock.patch.object(runtime.updater, 'commit_handoff', side_effect=self.commit)]
        for patch in self.patches:
            patch.start()
            self.addCleanup(patch.stop)
        self.settings = {'auto_update_check': False}
        self.rt = runtime.UpdateRuntime(self.manager, self.temp.name, self.settings,
                                        lambda: '2.10.2026.1013', self.flush, self.exit,
                                        drain_timeout=0.1, connection_timeout=0.1,
                                        exit_delay=0.001)
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.handler_cancelled = False
        self.balance_body = {'ok': True, 'data': {'ok': True, 'state': 'running'}}
        self.app = web.Application()
        self.rt.install(self.app)
        for method, path, handler in (
                ('GET', '/api/files/list', self.slow),
                ('GET', '/api/device/info', self.ok),
                ('POST', '/api/files/upload/begin', self.ok),
                ('POST', '/api/files/upload/cancel', self.ok),
                ('POST', '/api/files/upload', self.slow),
                ('POST', '/api/sessions', self.slow),
                ('GET', '/api/sessions', self.ok),
                ('GET', '/ws/terminal', self.ok),
                ('POST', '/api/btrfs/balance/start', self.balance_response),
                ('GET', '/api/btrfs/balance/status', self.balance_response),
                ('GET', '/api/btrfs/overview', self.balance_response)):
            self.app.router.add_route(method, path, handler)
        self.http = TestClient(TestServer(self.app, host='127.0.0.1'))
        await self.http.start_server()
        self.addAsyncCleanup(self.http.close)
        self.addAsyncCleanup(self.rt.close)
        self.origin = str(self.http.make_url('/').origin())

    def prepare(self, *args, preflight=False):
        self.events.append('probe' if preflight else 'prepare')
        self.assertEqual(args, (sys.executable, self.rt.client.downloaded_path,
                                self.rt.client.manifest, Path(self.temp.name),
                                self.rt.client.source))
        return runtime.updater.Handoff('job.json', 'ready.json', mock.Mock(poll=lambda: None))

    def ready(self, job, *, handoff):
        self.assertEqual(job, 'job.json')
        self.events.append('ready')
        return True

    def commit(self, job):
        self.assertEqual(job, 'job.json')
        self.events.append('commit')

    def flush(self):
        self.events.append('flush')

    def exit(self):
        self.events.append('exit')

    async def ok(self, request):
        return web.json_response({'ok': True})

    async def slow(self, request):
        self.entered.set()
        try:
            await self.release.wait()
            return await self.ok(request)
        except asyncio.CancelledError:
            self.handler_cancelled = True
            raise

    async def balance_response(self, request):
        return web.json_response(self.balance_body)

    def downloaded(self):
        path = Path(self.temp.name) / 'verified.exe'
        path.touch()
        self.rt.client.downloaded_path = str(path)
        self.rt.client.value['state'] = 'downloaded'

    async def post(self, name, body=None, headers=None):
        base = {'Origin': self.origin, 'X-Update-Token': self.rt.token,
                'Sec-Fetch-Site': 'same-origin'}
        base.update(headers or {})
        return await self.http.post('/api/update/' + name,
                                    json={} if body is None else body, headers=base)

    async def apply(self):
        self.downloaded()
        return await self.post('apply', {'confirm_disconnect': True})

    async def finish_apply(self):
        if self.rt._apply_task:
            await asyncio.wait_for(self.rt._apply_task, 2)
        if self.rt._exit_task:
            await asyncio.wait_for(self.rt._exit_task, 2)

    async def test_version_source_status_and_install(self):
        response = await self.http.get('/api/update/status', headers={'Origin': self.origin})
        data = (await response.json())['data']
        self.assertEqual(data['current'], '2.10')
        self.assertEqual(data['source'], runtime.updater.DEFAULT_SOURCE)
        self.assertEqual(data['token'], self.rt.token)
        self.assertFalse(data['preparing'])
        self.assertIn('手动终端', data['disconnect_warning'])
        self.assertEqual(response.headers['Cache-Control'], 'no-store')
        self.assertEqual(self.rt.client.directory, Path(self.temp.name) / 'updates' / 'downloads')
        with self.assertRaises(RuntimeError):
            self.rt.install(self.app)
        other = runtime.UpdateRuntime(self.manager, self.temp.name, {}, lambda: '',
                                      self.flush, self.exit)
        self.assertEqual(other.current, '2.10')
        self.assertNotEqual(other.token, self.rt.token)
        await other.close()

    async def test_csrf_origin_host_fetch_and_json(self):
        for changes in ({'X-Update-Token': 'wrong'}, {'X-Update-Token': '中文'},
                        {'Origin': 'null'}, {'Origin': self.origin + '/'},
                        {'Origin': self.origin.replace('127.0.0.1', 'localhost')},
                        {'Sec-Fetch-Site': 'same-site'}, {'Sec-Fetch-Site': 'cross-site'},
                        {'Host': 'rebind.invalid:14222'}, {'Host': '192.168.1.2:14222'},
                        {'Host': '127.0.0.1:1'}):
            with self.subTest(changes=changes):
                response = await self.post('check', headers=changes)
                self.assertEqual(response.status, 403)
                self.assertNotIn('token', (await response.json())['data'])
        response = await self.http.post('/api/update/check', json={}, headers={'Origin': self.origin})
        self.assertEqual(response.status, 403)
        response = await self.http.post('/api/update/check', data='{}',
                                        headers={'X-Update-Token': self.rt.token})
        self.assertEqual(response.status, 415)
        response = await self.http.post('/api/update/check', data='{',
                                        headers={'X-Update-Token': self.rt.token,
                                                 'Content-Type': 'application/json'})
        self.assertEqual(response.status, 400)
        self.assertEqual((await self.post('check', [])).status, 400)
        self.assertEqual(self.rt.client.calls, [])
        for headers in ({'Host': 'rebind.invalid:14222'}, {'Origin': 'null'},
                        {'Sec-Fetch-Site': 'cross-site'}):
            self.assertEqual((await self.http.get('/api/update/status', headers=headers)).status, 403)
        for site in ('none', 'same-origin'):
            response = await self.http.get('/api/update/status', headers={'Sec-Fetch-Site': site})
            self.assertEqual(response.status, 200)

    async def test_remote_non_loopback_rejected(self):
        transport = mock.Mock()
        transport.get_extra_info.side_effect = lambda name: (
            ('127.0.0.1', 14222) if name == 'sockname' else ('192.168.1.2', 3456))
        request = make_mocked_request('GET', '/api/update/status',
                                      headers={'Host': '127.0.0.1:14222'}, transport=transport)
        self.assertFalse(self.rt._same_origin(request))

    async def test_client_background_single_task_and_business_unaffected(self):
        for action in ('check', 'download'):
            with self.subTest(action=action):
                self.rt.client.started.clear()
                self.rt.client.hold = asyncio.Event()
                response = await asyncio.wait_for(self.post(action), 1)
                self.assertEqual(response.status, 202)
                self.assertTrue((await response.json())['data']['busy'])
                await self.rt.client.started.wait()
                self.assertEqual((await self.post(action)).status, 409)
                self.assertEqual((await self.http.get('/api/device/info')).status, 200)
                self.assertEqual(self.manager.close_calls, 0)
                self.rt.client.hold.set()
                await self.rt._client_task

    async def test_cancel_client_returns_before_cleanup(self):
        self.rt.client.hold = asyncio.Event()
        self.rt.client.cancel_cleanup = asyncio.Event()
        await self.post('download')
        await self.rt.client.started.wait()
        response = await asyncio.wait_for(self.post('cancel'), 0.2)
        self.assertEqual(response.status, 202)
        self.assertFalse(self.rt._client_task.done())
        self.assertEqual((await self.post('check')).status, 409)
        self.rt.client.cancel_cleanup.set()
        await self.rt._client_task
        self.assertEqual(self.rt.client.cancel_calls, 1)
        self.assertNotIn('commit', self.events)

    async def test_confirmation_is_strict(self):
        for body in ({}, {'confirm_disconnect': False}, {'confirm_disconnect': 1},
                     {'confirm_disconnect': 'true'}):
            self.assertEqual((await self.post('apply', body)).status, 400)
        self.assertEqual((await self.post('apply', {'confirm_disconnect': True})).status, 409)
        self.assertFalse(self.rt.preparing)

    async def test_active_files_drain_and_gate(self):
        # 本场景包含多次HTTP请求，不使用100ms的超时失败场景参数。
        self.rt.drain_timeout = 5.0
        request_task = asyncio.create_task(self.http.get('/api/files/list'))
        await self.entered.wait()
        self.assertEqual(len(self.rt._active), 1)
        self.assertEqual((await self.apply()).status, 202)
        self.assertTrue(self.rt.preparing)
        for method, path in (('GET', '/api/device/info'), ('GET', '/ws/terminal'),
                             ('POST', '/api/sessions'), ('POST', '/api/files/upload')):
            response = await self.http.request(method, path)
            self.assertEqual(response.status, 503)
            self.assertIn('更新', (await response.json())['message'])
        for path in ('/api/files/upload/begin', '/api/files/upload/cancel'):
            self.assertEqual((await self.http.post(path)).status, 200)
        self.assertEqual((await self.http.get('/api/sessions')).status, 200)
        self.assertEqual((await self.http.get('/api/update/status')).status, 200)
        self.assertEqual((await self.post('apply', {'confirm_disconnect': True})).status, 409)
        self.assertNotIn('prepare', self.events)
        self.release.set()
        await request_task
        await self.finish_apply()
        self.assertFalse(self.handler_cancelled)
        self.assertFalse(self.rt._active)
        self.assertEqual(self.events, ['prepare', 'ready', 'close_all', 'wait_closed',
                                       'flush', 'commit', 'exit'])
        self.assertTrue(self.rt.preparing)
        self.assertEqual((await self.post('cancel')).status, 409)
        await self.rt.close()
        self.assertTrue(self.rt.preparing)
        self.assertEqual(self.manager.close_calls, 1)

    async def test_drain_timeout_does_not_cancel_nas(self):
        request_task = asyncio.create_task(self.http.get('/api/files/list'))
        await self.entered.wait()
        await self.apply()
        await self.finish_apply()
        self.assertFalse(self.rt.preparing)
        self.assertIn('未取消', self.rt.status()['message'])
        self.assertFalse(request_task.done())
        self.assertEqual(self.events, [])
        self.release.set()
        await request_task
        self.assertFalse(self.handler_cancelled)

    async def test_handler_failure_and_all_tracked_prefixes(self):
        for name in ('files', 'snapshot', 'volume', 'bcache', 'btrfs', 'device',
                     'smart', 'services', 'lvm', 'probe'):
            request = make_mocked_request('GET', '/api/' + name)
            async def failure(req):
                self.assertEqual(len(self.rt._active), 1)
                raise RuntimeError('业务失败')
            with self.assertRaises(RuntimeError):
                await self.rt.middleware(request, failure)
            self.assertFalse(self.rt._active)
            self.assertTrue(self.rt._drained.is_set())
        self.assertTrue(self.rt._tracked(make_mocked_request('DELETE', '/api/sessions/s1')))
        self.assertFalse(self.rt._tracked(make_mocked_request('GET', '/api/sessions')))
        self.assertFalse(self.rt._tracked(make_mocked_request('POST', '/api/files/upload/cancel')))

    async def test_merge_cleaning_block_and_recovery(self):
        for state in ('merging', 'cleaning', 'error', 'unknown'):
            self.session.restore_job = {'status': state}
            self.assertEqual((await self.apply()).status, 409)
            self.assertFalse(self.rt.preparing)
            self.assertTrue(self.rt.status()['blockers'])
            self.assertEqual(self.manager.close_calls, 0)
        self.session.restore_job = {'status': 'done'}
        self.assertEqual((await self.apply()).status, 202)
        await self.finish_apply()
        self.assertIn('commit', self.events)

    async def test_balance_tracking_body_only_and_readonly_apply_checks(self):
        for state in ('running', 'active', 'paused'):
            self.balance_body = {'ok': True, 'data': {'ok': True, 'state': state}}
            calls_before = list(self.session.balance_calls)
            await self.http.get('/api/btrfs/balance/status?sid=s1&mount=/volume1')
            self.assertEqual(self.session.balance_calls, calls_before)
            self.session.balance = {'ok': True, 'state': state}
            await self.apply()
            await self.finish_apply()
            self.assertFalse(self.rt.preparing)
            self.assertEqual(self.manager.close_calls, 0)
            self.assertNotIn('prepare', self.events)
        self.session.balance = {'ok': True, 'state': 'none'}
        await self.apply()
        await self.finish_apply()
        self.assertIn('commit', self.events)
        self.assertEqual(self.session.balance_calls, ['/volume1'] * 5)

    async def test_finished_known_balance_is_checked_again(self):
        self.balance_body = {'ok': True, 'data': {'ok': True, 'state': 'done'}}
        await self.http.get('/api/btrfs/balance/status?sid=s1&mount=/volume1')
        self.session.balance = {'ok': True, 'state': 'active'}
        await self.apply()
        await self.finish_apply()
        self.assertEqual(self.session.balance_calls, ['/volume1'])
        self.assertEqual(self.manager.close_calls, 0)
        self.assertNotIn('commit', self.events)

    async def test_start_and_overview_remember_mounts(self):
        self.balance_body = {'ok': True, 'data': {'ok': True, 'msg': '已启动'}}
        await self.http.post('/api/btrfs/balance/start?sid=s1&mount=/volume1')
        self.balance_body = {'ok': True, 'data': {'ok': True, 'volumes': [
            {'mount': '/volume2', 'balance': {'state': 'paused'}},
            {'mount': '/volume3', 'balance': {'state': 'active'}}]}}
        await self.http.get('/api/btrfs/overview?sid=s1')
        self.assertEqual({key[1] for key in self.rt._balances},
                         {'/volume1', '/volume2', '/volume3'})
        self.assertEqual(self.session.balance_calls, [])
        self.assertEqual(len(self.rt.status()['blockers']), 3)

    async def test_balance_unknown_disconnected_and_error_block(self):
        await self.http.post('/api/btrfs/balance/start?sid=s1&mount=/volume1')
        for result in ({'ok': False}, {'ok': True}, {'ok': True, 'state': 'error'},
                       RuntimeError('状态不可读')):
            self.session.balance = result
            await self.apply()
            await self.finish_apply()
            self.assertFalse(self.rt.preparing)
            self.assertNotIn('commit', self.events)
        self.connection.closed = True
        await self.apply()
        await self.finish_apply()
        self.assertIn('无法确认', self.rt.status()['message'])
        self.assertEqual(self.manager.close_calls, 0)

    async def test_post_ready_rechecks_merge_and_balance(self):
        await self.http.post('/api/btrfs/balance/start?sid=s1&mount=/volume1')
        def ready(job, *, handoff):
            self.session.balance = {'ok': True, 'state': 'running'}
            return True
        with mock.patch.object(runtime.updater, 'wait_ready', side_effect=ready):
            await self.apply()
            await self.finish_apply()
        self.assertEqual(self.manager.close_calls, 0)
        self.assertNotIn('commit', self.events)
        self.session.balance = {'ok': True, 'state': 'none'}
        def merging(job, *, handoff):
            self.session.restore_job = {'status': 'merging'}
            return True
        with mock.patch.object(runtime.updater, 'wait_ready', side_effect=merging):
            await self.apply()
            await self.finish_apply()
        self.assertEqual(self.manager.close_calls, 0)
        self.assertFalse(self.rt.preparing)

    async def test_prepare_and_ready_failures_keep_old_sessions(self):
        for function, kwargs in (('prepare_handoff', {'side_effect': RuntimeError('复制失败')}),
                                 ('wait_ready', {'return_value': False}),
                                 ('wait_ready', {'side_effect': RuntimeError('助手异常')})):
            with mock.patch.object(runtime.updater, function, **kwargs):
                await self.apply()
                await self.finish_apply()
            self.assertFalse(self.rt.preparing)
            self.assertEqual(self.manager.close_calls, 0)
            self.assertIs(self.session.conn, self.connection)
            self.assertNotIn('commit', self.events)

    async def test_process_capture_failure_is_logged_and_retry_keeps_connection(self):
        error = runtime.updater._ProcessError('无法捕获进程句柄', 36932, 5)
        with mock.patch.object(runtime.updater, 'prepare_handoff', side_effect=error):
            await self.apply()
            await self.finish_apply()
        self.assertEqual(self.manager.close_calls, 0)
        self.assertIs(self.session.conn, self.connection)
        self.assertFalse(self.rt.preparing)
        self.assertFalse(self.rt._committed)
        self.logs.assert_called_with('更新交接未完成：' + str(error))
        self.assertIn('Windows 错误码 5', self.rt.status()['message'])
        await self.apply()
        await self.finish_apply()
        self.assertTrue(self.rt._committed)

    async def test_flush_failure_never_commit(self):
        self.rt.flush_callback = mock.Mock(side_effect=RuntimeError('保存失败'))
        await self.apply()
        await self.finish_apply()
        self.assertFalse(self.rt.preparing)
        self.assertNotIn('commit', self.events)
        self.assertIn('保存失败', self.rt.status()['message'])

    async def test_wait_closed_failure_never_flush_or_commit(self):
        async def never_closed():
            await asyncio.Event().wait()
        self.connection.wait_closed = never_closed
        await self.apply()
        await self.finish_apply()
        self.assertEqual(self.manager.close_calls, 1)
        self.assertFalse(self.rt.preparing)
        self.assertNotIn('flush', self.events)
        self.assertNotIn('commit', self.events)

    async def test_cancel_prepare_thread_cannot_commit_late(self):
        loop = asyncio.get_running_loop()
        started = asyncio.Event()
        release_thread = threading.Event()
        def prepare(*args, preflight=False):
            loop.call_soon_threadsafe(started.set)
            release_thread.wait(2)
            return runtime.updater.Handoff('job.json', 'ready.json', mock.Mock(poll=lambda: None))
        with mock.patch.object(runtime.updater, 'prepare_handoff', side_effect=prepare):
            try:
                await self.apply()
                await started.wait()
                self.assertEqual((await self.post('cancel')).status, 202)
                await self.rt._apply_task
                self.assertFalse(self.rt.preparing)
                self.assertEqual((await self.post('check')).status, 409)
                self.assertNotIn('commit', self.events)
            finally:
                release_thread.set()
                await self.rt.close()
        self.assertEqual(self.manager.close_calls, 0)
        self.assertNotIn('ready', self.events)
        self.assertNotIn('commit', self.events)

    async def test_cancel_wait_ready_cannot_commit(self):
        loop = asyncio.get_running_loop()
        started = asyncio.Event()
        release_thread = threading.Event()
        def ready(job, *, handoff):
            loop.call_soon_threadsafe(started.set)
            release_thread.wait(2)
            return True
        with mock.patch.object(runtime.updater, 'wait_ready', side_effect=ready):
            try:
                await self.apply()
                await started.wait()
                await self.post('cancel')
                await self.rt._apply_task
                self.assertFalse(self.rt.preparing)
            finally:
                release_thread.set()
                await self.rt.close()
        self.assertNotIn('commit', self.events)
        self.assertEqual(self.manager.close_calls, 0)

    async def test_close_all_failure_still_waits_and_never_commits(self):
        self.manager.failure = RuntimeError('断开失败')
        await self.apply()
        await self.finish_apply()
        self.assertIn('wait_closed', self.events)
        self.assertNotIn('flush', self.events)
        self.assertNotIn('commit', self.events)

    async def test_archive_completes_before_helper_deadline_and_commit(self):
        async def archive(sessions):
            self.assertTrue(sessions)
            self.assertNotIn('prepare', self.events)
            self.assertIn('probe', self.events)
            self.assertIn('close_all', self.events)
            self.events.append('archive')
        self.rt.archive_callback = archive
        await self.apply()
        await self.finish_apply()
        self.assertLess(self.events.index('probe'), self.events.index('close_all'))
        self.assertLess(self.events.index('archive'), self.events.index('prepare'))
        self.assertLess(self.events.index('archive'), self.events.index('commit'))

    async def test_failed_helper_preflight_preserves_ssh_and_explains_the_stage(self):
        self.rt.archive_callback = mock.AsyncMock()
        def wait(job, *, handoff):
            self.assertIn('正在预检更新助手', self.rt.status()['message'])
            return False
        with mock.patch.object(runtime.updater, 'wait_ready', side_effect=wait):
            await self.apply()
            await self.finish_apply()
        self.rt.archive_callback.assert_not_awaited()
        self.assertEqual(self.manager.close_calls, 0)
        self.assertIs(self.session.conn, self.connection)
        self.assertIn('更新助手预检超时', self.rt.status()['message'])
        self.assertNotIn('commit', self.events)

    async def test_failed_archive_prevents_update_commit_and_exit(self):
        async def archive(sessions):
            raise RuntimeError('NAS offline')
        self.rt.archive_callback = archive
        await self.apply()
        await self.finish_apply()
        self.assertNotIn('commit', self.events)
        self.assertNotIn('exit', self.events)
        self.assertNotIn('prepare', self.events)
        self.assertFalse(self.rt.preparing)

    async def test_commit_exception_restores_gate(self):
        with mock.patch.object(runtime.updater, 'commit_handoff',
                               side_effect=RuntimeError('提交写入失败')):
            await self.apply()
            await self.finish_apply()
        self.assertFalse(self.rt.preparing)
        self.assertFalse(self.rt.status()['committed'])
        self.assertNotIn('exit', self.events)

    async def test_async_callbacks_and_reentrant_close(self):
        async def flush():
            self.events.append('async_flush')
        async def exit_callback():
            self.events.append('async_exit')
            await self.rt.close()
        self.rt.flush_callback = flush
        self.rt.exit_callback = exit_callback
        await self.apply()
        await self.finish_apply()
        self.assertEqual(self.events[-3:], ['async_flush', 'commit', 'async_exit'])
        self.assertTrue(self.rt.preparing)
        self.assertEqual(self.manager.close_calls, 1)

    async def test_cancel_drain_leaves_business_running(self):
        task = asyncio.create_task(self.http.post('/api/sessions'))
        await self.entered.wait()
        await self.apply()
        await self.post('cancel')
        await self.rt._apply_task
        self.assertFalse(self.rt.preparing)
        self.assertFalse(task.done())
        self.release.set()
        await task
        self.assertFalse(self.handler_cancelled)
        self.assertNotIn('commit', self.events)

    async def test_auto_check_disabled_failure_logging_and_close(self):
        self.rt.auto_delay = 0
        self.rt.auto_interval = 0.005
        self.rt.start()
        auto = self.rt._auto_task
        self.rt.start()
        self.assertIs(self.rt._auto_task, auto)
        await asyncio.sleep(0.02)
        self.assertEqual(self.rt.client.calls, [])
        self.settings['auto_update_check'] = True
        self.rt.client.failure = RuntimeError('局域网不可达')
        await asyncio.wait_for(self.rt.client.started.wait(), 1)
        await self.rt._client_task
        self.logs.assert_called()
        self.assertIn('不影响正常使用', self.logs.call_args.args[0])
        await self.rt.close()
        self.assertTrue(auto.done())
        self.assertEqual(self.manager.close_calls, 0)
        self.assertFalse(self.rt.preparing)

    async def test_close_cancels_download_without_closing_ssh(self):
        self.rt.client.hold = asyncio.Event()
        await self.post('download')
        await self.rt.client.started.wait()
        await self.rt.close()
        self.assertTrue(self.rt._client_task.done())
        self.assertEqual(self.rt.client.cancel_calls, 1)
        self.assertEqual(self.manager.close_calls, 0)
        self.assertEqual((await self.post('check')).status, 409)


if __name__ == '__main__':
    unittest.main()

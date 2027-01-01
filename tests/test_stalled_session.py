"""Run shipped handlers against stalled SSH substitutes and real loopback HTTP/WS."""
import ast
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock

from aiohttp import web, WSMsgType
from aiohttp.test_utils import TestClient, TestServer

MAIN = Path(__file__).resolve().parents[1] / 'source/main.py'


def handlers(session, timeout=0.08):
    names = {'_consume_background_result', '_cancel_session_background', '_reconnect_session',
             '_get_device_info', 'api_device_info', 'api_session_stop', 'api_session_delete',
             'api_session_reconnect', 'ws_terminal'}
    tree = ast.parse(MAIN.read_text(encoding='utf-8-sig'))
    nodes = [n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name in names]
    assert len(nodes) == len(names)
    # v2.22: ws_terminal 引入终端快照（term_snapshot 模块 + SNAP_ROOT + _finalize_recorder）。
    # 受限命名空间补真实模块与空临时根：无配置 → 记录关闭，行为与 v2.21 一致；
    # _finalize_recorder 只在 snap_rec 非 None 时被 spawn，不会执行。
    import sys
    import tempfile
    if str(MAIN.parent) not in sys.path:
        sys.path.insert(0, str(MAIN.parent))
    import term_snapshot
    # 配置读取位置是快照根的父目录（_cfg_path），必须用专用容器目录隔离，
    # 避免把禁用配置写进 %TEMP% 根污染 TermSnapshotTests 的临时快照根
    container = Path(tempfile.mkdtemp(prefix='stalled-snap-'))
    snap_root = container / 'term-snapshots'
    (container / 'term-snapshot.json').write_text(
        json.dumps({'enabled': False}), encoding='utf-8')
    manager = SimpleNamespace(get=lambda sid: session if sid == 'one' else None,
                              stop=AsyncMock(side_effect=lambda sid: session.close()),
                              remove=AsyncMock(side_effect=lambda sid: session.close()), reconnect=AsyncMock())
    # AsyncMock side effects which return coroutines must be awaited explicitly.
    async def stop(sid):
        await session.close()
        return session
    manager.stop.side_effect = stop
    manager.remove.side_effect = stop
    env = dict(asyncio=asyncio, web=web, WSMsgType=WSMsgType, time=__import__('time'), re=__import__('re'),
               SNAP_ROOT=snap_root, term_snapshot=term_snapshot, _finalize_recorder=None,
               _DEVICE_INFO_TIMEOUT=timeout, manager=manager, get_session=lambda sid: session,
               boot_log=Mock(), json_ok=lambda data: web.json_response({'ok': True, 'data': data}),
               json_err=lambda message, code=400: web.json_response({'ok': False, 'message': message}, status=code))
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(MAIN), 'exec'), env)
    return env


class Stream:
    def __init__(self):
        self.queue = asyncio.Queue()

    async def read(self, size):
        return await self.queue.get()


class Writer:
    def __init__(self, reader):
        self.reader, self.writes, self.closed = reader, [], False
        self.channel = self

    def write(self, data):
        self.writes.append(data)

    def close(self):
        if not self.closed:
            self.closed = True
            self.reader.queue.put_nowait(b'')

    def is_closing(self):
        return self.closed


class Session:
    def __init__(self, light=False):
        self.sid, self.status, self.light_mode = 'one', 'connected', light
        self.password, self.auto_sudo = 'fixture-only', False
        self.stdin = self.stdout = self.stderr = None
        self.calls, self.cancelled = 0, 0
        self.started = asyncio.Event()
        self.finish = asyncio.Event()
        self.get_device_info = self.collect

    async def collect(self):
        self.calls += 1
        self.started.set()
        try:
            await self.finish.wait()
            return {'model': 'fixture-model'}
        except asyncio.CancelledError:
            self.cancelled += 1
            raise

    async def ensure_shell(self, rows, cols):
        await self._close_shell()
        self.stdout = Stream()
        self.stdin = Writer(self.stdout)
        return self.stdout, self.stdin

    async def _close_shell(self):
        if self.stdin:
            self.stdin.close()
        self.stdin = self.stdout = self.stderr = None

    async def close(self):
        self.status = 'closed'
        await self._close_shell()

    def to_dict(self):
        return {'sid': self.sid, 'status': self.status}


class StalledDeviceTests(unittest.IsolatedAsyncioTestCase):
    async def test_twenty_consumers_share_one_ssh_collection(self):
        session = Session()
        env = handlers(session)
        requests = [asyncio.create_task(env['_get_device_info'](session)) for _ in range(20)]
        await asyncio.sleep(0.01)
        self.assertEqual(session.calls, 1)
        session.finish.set()
        values = await asyncio.gather(*requests)
        self.assertTrue(all(x == {'model': 'fixture-model'} for x in values))

    async def test_channel_open_stall_has_a_total_deadline(self):
        session = Session()
        env = handlers(session, 0.025)
        with self.assertRaisesRegex(RuntimeError, '超时'):
            await asyncio.wait_for(env['_get_device_info'](session), 0.3)
        self.assertEqual(session.cancelled, 1)

    async def test_cancelled_http_waiter_does_not_cancel_another_waiter(self):
        session, env = Session(), None
        env = handlers(session)
        first = asyncio.create_task(env['_get_device_info'](session))
        second = asyncio.create_task(env['_get_device_info'](session))
        await asyncio.sleep(0.01)
        first.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await first
        session.finish.set()
        self.assertEqual((await second)['model'], 'fixture-model')
        self.assertEqual(session.calls, 1)

    async def test_light_connection_does_not_open_exec_channels(self):
        session = Session(light=True)
        self.assertEqual(await handlers(session)['_get_device_info'](session), {'lightMode': True})
        self.assertEqual(session.calls, 0)

    async def test_disconnected_session_does_not_start_collection(self):
        session = Session()
        session.status = 'closed'
        with self.assertRaisesRegex(RuntimeError, '会话未连接'):
            await handlers(session)['_get_device_info'](session)
        self.assertEqual(session.calls, 0)

    async def test_new_refresh_can_retry_after_timeout(self):
        session = Session()
        env = handlers(session, 0.015)
        with self.assertRaises(RuntimeError):
            await env['_get_device_info'](session)
        session.finish.set()
        self.assertEqual((await env['_get_device_info'](session))['model'], 'fixture-model')
        self.assertEqual(session.calls, 2)


class RealHttpAndTerminalTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.session = Session()
        self.env = handlers(self.session, timeout=3)
        self.pending = []
        self.device_requests = 0
        self.reconnect_requests = 0
        @web.middleware
        async def count_requests(request, handler):
            if request.path == '/api/device/info':
                self.device_requests += 1
            if request.path.endswith('/reconnect'):
                self.reconnect_requests += 1
            return await handler(request)
        app = web.Application(middlewares=[count_requests])
        app.router.add_get('/api/device/info', self.env['api_device_info'])
        app.router.add_post('/api/sessions/{sid}/stop', self.env['api_session_stop'])
        app.router.add_delete('/api/sessions/{sid}', self.env['api_session_delete'])
        app.router.add_post('/api/sessions/{sid}/reconnect', self.env['api_session_reconnect'])
        app.router.add_get('/ws/terminal', self.env['ws_terminal'])
        async def health(request):
            return web.json_response({'ok': True})
        app.router.add_get('/api/health', health)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()

    async def asyncTearDown(self):
        self.env['_cancel_session_background'](self.session)
        for task in self.pending:
            task.cancel()
        await asyncio.gather(*self.pending, return_exceptions=True)
        await self.client.close()

    async def wait_until(self, predicate):
        async def wait():
            while not predicate():
                await asyncio.sleep(0.005)
        await asyncio.wait_for(wait(), 2)

    async def test_device_info_guards_connection_and_replaced_session(self):
        self.session.tool_token = 'generation-a'
        for suffix in ('', '&token=generation-b'):
            response = await self.client.get('/api/device/info?sid=one' + suffix)
            self.assertEqual(response.status, 409)
        self.assertEqual(self.session.calls, 0)
        task = asyncio.create_task(self.client.get('/api/device/info?sid=one&token=generation-a'))
        await self.wait_until(lambda: self.session.started.is_set())
        self.env['manager'].get = lambda sid: Session()
        self.session.finish.set()
        response = await task
        self.assertEqual(response.status, 409)
        self.assertNotIn('fixture-model', await response.text())

    async def test_stop_releases_pending_http_and_keeps_health_responsive(self):
        pending = self.pending = [asyncio.create_task(self.client.get('/api/device/info?sid=one')) for _ in range(8)]
        await self.wait_until(lambda: self.device_requests == 8 and self.session.started.is_set())
        self.assertEqual(self.session.calls, 1)
        health = await asyncio.wait_for(self.client.get('/api/health'), 0.3)
        self.assertEqual(health.status, 200)
        stopped = await asyncio.wait_for(self.client.post('/api/sessions/one/stop'), 0.3)
        self.assertTrue((await stopped.json())['ok'])
        responses = await asyncio.wait_for(asyncio.gather(*pending), 0.3)
        self.assertTrue(all(response.status == 409 for response in responses))
        self.assertEqual(self.session.status, 'closed')

    async def test_delete_cancels_waiting_reconnect_instead_of_resurrecting_session(self):
        async def reconnect(sid):
            started.set()
            await asyncio.Event().wait()
        started = asyncio.Event()
        self.env['manager'].reconnect.side_effect = reconnect
        requests = self.pending = [asyncio.create_task(self.client.post('/api/sessions/one/reconnect')) for _ in range(3)]
        await asyncio.wait_for(started.wait(), 2)
        await self.wait_until(lambda: self.reconnect_requests == 3)
        self.assertEqual(self.env['manager'].reconnect.await_count, 1)
        removed = await asyncio.wait_for(self.client.delete('/api/sessions/one'), 0.3)
        self.assertEqual(removed.status, 200)
        results = await asyncio.wait_for(asyncio.gather(*requests), 0.3)
        self.assertTrue(all(response.status == 409 for response in results))

    async def test_auto_sudo_sends_one_root_first_command(self):
        self.session.auto_sudo = True
        ws = await self.client.ws_connect('/ws/terminal?sid=one')
        try:
            writer = self.session.stdin
            await self.wait_until(lambda: bool(writer.writes))
            self.assertEqual(writer.writes, [b'cd / && sudo -i\n'])
            await self.session.stdout.queue.put(b'[sudo] password for tester: ')
            await self.wait_until(lambda: len(writer.writes) > 1)
            self.assertEqual(writer.writes, [b'cd / && sudo -i\n', b'fixture-only\n'])
        finally:
            await ws.close()

    async def test_stderr_eof_does_not_close_a_working_terminal(self):
        self.session.light_mode = True
        ws = await self.client.ws_connect('/ws/terminal?sid=one')
        writer = self.session.stdin
        await ws.send_json({'type': 'data', 'data': 'fixture-command'})
        await asyncio.sleep(0.02)
        self.assertEqual(writer.writes, [b'fixture-command'])
        self.assertFalse(writer.closed)
        await ws.close()

    async def test_menu_output_does_not_trigger_device_collection(self):
        self.session.light_mode = True
        ws = await self.client.ws_connect('/ws/terminal?sid=one')
        await self.session.stdout.queue.put(b'Enter your choice: ')
        self.assertEqual((await ws.receive(timeout=0.3)).data, b'Enter your choice: ')
        await asyncio.sleep(0.02)
        self.assertEqual(self.session.calls, 0)
        await ws.close()

    async def test_repeated_terminal_chunks_start_only_one_device_push(self):
        ws = await self.client.ws_connect('/ws/terminal?sid=one')
        for _ in range(12):
            await self.session.stdout.queue.put(b'fixture-output')
        for _ in range(12):
            self.assertEqual((await ws.receive(timeout=0.3)).type, WSMsgType.BINARY)
        await asyncio.sleep(0.02)
        self.assertEqual(self.session.calls, 1)
        self.session.finish.set()
        push = await ws.receive_json(timeout=0.3)
        self.assertEqual(push['type'], 'device_info')
        await ws.close()

    async def test_old_websocket_cleanup_preserves_the_replacement_shell(self):
        self.session.light_mode = True
        old = await self.client.ws_connect('/ws/terminal?sid=one')
        old_writer = self.session.stdin
        current = await self.client.ws_connect('/ws/terminal?sid=one')
        await self.wait_until(lambda: self.session.stdin is not None and self.session.stdin is not old_writer)
        current_writer = self.session.stdin
        await old.close()
        await asyncio.sleep(0.02)
        self.assertTrue(old_writer.closed)
        self.assertIs(self.session.stdin, current_writer)
        self.assertFalse(current_writer.closed)
        self.assertEqual(self.session.status, 'connected')
        await current.send_json({'type': 'data', 'data': 'still-working'})
        await asyncio.sleep(0.02)
        self.assertEqual(current_writer.writes, [b'still-working'])
        await current.close()


if __name__ == '__main__':
    unittest.main()

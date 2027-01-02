"""File transfers use only loopback SSH and disposable directories."""
import asyncio
import ast
import contextlib
import json
import os
from pathlib import Path
import shlex
import shutil
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock

from aiohttp import web
from test_storage_tools import session


def reader(data):
    stream = asyncio.StreamReader()
    stream.feed_data(data)
    stream.feed_eof()
    return stream


class TransferTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.s = session()

    async def test_upload_ticket_ownership_progress_and_expiry(self):
        source = Path(__file__).resolve().parents[1] / 'source' / 'main.py'
        tree = ast.parse(source.read_text('utf-8-sig'))
        names = {'_tool_session', '_file_session', '_upload_job', 'json_ok', 'json_err', 'api_files_download_to'}
        nodes = [n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                 and (n.name in names or n.name.startswith('api_files_upload'))]
        self.s.status = 'connected'
        env = dict(asyncio=asyncio, os=os, web=web, UPLOADS={}, get_session=lambda sid: self.s)
        exec(compile(ast.Module(body=nodes, type_ignores=[]), str(source), 'exec'), env)
        req = SimpleNamespace(query={'sid': self.s.sid, 'token': self.s.tool_token, 'path':'/file'},
                              content=reader(b'abc'), content_length=3)
        async def begin():
            response = await env['api_files_upload_begin'](req)
            req.query['upload_id'] = json.loads(response.body)['data']['upload_id']
        await begin()
        timer = env['UPLOADS'][req.query['upload_id']]['expiry']
        await env['api_files_upload_cancel'](req)
        self.assertTrue(timer.cancelled())
        self.assertFalse(env['UPLOADS'])
        self.assertEqual((await env['api_files_upload'](req)).status,409)
        await begin()
        other = SimpleNamespace(query=dict(req.query, sid='other'))
        self.assertEqual((await env['api_files_upload_cancel'](other)).status,404)
        stale = SimpleNamespace(query=dict(req.query, token='old'))
        with self.assertRaises(web.HTTPConflict):
            await env['api_files_upload'](stale)
        async def upload(path, stream, *, size, progress, cancel_ev):
            self.assertEqual(await stream.read(), b'abc')
            progress(size)
            result = await env['api_files_upload_progress'](req)
            self.assertEqual(json.loads(result.body)['data']['written'],3)
            self.assertEqual((await env['api_files_upload'](req)).status,409)
            return path, False
        self.s.upload = upload
        self.assertEqual((await env['api_files_upload'](req)).status,200)
        self.assertFalse(env['UPLOADS'])

        self.s.light_mode = True
        with self.assertRaises(web.HTTPForbidden):
            await env['api_files_upload_begin'](req)
        self.s.light_mode = False
        await begin()
        req.content_length = 257 * 1024 * 1024
        self.s.upload = AsyncMock(return_value=('/file', False))
        self.assertEqual((await env['api_files_upload'](req)).status, 200)
        self.assertIs(self.s.upload.await_args.args[1], req.content)
        self.assertEqual(self.s.upload.await_args.kwargs['size'], req.content_length)
        self.assertFalse(env['UPLOADS'])

        req.query['direction'] = 'download'
        await begin()
        self.assertEqual((await env['api_files_upload'](req)).status, 409)
        payload = dict(req.query, download_id=req.query['upload_id'], local_path=str(self.root / 'download'))
        req.json = AsyncMock(return_value=payload)
        async def download(path, local, *, cancel_ev, progress):
            self.assertEqual(path, '/file')
            progress(123)
            result = await env['api_files_upload_progress'](req)
            self.assertEqual(json.loads(result.body)['data']['written'], 123)
            self.assertEqual((await env['api_files_download_to'](req)).status, 409)
            self.assertEqual((await env['api_files_upload_cancel'](req)).status, 200)
            self.assertTrue(cancel_ev.is_set())
            raise asyncio.CancelledError
        self.s.download_to_local = download
        result = await env['api_files_download_to'](req)
        self.assertTrue(json.loads(result.body)['data']['cancelled'])
        self.assertFalse(env['UPLOADS'])
        self.assertEqual((await env['api_files_download_to'](req)).status, 409)

        await begin()
        payload.update(path='/', items=[dict(name='folder', directory=True)],
                       local_path=str(self.root), download_id=req.query['upload_id'])
        async def selection(base, items, destination, *, progress, cancel_ev):
            self.assertEqual((base, items, destination), ('/', payload['items'], str(self.root)))
            progress(512, 4)
            result = await env['api_files_upload_progress'](req)
            self.assertEqual(json.loads(result.body)['data'], {'written': 512, 'files': 4})
            self.assertEqual((await env['api_files_download_to'](req)).status, 409)
            return {'path': destination, 'bytes': 512, 'files': 4, 'skipped': 1}
        self.s.download_selection = selection
        result = await env['api_files_download_to'](req)
        self.assertEqual(json.loads(result.body)['data']['skipped'], 1)
        self.assertFalse(env['UPLOADS'])
        payload.pop('download_id')
        self.assertEqual((await env['api_files_download_to'](req)).status, 409)

    async def test_direct_only_and_no_reconnect_replay(self):
        self.assertFalse(hasattr(self.s, 'sftp'))
        self.assertFalse(hasattr(self.s, 'enable_sftp'))
        self.assertFalse(any('sftp' in key.lower() for key in self.s.to_dict()))
        check = self.s._guard_transfer()
        self.s.tool_token = 'replaced'
        with self.assertRaises(ConnectionError):
            check()
        self.s.light_mode = True
        with self.assertRaises(RuntimeError):
            await self.s.list_dir('/')
        self.s.conn.run.assert_not_called()

    async def test_cancel_and_unreadable_folder_do_not_write(self):
        self.s.conn.create_process = Mock()
        cancel = asyncio.Event(); cancel.set()
        with self.assertRaises(asyncio.CancelledError):
            await self.s.upload('/original', reader(b'x'), cancel)
        self.s.conn.run.assert_not_called()
        self.s.conn.run.return_value = SimpleNamespace(returncode=1, stderr='denied')
        with self.assertRaisesRegex(OSError, 'denied'):
            await self.s.upload('/original', reader(b'x'))
        self.s.conn.create_process.assert_not_called()

    async def test_truncated_download_preserves_destination(self):
        target = self.root / 'existing'; target.write_bytes(b'old')
        @contextlib.asynccontextmanager
        async def process(*args, **kwargs):
            yield SimpleNamespace(stdout=reader(b'10\nabc'), stdin=Mock(), wait_closed=AsyncMock(), returncode=0)
        self.s.conn.create_process = process
        with self.assertRaisesRegex(OSError, '长度不符'):
            await self.s.download_to_local('/remote', target)
        self.assertEqual(target.read_bytes(), b'old')
        self.assertFalse(list(self.root.glob('*.part')))

    async def test_incomplete_service_check_is_not_healthy(self):
        self.s.conn.run.side_effect = TimeoutError('timeout')
        result = await self.s.check_failed_services()
        self.assertFalse(result['complete'])
        self.assertFalse(any(result['checks'].values()))
        self.assertTrue(result['notes'])

    async def test_missing_optional_collectors_are_distinct_from_failures(self):
        for code, complete in [(127, True), (1, False)]:
            self.s.conn.run.side_effect = lambda cmd, **kw: SimpleNamespace(
                stdout='', returncode=0 if 'systemctl' in cmd else code)
            result = await self.s.check_failed_services()
            self.assertEqual(result['complete'], complete)
            self.assertIs(result['checks']['docker'], None if complete else False)
        self.s.conn.run.side_effect = None
        self.s.conn.run.return_value = SimpleNamespace(stdout='', returncode=127)
        self.assertFalse((await self.s.check_failed_services())['complete'])

    async def test_direct_files_without_escalation_and_link_entries(self):
        self.s.password = None
        self.s.conn.run.return_value = SimpleNamespace(returncode=0,
            stdout='d\x0012\x001234.5\x00bin\x00f\x003\x009.0\x00a\tb\nc\x00')
        entries = await self.s.list_dir('/')
        self.assertEqual([e['name'] for e in entries], ['bin', 'a\tb\nc'])
        self.assertTrue(entries[0]['is_dir'])
        self.assertNotIn('sudo', self.s.conn.run.call_args.args[0])
        self.assertEqual(self.s.conn.run.call_args.kwargs['input'], '')
        self.s.conn.run.assert_awaited_once()

    async def test_pty_opens_without_injection_and_file_commands_start_at_root(self):
        self.s.status = 'connected'
        self.s.conn.open_session = AsyncMock(return_value=(Mock(),Mock(),Mock()))
        _, writer = await self.s.ensure_shell(24, 80)
        writer.write.assert_not_called()
        self.assertTrue(self.s._file_command('pwd').startswith('cd / && bash'))
        self.s.auto_sudo = True
        self.assertTrue(self.s._file_command('pwd').startswith('cd / && sudo '))
        self.s.conn.run.return_value = SimpleNamespace(returncode=0,stdout='__ACCOUNT_OK__\n',stderr='')
        await self.s._check_account_available()
        self.assertTrue(self.s.conn.run.call_args.args[0].startswith('cd / &&'))

    async def test_binary_shell_stream_with_and_without_cached_sudo(self):
        self.s.auto_sudo = True
        bash = 'C:/Program Files/Git/bin/bash.exe' if os.name == 'nt' else shutil.which('bash')
        if not bash or not Path(bash).exists():
            self.skipTest('Bash unavailable')

        @contextlib.asynccontextmanager
        async def process(command, encoding=None):
            script = shlex.split(command)[-1]
            if not cached:
                script = 'IFS= read -r unused\n' + script
            child = await asyncio.create_subprocess_exec(bash, '-c', script, stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            child.wait_closed = child.wait
            try:
                yield child
            finally:
                child.stdin.close()
                await asyncio.wait_for(child.wait(), 8)

        async def run(command, input, **kwargs):
            async with process(command) as child:
                stdout, stderr = await child.communicate(input.encode())
                return SimpleNamespace(returncode=child.returncode, stdout=stdout.decode(), stderr=stderr.decode())

        self.s.conn = SimpleNamespace(create_process=process, run=run)
        target = self.root / "a 'test.bin"
        target.write_bytes(b'original')
        for cached, data in ((True, bytes(range(256))*2048), (False, b'')):
            progress = []
            saved, renamed = await asyncio.wait_for(self.s.upload(target.as_posix(), reader(data),
                size=len(data), progress=progress.append), 20)
            self.assertTrue(renamed)
            self.assertEqual(progress[-1], len(data))
            self.assertEqual(target.read_bytes(), b'original')
            self.assertEqual(Path(saved).read_bytes(), data)
            await self.s.download_to_local(saved, self.root / 'copy')
            self.assertEqual((self.root / 'copy').read_bytes(), data)
            self.assertFalse(list(self.root.glob('*.part')))

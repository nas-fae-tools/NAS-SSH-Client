"""Real recorder + ZIP + SFTP substitute: exit cannot precede tail flush/upload."""
import asyncio
from contextlib import asynccontextmanager
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import zipfile

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'source'))
import term_snapshot as ts
import record_archive as ra
from shutdown_archive import ShutdownArchive
from test_record_archive import SFTP


class ShutdownTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.root = self.base / 'term-snapshots'
        self.archive = ra.ArchiveService(self.root)
        self.archive.config = {'host':'fixture','port':22,'username':'test','password':'fixture',
            'path':'/archive','host_key':'fixture','enabled':True}
        self.remote = SFTP(self.base / 'remote')
        @asynccontextmanager
        async def connect(cfg):
            yield self.remote
        self.archive.connect = connect
        self.secret = patch.object(ra, 'decrypt_secret', lambda _: 'fixture-password')
        self.secret.start()
        self.stop, self.started, self.allow_tail = asyncio.Event(), asyncio.Event(), asyncio.Event()
        self.recording = ts.SessionRecording(self.root, 'f'*32, 'test NAS')
        async def writer():
            await self.recording.acquire()
            self.rec = self.recording.begin('test@fixture:22', connection='a', device_sn='SERIAL001')
            self.rec.write(b'first output\n')
            self.started.set()
            try:
                await self.stop.wait()
                self.recording.begin_cleanup()
                await self.allow_tail.wait()
                self.rec.write(b'FINAL_UNFLUSHED_OUTPUT\n')
            finally:
                self.recording.release()
        self.writer = asyncio.create_task(writer())
        await self.started.wait()
        async def close_all():
            self.recording.finish()
            self.stop.set()
            self.manager._sessions.clear()
        self.manager = SimpleNamespace(_sessions={'s':SimpleNamespace(recording=self.recording)}, close_all=close_all)
        self.ready, self.flush = Mock(), Mock()
        self.controller = ShutdownArchive(self.manager, self.archive, self.flush, self.ready, drain_timeout=.15)

    async def asyncTearDown(self):
        self.stop.set(); self.allow_tail.set()
        await self.writer
        if self.controller.task:
            await self.controller.task
        await self.archive.close()
        self.secret.stop()
        self.tmp.cleanup()

    async def test_exit_waits_for_final_tail_and_verified_archive(self):
        self.controller.start('token')
        await self.stop.wait()
        await asyncio.sleep(.01)
        self.ready.assert_not_called()
        self.assertFalse(self.remote.renames)
        self.allow_tail.set()
        await self.controller.task
        self.assertEqual(self.controller.state['phase'], 'ready')
        self.ready.assert_called_once_with('token')
        self.flush.assert_called_once()
        archive = next(self.remote.root.rglob('*.zip'))
        self.assertTrue(archive.name.endswith('_SERIAL001.zip'))
        with zipfile.ZipFile(archive) as z:
            meta = json.loads(z.read('record.json'))
            self.assertIn(b'FINAL_UNFLUSHED_OUTPUT', z.read(meta['filename_stem']+'.snap'))
            self.assertTrue(meta['session_finished'])
        self.assertFalse(self.archive.requested)

    async def test_offline_blocks_exit_then_retry_succeeds(self):
        self.allow_tail.set(); self.remote.disconnect = True
        self.controller.start('token'); await self.controller.task
        self.assertEqual(self.controller.state['phase'], 'failed')
        self.assertTrue(self.controller.state['drained'])
        self.ready.assert_not_called()
        self.assertIn(self.rec.key, self.archive.requested)
        self.remote.disconnect = False
        await self.controller.action('token', 'retry'); await self.controller.task
        self.ready.assert_called_once_with('token')

    async def test_explicit_local_exit_preserves_pending_queue(self):
        self.allow_tail.set(); self.remote.full = True
        self.controller.start('token'); await self.controller.task
        with self.assertRaises(ValueError):
            await self.controller.action('wrong', 'leave-local')
        await self.controller.action('token', 'leave-local')
        self.ready.assert_called_once_with('token')
        restarted = ra.ArchiveService(self.root)
        self.assertIn(self.rec.key, restarted.requested)
        self.assertTrue(self.rec.path.exists())

    async def test_drain_timeout_never_offers_unsafe_local_exit(self):
        self.controller.start('token'); await self.controller.task
        self.assertFalse(self.controller.state['drained'])
        self.ready.assert_not_called()
        with self.assertRaisesRegex(ValueError, '尚未完成'):
            await self.controller.action('token', 'leave-local')
        self.allow_tail.set(); await self.writer
        await self.controller.action('token', 'retry'); await self.controller.task
        self.ready.assert_called_once()

    async def test_stay_restores_controls_without_discarding_pending_backup(self):
        self.allow_tail.set(); self.remote.full = True
        self.controller.start('token'); await self.controller.task
        await self.controller.action('token', 'stay')
        self.assertFalse(self.controller.gate)
        self.assertFalse(self.archive.shutdown_mode)
        self.assertIn(self.rec.key, self.archive.requested)
        self.ready.assert_not_called()

    async def test_no_nas_configuration_preserves_local_record_and_exits(self):
        self.archive.config = {}; self.allow_tail.set()
        self.controller.start('token'); await self.controller.task
        self.ready.assert_called_once()
        self.assertTrue(self.rec.path.exists())

    async def test_native_exit_failure_can_retry_without_reuploading(self):
        self.allow_tail.set()
        self.controller.start('token'); await self.controller.task
        published = len(self.remote.renames)
        self.controller.exit_failed('stale')
        self.assertEqual(self.controller.state['phase'], 'ready')
        self.controller.exit_failed('token')
        self.assertEqual(self.controller.state['phase'], 'failed')
        self.assertTrue(self.controller.state['drained'])
        await self.controller.action('token', 'retry'); await self.controller.task
        self.assertEqual(self.ready.call_count, 2)
        self.assertEqual(len(self.remote.renames), published)

    async def test_repeated_close_is_single_flight_and_new_connections_blocked(self):
        app = web.Application()
        self.controller.install(app, Mock())
        async def create(request):
            return web.json_response({'created':True})
        app.router.add_post('/api/sessions', create)
        client = TestClient(TestServer(app)); await client.start_server()
        try:
            self.controller.start('token'); task = self.controller.task
            self.controller.start('other')
            self.assertIs(self.controller.task, task)
            response = await client.post('/api/sessions', json={})
            self.assertEqual(response.status, 503)
            status = await (await client.get('/api/close/status')).json()
            self.assertEqual(status['data']['token'], 'token')
        finally:
            self.allow_tail.set(); await self.controller.task
            await client.close()


if __name__ == '__main__':
    unittest.main()

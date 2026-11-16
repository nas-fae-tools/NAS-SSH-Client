"""SN flows from device info to recording names, never to transcript content."""
import asyncio
import json
from pathlib import Path
import tempfile
import unittest
import sys
from unittest.mock import AsyncMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'source'))
from test_stalled_session import handlers, Session
import term_snapshot as ts


class RecordingSNTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / 'records'
        self.session = Session()
        self.session.tool_token = 'connection-a'
        self.env = handlers(self.session, timeout=2)
        self.recording = ts.SessionRecording(self.root, '1' * 32, '测试 NAS')
        self.session.recording = self.recording
        self.rec = self.recording.begin('user@nas:22', connection='connection-a')
        self.rec.write(b'original transcript\n')

    async def asyncTearDown(self):
        self.recording.release()
        self.recording.finish()
        self.rec.close()
        ts.Recorder.PINNED.discard(self.rec.key)
        ts.Recorder.CONNECTED.discard(self.rec.key)
        self.tmp.cleanup()

    async def collect(self, sn):
        self.session.get_device_info = AsyncMock(return_value={'sn': sn})
        return await self.env['_get_device_info'](self.session)

    async def test_device_info_updates_name_without_changing_transcript(self):
        await self.recording.acquire()
        await self.collect('E60112J618107624')
        self.rec._fh.flush()
        self.assertEqual(self.rec.path.read_bytes(), b'original transcript\n')
        self.assertEqual(ts.record_sns(self.rec.path), ['E60112J618107624'])
        self.assertEqual(ts.list_all(self.root)['hosts'][0]['segs'][0]['device_sns'], ['E60112J618107624'])
        await self.collect('')
        self.assertEqual(ts.record_sns(self.rec.path), ['E60112J618107624'])

    async def test_device_info_before_recording_is_cached_for_same_connection(self):
        await self.recording.acquire()
        self.session.recording = None
        await self.collect('SERIAL001')
        token, sn = self.session._recording_sn
        other = ts.SessionRecording(self.root, '2' * 32, '其他 NAS')
        await other.acquire()
        rec = other.begin('user@nas:22', connection=token, device_sn=sn)
        rec.write(b'output')
        other.release(); other.finish()
        self.assertEqual(ts.record_sns(rec.path), ['SERIAL001'])

    async def test_old_connection_response_rejected_after_reconnect(self):
        await self.recording.acquire()
        started, finish = asyncio.Event(), asyncio.Event()
        async def old_info():
            started.set(); await finish.wait()
            return {'sn': 'OLD_SN'}
        self.session.get_device_info = old_info
        old = asyncio.create_task(self.env['_get_device_info'](self.session))
        await started.wait()
        self.session.tool_token = 'connection-b'
        self.recording.release()
        await self.recording.acquire()
        self.recording.begin('user@newnas:22', connection='connection-b')
        await self.collect('NEW_SN')
        finish.set()
        with self.assertRaisesRegex(RuntimeError, '连接已变更'):
            await old
        self.assertEqual(ts.record_sns(self.rec.path), ['NEW_SN'])

    async def test_changed_device_tracks_both_without_overwriting_original_sn(self):
        await self.recording.acquire()
        await self.collect('FIRST_SN')
        self.recording.release()
        await self.recording.acquire()
        self.recording.begin('user@newnas:22', connection='connection-b')
        self.recording.set_device_sn('OLD_LATE_SN', 'connection-a')
        self.recording.set_device_sn('SECOND_SN', 'connection-b')
        self.assertEqual(ts.record_sns(self.rec.path), ['FIRST_SN', 'SECOND_SN'])

    async def test_invalid_and_placeholder_sn_not_used_for_names(self):
        await self.recording.acquire()
        for value in ['unknown', 'None', '000000', 'Permission denied', '../unsafe', '<script>', 'A\nB', 'A' * 65, None]:
            await self.collect(value)
        self.assertEqual(ts.record_sns(self.rec.path), [])

    async def test_serial_survives_close_and_is_ignored_for_unrelated_legacy_record(self):
        await self.recording.acquire()
        await self.collect('SERIAL001')
        self.recording.release(); self.recording.finish()
        legacy = self.rec.path.with_name('20261113-110310.snap')
        legacy.write_bytes(b'historical record')
        self.assertEqual(ts.record_sns(legacy), [])
        self.assertEqual(ts.record_sns(self.rec.path), ['SERIAL001'])
        meta = json.loads(self.rec.path.with_suffix('.meta.json').read_text('utf-8'))
        self.assertEqual(meta['recording_state'], 'finished')


if __name__ == '__main__':
    unittest.main()

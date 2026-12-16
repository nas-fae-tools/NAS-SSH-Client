"""Exercise the two fixed logs, ZIP framing and lifetime of an isolated SSH exec channel."""
import asyncio
import io
import json
import os
from pathlib import Path
import struct
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'source'))
import wake_tool as tool
from remote import wake_monitor as remote


class Channel:
    def __init__(self, data, status):
        self.stdout = asyncio.StreamReader()
        self.stdout.feed_data(data)
        self.returncode = status
        if status is not None:
            self.stdout.feed_eof()
        self.terminated = self.closed = self.waited = False

    def terminate(self):
        self.terminated = True

    def close(self):
        self.closed = True

    async def wait_closed(self):
        self.waited = True


class ExportTests(unittest.IsolatedAsyncioTestCase):
    url = '/api/wake/export?sid=a&token=current'
    headers = {'X-Wake-Export':'1'}

    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.plain = self.root / 'wake.log'
        self.evidence = self.root / 'evidence.jsonl'
        self.dest = self.root / '休眠 测试.zip'
        self.dest.write_bytes(b'previous archive')
        self.selected = self.dest
        self.channels = []
        self.status = 0
        self.names = []
        self.data = b''
        self.started = asyncio.Event()
        self.present = True

        async def create_process(cmd, **options):
            self.assertNotIn('fixture-password', cmd)
            self.assertIn('sudo -S', cmd)
            self.assertNotIn('sftp', cmd)
            self.assertIsNone(options['encoding'])
            self.assertTrue(options['input'].startswith(b'fixture-password\n'))
            chan = Channel(self.data, self.status)
            self.channels.append(chan)
            self.started.set()
            return chan

        self.session = SimpleNamespace(name='测试/设备', status='connected', tool_token='current',
            password='fixture-password', conn=SimpleNamespace(create_process=create_process),
            sftp=None, sftp_available=False, sftp_auto=False)

        def pick(name):
            self.names.append(name)
            return str(self.selected) if self.selected else None

        app = web.Application()
        tool.install(app, lambda sid:self.session if self.present else None, pick)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    def frame(self, out=None):
        out = out or io.BytesIO()
        with patch.object(remote, 'ROOT', self.root):
            remote.export_logs(out)
        return out.getvalue()

    async def run_export(self):
        async with self.client.post(self.url, headers=self.headers) as response:
            self.assertEqual(response.status, 200)
            return [json.loads(line) async for line in response.content]

    def assert_clean(self):
        self.assertTrue(all(c.closed and c.waited for c in self.channels))
        self.assertFalse(list(self.root.glob('*.part')))

    async def test_pinned_sizes_progress_and_unchanged_sftp(self):
        original = os.urandom(700001)
        self.plain.write_bytes(original)
        self.evidence.write_bytes('原始记录\n'.encode())
        evidence = self.evidence
        class AppendDuringTransfer(io.BytesIO):
            def write(self, data):
                if not self.tell():
                    with evidence.open('ab') as f:
                        f.write(b'next export only')
                return super().write(data)
        self.data = b'Could not chdir to home directory /home/test: Permission denied\n' + self.frame(AppendDuringTransfer())
        for sftp in (None, object()):
            self.session.sftp = sftp
            self.session.sftp_available = sftp is not None
            rows = await self.run_export()
            self.assertTrue(rows[-1]['ok'])
            self.assertEqual(rows[-1]['count'], 2)
            steps = [r['done'] for r in rows if 'done' in r]
            self.assertEqual(steps, sorted(steps))
            self.assertEqual(steps[0], 0)
            self.assertEqual(steps[-1], rows[-1]['total'])
            self.assertIs(self.session.sftp, sftp)
            self.assertEqual(self.session.sftp_available, sftp is not None)
            self.assertFalse(self.session.sftp_auto)
            with zipfile.ZipFile(self.dest) as archive:
                self.assertEqual(archive.namelist(), ['wake.log', 'evidence.jsonl'])
                self.assertEqual(archive.read('wake.log'), original)
                self.assertEqual(archive.read('evidence.jsonl'), '原始记录\n'.encode())
            self.assert_clean()
        self.assertEqual(len(self.channels), 2)
        self.assertNotIn('/', self.names[0])

    async def test_only_historical_single_log(self):
        self.evidence.write_bytes(b'{"sample":1}\n')
        self.data = self.frame()
        self.assertEqual((await self.run_export())[-1]['count'], 1)
        with zipfile.ZipFile(self.dest) as archive:
            self.assertEqual(archive.namelist(), ['evidence.jsonl'])
        self.assert_clean()

    async def test_picker_cancel_bad_path_and_request_guards(self):
        for tail, headers, code in [('&path=foo',self.headers,400), ('',{},400)]:
            self.assertEqual((await self.client.post(self.url+tail,headers=headers)).status, code)
        self.assertEqual((await self.client.post(self.url+'-stale',headers=self.headers)).status,409)
        self.assertFalse(self.names)
        self.selected = None
        self.assertTrue((await self.run_export())[-1]['cancelled'])
        self.selected = self.root / 'other.exe'
        self.assertFalse((await self.run_export())[-1]['ok'])
        self.assertFalse(self.channels)
        self.assertEqual(self.dest.read_bytes(), b'previous archive')
        self.assert_clean()

    async def test_empty_truncated_corrupt_oversize_and_nonzero_exit_preserve_previous(self):
        empty = self.frame()
        self.plain.write_bytes(b'demo'*2000)
        good = self.frame()
        for data,status in [(empty,0),(b'',1),(good[:-3],0),(good+b'!',0),
                            (good[:-1]+bytes([good[-1]^1]),0),(good,1),
                            (b'WAKELOG1\n'+struct.pack('>QQ',2**31,1),0)]:
            self.data, self.status = data,status
            self.assertFalse((await self.run_export())[-1]['ok'])
            self.assertEqual(self.dest.read_bytes(), b'previous archive')
            self.assert_clean()

    async def test_reconnect_aborts_stalled_channel_and_rejects_duplicate(self):
        self.status = None
        task = asyncio.create_task(self.run_export())
        await asyncio.wait_for(self.started.wait(), 3)
        duplicate = await self.client.post(self.url, headers=self.headers)
        self.assertEqual(duplicate.status,409)
        self.session.tool_token = 'new'
        self.assertFalse((await asyncio.wait_for(task,3))[-1]['ok'])
        self.assertTrue(self.channels[0].terminated)
        self.assertEqual(len(self.names),1)
        self.assert_clean()

    async def test_removed_while_reading_never_publishes(self):
        self.status = None
        task = asyncio.create_task(self.run_export())
        await asyncio.wait_for(self.started.wait(),3)
        self.present = False
        self.assertFalse((await asyncio.wait_for(task,3))[-1]['ok'])
        self.assertTrue(self.channels[0].terminated)
        self.assertEqual(self.dest.read_bytes(), b'previous archive')
        self.assert_clean()

    async def test_untrusted_file_types_and_links_rejected(self):
        self.plain.mkdir()
        with self.assertRaises(ValueError): self.frame()
        self.plain.rmdir()
        self.evidence.write_bytes(b'demo')
        os.link(self.evidence, self.plain)
        with self.assertRaises(ValueError): self.frame()

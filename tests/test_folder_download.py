"""Folder and mixed-selection download safety, without requiring a NAS."""
import asyncio
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import struct
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock

from test_storage_tools import session


def frame(kind, name='', size=0):
    raw = name.encode('utf-8')
    return struct.pack('!cIQ', kind, len(raw), size) + raw


class FolderDownloadTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dest = Path(temp.name)
        self.s = session()
        self.items = [{'name': '资料', 'directory': True}]
        self.cancel = asyncio.Event()
        self.progress = Mock()

    def channel(self, content, code=0, eof=True):
        stream = asyncio.StreamReader()
        stream.feed_data(content)
        if eof:
            stream.feed_eof()
        self.proc = SimpleNamespace(stdout=stream, stdin=Mock(), wait_closed=AsyncMock(), returncode=code)
        self.closed = False

        @asynccontextmanager
        async def create(command, *, encoding):
            self.assertIsNone(encoding)
            self.assertTrue(command.startswith('cd / && '))
            self.assertNotIn('/volume1', command)
            self.assertNotIn('资料', command)
            try:
                yield self.proc
            finally:
                self.closed = True
        self.s.conn.create_process = create

    async def download(self):
        return await self.s.download_selection('/volume1', self.items, str(self.dest),
                                               cancel_ev=self.cancel, progress=self.progress)

    async def test_mixed_batch_and_collision_preserve_existing(self):
        self.items.append({'name': 'a.txt', 'directory': False})
        data = os.urandom(262149)
        (self.dest / '资料').mkdir()
        (self.dest / 'a.txt').write_text('old')
        self.channel(frame(b'D', '资料') + frame(b'D', '资料/empty') + frame(b'F', '资料/zero') +
                     frame(b'F', "资料/大 文件'.bin", len(data)) + data + frame(b'F', 'a.txt', 3) +
                     b'abc' + frame(b'E', size=2))
        result = await self.download()
        self.assertTrue(self.closed)
        request = json.loads(self.proc.stdin.write.call_args.args[0].splitlines()[-1])
        self.assertEqual(request, ['/volume1', [['资料', True], ['a.txt', False]]])
        self.assertEqual(result, dict(path=str(self.dest), bytes=len(data)+3, files=3, skipped=2, renamed=2))
        self.progress.assert_called_with(len(data)+3, 3)
        self.assertEqual((self.dest / 'a.txt').read_text(), 'old')
        self.assertEqual((self.dest / 'a (1).txt').read_text(), 'abc')
        self.assertFalse(list((self.dest / '资料').iterdir()))
        real = self.dest / '资料 (1)'
        self.assertTrue((real / 'empty').is_dir())
        self.assertEqual((real / 'zero').read_bytes(), b'')
        self.assertEqual((real / "大 文件'.bin").read_bytes(), data)
        self.assertFalse(list(self.dest.glob('.nssh-*')))

    async def test_empty_folder(self):
        self.channel(frame(b'D', '资料') + frame(b'E'))
        result = await self.download()
        self.assertEqual(result['files'], 0)
        self.assertEqual(Path(result['path']), self.dest / '资料')
        self.assertTrue((self.dest / '资料').is_dir())

    async def test_invalid_top_name_rejected_before_start(self):
        for name in ('/', '..', 'CON', 'x\\a', 'foo:bar', 'NUL .txt', 'X.', 'LPT1.log', ' '):
            self.items[0]['name'] = name
            with self.subTest(name=name), self.assertRaises(ValueError):
                await self.download()
        self.assertFalse(list(self.dest.iterdir()))

    async def test_reject_escape_alias_incomplete_or_failed_stream(self):
        root = frame(b'D', '资料')
        cases = [(root + frame(b'F', name) + frame(b'E'), 0) for name in
                 ('资料/../escape', '资料/a:b', '资料/CON.txt', '/file', '资料/..\\escape', '资料//x', 'other')]
        cases += [(frame(b'E'), 0), (root, 0), (root + frame(b'F', '资料/x', 9) + b'abc', 0),
                  (root + frame(b'E'), 1), (root + frame(b'X', 'denied'), 1),
                  (root + frame(b'E') + b'junk', 0), (root + root, 0), (frame(b'F', '资料'), 0),
                  (root + frame(b'F', '资料/x') * 2 + frame(b'E'), 0)]
        for content, code in cases:
            self.channel(content, code)
            with self.subTest(content=content), self.assertRaises((ValueError, IOError)):
                await self.download()
            self.assertTrue(self.closed)
            self.assertFalse(list(self.dest.iterdir()))

    async def test_cancel_or_reconnect_interrupts_stalled_read(self):
        for cancelled in [True, False]:
            self.cancel = asyncio.Event()
            self.channel(frame(b'D', '资料') + frame(b'F', '资料/part', 12), eof=False)
            task = asyncio.create_task(self.download())
            while not self.proc.stdin.write.called:
                await asyncio.sleep(0.01)
            if cancelled:
                self.cancel.set()
            else:
                self.s.tool_token = 'reconnected'
            with self.assertRaises(asyncio.CancelledError if cancelled else ConnectionError):
                await asyncio.wait_for(task, 2)
            self.assertTrue(self.closed)
            self.assertFalse(list(self.dest.iterdir()))

    async def test_connection_replaced_before_publish(self):
        self.channel(frame(b'D', '资料') + frame(b'E'))
        self.proc.wait_closed.side_effect = lambda: setattr(self.s, 'conn', None)
        with self.assertRaises(ConnectionError):
            await self.download()
        self.assertFalse(list(self.dest.iterdir()))

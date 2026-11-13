"""Text search contracts and HTTP/event-loop isolation; no GUI or NAS access."""
import ast
import asyncio
import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

SOURCE = Path(__file__).resolve().parents[1] / 'source'
sys.path.insert(0, str(SOURCE))
import term_snapshot as ts


class TextSearchTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / 'records'
        (self.root / 'host').mkdir(parents=True)
        self.path = self.root / 'host/record.snap'

    def tearDown(self):
        self.tmp.cleanup()

    def search(self, query, **kwargs):
        return ts.search(self.root, 'host', 'record.snap', query, **kwargs)

    def test_ansi_visible_unicode_occurrences(self):
        self.path.write_bytes('\x1b[31mERROR\x1b[0m ERROR\n😀错误 错误\n'.encode())
        r = self.search('error')
        self.assertEqual(r['matches'], [dict(line=1, start=0, end=5), dict(line=1, start=6, end=11)])
        self.assertEqual(r['match_total'], 2)
        self.assertEqual(self.search('31m')['matches'], [])
        self.assertEqual(self.search('^ERROR', regex=True)['matches'][0]['start'], 0)
        self.assertEqual(self.search('错误')['matches'], [dict(line=2, start=2, end=4), dict(line=2, start=5, end=7)])
        self.assertEqual(self.search(r'错.', regex=True)['matches'], self.search('错误')['matches'])

    def test_spaces_case_and_literal_metacharacters(self):
        self.path.write_text('app serv app_serv app INFO serv\n[ERR] err ERROR\n', encoding='utf-8')
        self.assertEqual(self.search('app serv')['match_total'], 1)
        self.assertEqual(self.search('[ERR]')['match_total'], 1)
        self.assertEqual(self.search('err', case_sensitive=True)['match_total'], 1)
        self.assertEqual(self.search(' ')['match_total'], 7)
        self.assertEqual(self.search('')['match_total'], 0)

    def test_zero_width_and_limit(self):
        self.path.write_text('hit hit hit\nlast', encoding='utf-8')
        r = self.search('hit', limit=2)
        self.assertEqual((r['match_total'], len(r['matches']), r['limited']), (3, 2, True))
        r = self.search('^', regex=True)
        self.assertEqual(r['matches'], [dict(line=1, start=0, end=0), dict(line=2, start=0, end=0)])

    def test_gbk_and_page_mapping(self):
        self.path.write_bytes(b'\x1b[31m' + '错误'.encode('gbk') + b'\x1b[0m\r\nnext\nlast')
        self.assertEqual(self.search('错误')['matches'], [dict(line=1, start=0, end=2)])
        self.assertEqual(ts.text_page(self.root, 'host', 'record.snap', 0, 2)['lines'], ['错误', 'next'])
        self.assertEqual(ts.text_page(self.root, 'host', 'record.snap', -1, 2),
                         dict(lines=['last'], start=2, total_lines=3))

    def test_cache_separates_roots(self):
        self.path.write_bytes(b'first')
        other = Path(self.tmp.name) / 'other'
        (other / 'host').mkdir(parents=True)
        p = other / 'host/record.snap'
        p.write_bytes(b'other')
        import os
        st = self.path.stat()
        os.utime(p, ns=(st.st_atime_ns, st.st_mtime_ns))
        self.assertEqual(ts.text_page(self.root, 'host', 'record.snap')['lines'], ['first'])
        self.assertEqual(ts.text_page(other, 'host', 'record.snap')['lines'], ['other'])

    def test_regex_errors_and_deadline(self):
        self.path.write_bytes(b'a' * 100000 + b'!')
        with self.assertRaisesRegex(ValueError, '无效'):
            self.search('(', regex=True)
        started = time.monotonic()
        with self.assertRaisesRegex(ValueError, '超时'):
            self.search('(a+)+$', regex=True, timeout=0.05)
        self.assertLess(time.monotonic() - started, 1)


class HttpSearchTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / 'host').mkdir()
        self.path = self.root / 'host/record.snap'
        self.path.write_bytes(b'first\n\x1b[31mERROR\x1b[0m ERROR\nlast')
        tree = ast.parse((SOURCE / 'main.py').read_text(encoding='utf-8-sig'))
        names = {'_snap_read_job', 'api_termsnap_lines', 'api_termsnap_search', 'api_termsnap_list'}
        nodes = [n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name in names]
        self.env = dict(asyncio=asyncio, web=web, term_snapshot=ts, SNAP_ROOT=self.root, _snap_read_tasks=set(),
                        json_ok=lambda data: web.json_response(dict(ok=True, data=data)),
                        json_err=lambda message, code=400: web.json_response(dict(ok=False, message=message), status=code))
        exec(compile(ast.Module(body=nodes, type_ignores=[]), str(SOURCE/'main.py'), 'exec'), self.env)
        app = web.Application()
        app.router.add_get('/list', self.env['api_termsnap_list'])
        async def ping(request):
            return web.json_response({'alive': True})
        app.router.add_get('/ping', ping)
        app.router.add_get('/lines', self.env['api_termsnap_lines'])
        app.router.add_get('/search', self.env['api_termsnap_search'])
        self.client = TestClient(TestServer(app))
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()
        if self.env['_snap_read_tasks']:
            await asyncio.gather(*list(self.env['_snap_read_tasks']), return_exceptions=True)
        self.tmp.cleanup()

    async def test_text_page_and_search_http(self):
        async with self.client.get('/lines?host=host&name=record.snap&format=text&count=2&tail=1') as r:
            self.assertEqual((await r.json())['data'], dict(lines=['last'], start=2, total_lines=3))
        async with self.client.get('/search', params=dict(host='host', name='record.snap', q='error')) as r:
            data = (await r.json())['data']
            self.assertEqual(data['match_total'], 2)
            self.assertEqual(data['matches'][1], dict(line=2, start=6, end=11))
        async with self.client.get('/lines?start=bad') as r:
            self.assertEqual(r.status, 400)

    async def test_search_does_not_stall_event_loop(self):
        self.path.write_bytes(b'a' * 100000 + b'!')
        request = asyncio.create_task(self.client.get('/search', params=dict(host='host', name='record.snap', q='(a+)+$', regex='1')))
        gaps = []
        while not request.done():
            start = time.monotonic()
            await asyncio.sleep(.02)
            gaps.append(time.monotonic() - start)
        response = await request
        self.assertIn('超时', (await response.json())['message'])
        self.assertGreater(len(gaps), 10)
        self.assertLess(max(gaps), .25)

    async def test_list_preserves_segments_and_empty_directory_semantics(self):
        (self.root / 'host/second.snap').write_bytes(b'next')
        (self.root / 'empty').mkdir()
        async with self.client.get('/list') as response:
            data = (await response.json())['data']
        self.assertEqual(len(data['hosts']), 1)
        self.assertEqual(len(data['hosts'][0]['segs']), 2)
        self.assertEqual(data['stats']['segments'], 2)

    async def test_slow_list_scan_keeps_http_event_loop_responsive(self):
        import types
        entered, release = threading.Event(), threading.Event()
        def scan(root):
            entered.set()
            release.wait(2)
            return {'hosts': []}
        self.env['term_snapshot'] = types.SimpleNamespace(list_all=scan)
        request = asyncio.create_task(self.client.get('/list'))
        try:
            self.assertTrue(await asyncio.to_thread(entered.wait, 1))
            # The handler must keep waiting in its worker while other HTTP work runs.
            self.assertFalse(request.done())
            start = time.monotonic()
            async with self.client.get('/ping') as response:
                self.assertEqual(await response.json(), {'alive': True})
            self.assertLess(time.monotonic() - start, .25)
            self.assertFalse(request.done())
        finally:
            release.set()
            response = await request
            self.assertTrue((await response.json())['ok'])

    async def test_cancelled_request_retains_worker_slot(self):
        release = threading.Event()
        def wait():
            release.wait(3)
        job = self.env['_snap_read_job']
        a = asyncio.create_task(job(wait)); b = asyncio.create_task(job(wait))
        await asyncio.sleep(.05)
        a.cancel(); b.cancel()
        await asyncio.gather(a, b, return_exceptions=True)
        try:
            with self.assertRaisesRegex(ValueError, '正在读取'):
                await job(lambda: None)
        finally:
            release.set()
            await asyncio.gather(*list(self.env['_snap_read_tasks']))
        self.assertFalse(self.env['_snap_read_tasks'])


if __name__ == '__main__':
    unittest.main()

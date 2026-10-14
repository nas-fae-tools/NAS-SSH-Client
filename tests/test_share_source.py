"""固定 SSH 匿名分享安全测试；无真实网络、NAS 登录或磁盘下载。"""
import ast
import asyncio
import copy
from http.cookies import SimpleCookie
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'source'))
import share_source as share

HOST = 'https://kfnas-8800p.cn73.ug.link'
DIRECTORY = '/volume1/docker/nasdiag-updates-lan/data/ssh-client'
COOKIE = 'share_cookie_' + share.SHARE_ID
PACKAGE = '2.11/ugreen-NAS-SSH-Client-v2.11.exe'
MANIFEST = b'{"product":"ugreen-nas-ssh-client","version":"2.11"}'


def envelope(data):
    return {'code': 200, 'msg': 'success', 'data': data}


def file_record(name, directory=DIRECTORY, file_type=0, size=None):
    return {'name': name, 'path': directory + '/' + name,
            'file_type': file_type, 'size': len(MANIFEST) if size is None else size}


def fixtures(package=False):
    roots = [{'path': DIRECTORY, 'name': 'ssh-client', 'file_type': 1, 'permission_mask': 4}]
    result = [
        {'json': envelope({'alias': share.ALIAS, 'relayDomain': 'cn73.ug.link'})},
        {'json': envelope({'expired': False, 'visit_limit_reached': False,
                           'file_not_exist': False, 'share_type': 2,
                           'has_password': False, 'has_download': True, 'expired_time': 0})},
        {'json': envelope({'status': 0, 'file_info': roots}),
         'cookies': {COOKIE: 'anonymous-test-value', 'admin_session': 'must-not-accept'}},
    ]
    if package:
        result.extend([
            {'json': envelope({'status': 0, 'total': 1,
                               'files': [file_record('2.11', file_type=1, size=0)]})},
            {'json': envelope({'status': 0, 'total': 1,
                               'files': [file_record(PACKAGE.split('/')[1],
                                                     DIRECTORY + '/2.11', size=6)]})},
        ])
    else:
        result.append({'json': envelope({'status': 0, 'total': 1,
                                         'files': [file_record('latest.json')]})})
    result.extend([
        {'json': envelope({'result': '0123456789abcdef0123456789abcdef'})},
        {'chunks': [b'MZ', b'1234'] if package else [MANIFEST[:10], MANIFEST[10:]],
         'media': 'application/octet-stream' if package else 'text/plain; charset=utf-8'},
    ])
    return result


class FakeStream:
    def __init__(self, spec):
        self.spec = spec

    async def iter_chunked(self, size):
        assert size == 65536
        for chunk in self.spec['chunks']:
            if self.spec.get('gate') is not None:
                self.spec['gate'].set()
                await asyncio.Future()
            if self.spec.get('delay'):
                await asyncio.sleep(self.spec['delay'])
            if isinstance(chunk, BaseException):
                raise chunk
            yield chunk


class FakeResponse:
    def __init__(self, session, url, spec):
        from yarl import URL
        self.session, self.spec = session, spec
        self.url = URL(spec.get('url', url))
        self.status = spec.get('status', 200)
        self.history = spec.get('history', ())
        self.headers = {'Content-Type': spec.get('media', 'application/json'),
                        'Content-Encoding': spec.get('encoding', 'identity')}
        if 'json' in spec:
            spec['chunks'] = [json.dumps(spec['json']).encode()]
        self.content_length = spec.get('length', sum(len(c) for c in spec['chunks']
                                                    if isinstance(c, bytes)))
        self.content = FakeStream(spec)

    async def __aenter__(self):
        if 'cookies' in self.spec:
            cookies = SimpleCookie()
            for key, value in self.spec['cookies'].items():
                cookies[key] = value
                cookies[key]['path'] = '/'
            self.session.jar.update_cookies(cookies, self.url)
        return self

    async def __aexit__(self, *args):
        return False


class FakeSession:
    def __init__(self, harness, kwargs):
        self.harness, self.jar = harness, kwargs['cookie_jar']
        self.closed = False
        harness.sessions.append(self)
        harness.options.append(kwargs)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        self.closed = True

    def request(self, method, url, **kwargs):
        self.harness.calls.append((method, url, copy.deepcopy(kwargs)))
        if not self.harness.specs:
            raise AssertionError('不允许额外请求、重试或遍历')
        spec = self.harness.specs.pop(0)
        if 'error' in spec:
            raise spec['error']
        return FakeResponse(self, url, spec)


class Harness:
    def __init__(self, specs):
        self.specs = specs
        self.calls, self.sessions, self.options = [], [], []

    def session(self, **kwargs):
        return FakeSession(self, kwargs)


class ValidationTests(unittest.TestCase):
    def test_fixed_share_validation(self):
        self.assertEqual(share.validate_share_source(share.DEFAULT_SHARE_SOURCE),
                         share.DEFAULT_SHARE_SOURCE)
        self.assertEqual(share.validate_share_source(share.DEFAULT_SHARE_SOURCE.replace(
            'https://ug.link/', 'https://www.ug.link/')), share.DEFAULT_SHARE_SOURCE)

    def test_reject_hostile_share_urls(self):
        default = share.DEFAULT_SHARE_SOURCE
        for url in (None, '', default.replace('https:', 'http:'),
                    default.replace('ug.link/', 'ug.link:443/'),
                    default.replace('ug.link/', 'user:pass@ug.link/'),
                    default.replace('ug.link/', 'evil.example/'),
                    default.replace('kfnas-8800p', 'other-nas'), default + '#',
                    default + '&id=' + share.SHARE_ID, default + '&password=',
                    default.replace(share.SHARE_ID, '0' * 32),
                    default.replace('/filemgr/', '/%66ilemgr/'),
                    default.replace('/filemgr/', '/x/../filemgr/'),
                    default.replace('/filemgr/', '\\filemgr/'), default + '\n',
                    default.replace('/?id=', '?id='), default.replace('ug.link/', 'ug.link./')):
            with self.subTest(url=url), self.assertRaises(share.ShareError):
                share.ShareSource(url)

    def test_import_is_stdlib_only_and_does_not_load_gui(self):
        tree = ast.parse((ROOT / 'source/share_source.py').read_text(encoding='utf-8'))
        for node in tree.body:
            if isinstance(node, ast.Import):
                self.assertTrue(all(alias.name.split('.')[0] in sys.stdlib_module_names
                                    for alias in node.names))
            elif isinstance(node, ast.ImportFrom):
                self.assertIn(node.module.split('.')[0], sys.stdlib_module_names)
        script = ('import sys; sys.path.insert(0, ' + repr(str(ROOT / 'source')) + '); '
                  'import share_source; assert "aiohttp" not in sys.modules; '
                  'assert "webview" not in sys.modules; assert "updater" not in sys.modules')
        subprocess.run([sys.executable, '-B', '-S', '-c', script], check=True,
                       capture_output=True, text=True)


class ShareTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        import aiohttp
        self.aiohttp = aiohttp

    async def run_manifest(self, specs, **kwargs):
        harness = Harness(specs)
        with patch.object(self.aiohttp, 'ClientSession', harness.session):
            result = await share.ShareSource().read_manifest(**kwargs)
        return result, harness

    async def assert_rejected(self, specs, pattern=None, **kwargs):
        harness = Harness(specs)
        with patch.object(self.aiohttp, 'ClientSession', harness.session):
            with self.assertRaises(share.ShareError) as error:
                await share.ShareSource().read_manifest(**kwargs)
        if pattern:
            self.assertIn(pattern, str(error.exception))
        self.assertTrue(all(session.closed for session in harness.sessions))
        return harness

    async def test_manifest_actual_queries_and_headers(self):
        raw, h = await self.run_manifest(fixtures())
        self.assertEqual(raw, MANIFEST)
        self.assertEqual(len(h.calls), 6)
        self.assertEqual(h.calls[0][0:2], ('POST', share._LOOKUP))
        self.assertEqual(h.calls[0][2]['json'], {'alias': share.ALIAS})
        self.assertEqual(h.calls[0][2]['headers']['lang'], 'zh-CN')
        self.assertEqual(h.calls[0][2]['headers']['Origin'], 'https://www.ug.link')
        endpoints = ['queryShareInfo', 'externalVerifySharePassword',
                     'getShearDirFileList', 'addPathsByShareId', 'shareDownloadFile']
        for call, endpoint in zip(h.calls[1:], endpoints):
            self.assertEqual(call[1], HOST + share._API + endpoint)
            self.assertFalse(call[2]['allow_redirects'])
            self.assertIsNone(call[2]['proxy'])
            headers = call[2]['headers']
            self.assertEqual(headers['Origin'], HOST)
            self.assertEqual(headers['Referer'], HOST + '/filemgr/share-download/?id=' + share.SHARE_ID)
            self.assertEqual(headers['Accept-Encoding'], 'identity')
            self.assertEqual(headers['UG-Agent'], 'PC/WEB')
            self.assertEqual(headers['X-Specify-Language'], 'zh-CN')
            self.assertNotIn('Cookie', headers)
            self.assertNotIn('Authorization', headers)
        self.assertEqual(h.calls[1][2]['params'], {'share_id': share.SHARE_ID})
        self.assertEqual(h.calls[2][2]['json'],
                         {'share_id': share.SHARE_ID, 'password': '', 'no_count': False})
        self.assertEqual(h.calls[3][2]['json'],
                         {'token': '', 'share_id': share.SHARE_ID, 'password': '',
                          'path': DIRECTORY, 'page': 1, 'limit': 1000, 'sort_type': 1,
                          'as_dir': False, 'reverse': True, 'file_exts': []})
        self.assertEqual(h.calls[4][2]['json'],
                         {'paths': [DIRECTORY + '/latest.json'], 'share_id': share.SHARE_ID})
        self.assertEqual(h.calls[5][2]['params'],
                         {'coding': 'true', 'share_id': share.SHARE_ID, 'password': '',
                          'task_id': '0123456789abcdef0123456789abcdef'})
        self.assertFalse(h.options[0]['trust_env'])
        self.assertFalse(h.options[0]['auto_decompress'])
        self.assertEqual([cookie.key for cookie in h.sessions[0].jar], [COOKIE])
        self.assertTrue(h.sessions[0].closed)

    async def test_hostile_lookup(self):
        for domain in ('evil.example', 'cn0.ug.link', 'cn01.ug.link', 'cn73.ug.link.evil',
                       'cn73.ug.link:443', '127.0.0.1', 'https://cn73.ug.link', None):
            specs = fixtures()
            specs[0]['json']['data']['relayDomain'] = domain
            with self.subTest(domain=domain):
                h = await self.assert_rejected(specs)
                self.assertEqual(len(h.calls), 1)
        specs = fixtures()
        specs[0]['json']['data']['alias'] = 'other'
        await self.assert_rejected(specs)

    async def test_old_root_and_cross_product(self):
        for key, value in (('path', DIRECTORY.rsplit('/', 1)[0]),
                           ('path', DIRECTORY + '/../nasdiag'), ('name', 'nasdiag'),
                           ('file_type', 0), ('file_type', True), ('permission_mask', 7)):
            specs = fixtures()
            specs[2]['json']['data']['file_info'][0][key] = value
            with self.subTest(key=key, value=value):
                h = await self.assert_rejected(specs)
                self.assertEqual(len(h.calls), 3)

    async def test_multiple_or_missing_roots(self):
        for roots in ([], {}, None):
            specs = fixtures()
            specs[2]['json']['data']['file_info'] = roots
            await self.assert_rejected(specs)
        specs = fixtures()
        specs[2]['json']['data']['file_info'] *= 2
        await self.assert_rejected(specs)

    async def test_missing_or_wrong_cookie(self):
        for cookies in ({}, {'admin_session': 'secret'}, {COOKIE: ''},
                        {'share_cookie_' + '0' * 32: 'wrong'}):
            specs = fixtures()
            specs[2]['cookies'] = cookies
            await self.assert_rejected(specs, 'Cookie')

    async def test_cookiejar_only_accepts_share_cookie_from_verified_host(self):
        _, h = await self.run_manifest(fixtures())
        from yarl import URL
        jar = h.sessions[0].jar
        jar.clear()
        for url in ('https://evil.example/', 'http://kfnas-8800p.cn73.ug.link/',
                    HOST + ':444/', 'https://api.ugnas.com/'):
            jar.update_cookies({COOKIE: 'wrong'}, URL(url))
            self.assertEqual(len(jar), 0)
        jar.update_cookies({COOKIE: 'ok', 'admin': 'bad'}, URL(HOST))
        self.assertEqual([cookie.key for cookie in jar], [COOKIE])

    async def test_expired_password_internal_or_write_share(self):
        for key, value in (('expired', True), ('visit_limit_reached', True),
                           ('file_not_exist', True), ('has_password', True),
                           ('share_type', 1), ('share_type', True), ('has_download', False),
                           ('expired_time', 1), ('expired_time', False),
                           ('has_upload', True), ('has_write', True), ('expired', 0)):
            specs = fixtures()
            specs[1]['json']['data'][key] = value
            with self.subTest(key=key):
                h = await self.assert_rejected(specs)
                self.assertEqual(len(h.calls), 2)
        specs = fixtures()
        del specs[1]['json']['data']['has_password']
        await self.assert_rejected(specs)

    async def test_wrong_manifest_file(self):
        for key, value in (('path', DIRECTORY + '/../latest.json'), ('name', 'other.json'),
                           ('file_type', 1), ('size', 65537), ('size', 0), ('size', True)):
            specs = fixtures()
            specs[3]['json']['data']['files'][0][key] = value
            with self.subTest(key=key):
                h = await self.assert_rejected(specs)
                self.assertEqual(len(h.calls), 4)

    async def test_duplicate_file_or_incomplete_directory(self):
        for mode in ('duplicate', 'pagination', 'wrong-total', 'missing', 'bad-file'):
            specs = fixtures()
            data = specs[3]['json']['data']
            if mode == 'duplicate':
                data['files'] *= 2
                data['total'] = 2
            elif mode == 'pagination':
                data['total'] = 1001
            elif mode == 'wrong-total':
                data['total'] = 2
            elif mode == 'missing':
                data['files'] = []
                data['total'] = 0
            else:
                data['files'] = ['bad']
            await self.assert_rejected(specs)

    async def test_redirects_rejected_at_every_stage(self):
        for index in range(6):
            specs = fixtures()
            specs[index]['status'] = 302
            with self.subTest(index=index):
                await self.assert_rejected(specs, 'HTTP')
        specs = fixtures()
        specs[-1]['url'] = 'https://evil.example/latest.json'
        await self.assert_rejected(specs, '主机')
        specs = fixtures()
        specs[-1]['history'] = (object(),)
        await self.assert_rejected(specs, '重定向')

    async def test_compressed_responses_rejected_at_every_stage(self):
        for index in range(6):
            specs = fixtures()
            specs[index]['encoding'] = 'gzip'
            await self.assert_rejected(specs, '压缩')

    async def test_large_html_and_login_page(self):
        specs = fixtures()
        specs[-1].update(chunks=[b'<html>' + b'x' * 70000], media='text/html')
        await self.assert_rejected(specs, '网页')
        specs = fixtures()
        specs[-1].update(chunks=[b'<html>'], length=None)
        await self.assert_rejected(specs, '不完整')
        specs = fixtures()
        specs[-1].update(chunks=[b'x' * 70000], length=None)
        await self.assert_rejected(specs, '超过')

    async def test_manifest_non_json_updates_error_state(self):
        specs = fixtures()
        specs[-1]['chunks'] = [b'x' * len(MANIFEST)]
        h = Harness(specs)
        source = share.ShareSource()
        with patch.object(self.aiohttp, 'ClientSession', h.session):
            with self.assertRaises(share.ShareError):
                await source.read_manifest()
        self.assertEqual(source.status()['state'], 'error')

    async def test_api_size_and_invalid_json(self):
        for body in (b'x' * (share._MAX_API + 1), b'{"code":200,"code":200}',
                     b'{"code":NaN}', b'[]', b'\xff', b'<html>'):
            specs = fixtures()
            specs[0] = {'chunks': [body], 'length': None}
            await self.assert_rejected(specs)

    async def test_bad_api_codes_and_verify_status(self):
        for index in range(5):
            specs = fixtures()
            specs[index]['json']['code'] = 407
            await self.assert_rejected(specs)
        specs = fixtures()
        specs[2]['json']['data']['status'] = 1
        await self.assert_rejected(specs)

    async def test_task_token_restricted_and_never_public(self):
        for task in (None, '', 'x' * 129, 'a/b', 'a+b=', 'x?token=secret', {'task_id': 'x'}):
            specs = fixtures()
            specs[4]['json']['data']['result'] = task
            h = await self.assert_rejected(specs, '任务格式')
            self.assertEqual(len(h.calls), 5)
        source = share.ShareSource()
        h = Harness(fixtures())
        with patch.object(self.aiohttp, 'ClientSession', h.session):
            await source.read_manifest()
        status = source.status()
        self.assertEqual(set(status), {'state', 'label', 'node', 'host'})
        self.assertNotIn('task_id', repr(status))
        self.assertNotIn('anonymous-test-value', repr(source.__dict__))

    async def test_fresh_session_cookie_and_discovery_each_call(self):
        source = share.ShareSource()
        specs = fixtures() + fixtures()
        specs[6]['json']['data']['relayDomain'] = 'cn74.ug.link'
        h = Harness(specs)
        with patch.object(self.aiohttp, 'ClientSession', h.session):
            await source.read_manifest()
            await source.read_manifest()
        self.assertEqual(len(h.sessions), 2)
        self.assertIsNot(h.sessions[0].jar, h.sessions[1].jar)
        self.assertEqual(source.node, 'cn74')
        self.assertEqual(h.calls[6][1], share._LOOKUP)
        self.assertTrue(all(session.closed for session in h.sessions))

    async def test_stream_package_only_exact_version_directory(self):
        h = Harness(fixtures(package=True))
        received = []
        with patch.object(self.aiohttp, 'ClientSession', h.session):
            total = await share.ShareSource().stream_package(
                PACKAGE, 6, lambda chunk, total: received.append((chunk, total)))
        self.assertEqual(received, [(b'MZ', 2), (b'1234', 6)])
        self.assertEqual(total, 6)
        self.assertEqual(h.calls[3][2]['json']['path'], DIRECTORY)
        self.assertEqual(h.calls[4][2]['json']['path'], DIRECTORY + '/2.11')
        self.assertEqual(h.calls[5][2]['json']['paths'], [DIRECTORY + '/' + PACKAGE])
        self.assertEqual(len(h.calls), 7)

    async def test_reject_arbitrary_package_before_network(self):
        h = Harness([])
        with patch.object(self.aiohttp, 'ClientSession', h.session):
            for package in ('../latest.json', '/2.11/a.exe', PACKAGE + '?x=1',
                            PACKAGE.replace('2.11/', '2.10/'),
                            PACKAGE.replace('SSH-Client', 'Diag'), PACKAGE.replace('/', '%2f'),
                            PACKAGE.replace('/', '\\'), '65536.1/ugreen-NAS-SSH-Client-v65536.1.exe', None):
                with self.subTest(package=package), self.assertRaises(share.ShareError):
                    await share.ShareSource().stream_package(package, 6, lambda *args: None)
            for size in (True, 0, -1, 512 * 1024 * 1024 + 1, '6'):
                with self.assertRaises(share.ShareError):
                    await share.ShareSource().stream_package(PACKAGE, size, lambda *args: None)
        self.assertEqual(h.calls, [])
        self.assertEqual(h.sessions, [])

    async def test_package_size_mismatch_before_task(self):
        h = Harness(fixtures(package=True))
        with patch.object(self.aiohttp, 'ClientSession', h.session):
            with self.assertRaises(share.ShareError):
                await share.ShareSource().stream_package(PACKAGE, 7, lambda *args: None)
        self.assertEqual(len(h.calls), 5)

    async def test_package_short_overlong_and_wrong_media(self):
        for changes in ({'chunks': [b'MZ'], 'length': None},
                        {'chunks': [b'MZ12345'], 'length': None},
                        {'media': 'text/html'}, {'length': 7}):
            specs = fixtures(package=True)
            specs[-1].update(changes)
            h = Harness(specs)
            with patch.object(self.aiohttp, 'ClientSession', h.session):
                with self.assertRaises(share.ShareError):
                    await share.ShareSource().stream_package(PACKAGE, 6, lambda *args: None)

    async def test_partial_stream_is_not_retried_or_mixed(self):
        specs = fixtures(package=True)
        specs[-1].update(chunks=[b'MZ', self.aiohttp.ClientPayloadError(
            'secret-task-url-must-not-leak')], length=None)
        h, received = Harness(specs), []
        source = share.ShareSource()
        with patch.object(self.aiohttp, 'ClientSession', h.session):
            with self.assertRaises(share.ShareError) as error:
                await source.stream_package(PACKAGE, 6, lambda chunk, _: received.append(chunk))
        self.assertEqual(received, [b'MZ'])
        self.assertEqual(len(h.calls), 7)
        self.assertEqual(len(h.sessions), 1)
        self.assertNotIn('secret-task-url', str(error.exception))
        self.assertTrue(error.exception.__suppress_context__)
        self.assertEqual(source.host, '')

    async def test_connection_failure_next_call_rediscovers(self):
        source = share.ShareSource()
        h = Harness([{'error': self.aiohttp.ClientConnectionError('private-url')}] + fixtures())
        with patch.object(self.aiohttp, 'ClientSession', h.session):
            with self.assertRaises(share.ShareError):
                await source.read_manifest()
            self.assertEqual(source.host, '')
            self.assertEqual(await source.read_manifest(), MANIFEST)
        self.assertEqual(len(h.sessions), 2)
        self.assertEqual([call[1] for call in h.calls[:2]], [share._LOOKUP, share._LOOKUP])

    async def test_cancel_callback_before_network(self):
        h = Harness(fixtures())
        source = share.ShareSource()
        with patch.object(self.aiohttp, 'ClientSession', h.session):
            with self.assertRaises(asyncio.CancelledError):
                await source.read_manifest(cancelled=lambda: True)
        self.assertEqual(h.calls, [])
        self.assertEqual(source.status()['state'], 'cancelled')

    async def test_callback_cancels_between_chunks(self):
        h, received = Harness(fixtures(package=True)), []
        with patch.object(self.aiohttp, 'ClientSession', h.session):
            with self.assertRaises(asyncio.CancelledError):
                await share.ShareSource().stream_package(
                    PACKAGE, 6, lambda chunk, _: received.append(chunk), cancelled=lambda: bool(received))
        self.assertEqual(received, [b'MZ'])
        self.assertEqual(len(h.sessions), 1)
        self.assertTrue(h.sessions[0].closed)

    async def test_task_cancel_interrupts_pending_request(self):
        specs = fixtures()
        gate = asyncio.Event()
        specs[0]['gate'] = gate
        h = Harness(specs)
        source = share.ShareSource()
        with patch.object(self.aiohttp, 'ClientSession', h.session):
            task = asyncio.create_task(source.read_manifest())
            await gate.wait()
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertTrue(h.sessions[0].closed)
        self.assertEqual(source.status()['state'], 'cancelled')

    async def test_overall_deadline_covers_all_requests(self):
        specs = fixtures()
        for spec in specs:
            spec['delay'] = 0.04
        h = await self.assert_rejected(specs, '总时间', timeout=0.10)
        self.assertLess(len(h.calls), 6)

    async def test_synchronous_consumer_deadline(self):
        h = Harness(fixtures(package=True))
        received = []
        def consume(chunk, _):
            received.append(chunk)
            h.loop_time += 400
        h.loop_time = asyncio.get_running_loop().time()
        with patch.object(self.aiohttp, 'ClientSession', h.session), patch.object(
                asyncio.get_running_loop(), 'time', lambda: h.loop_time):
            with self.assertRaises(share.ShareError):
                await share.ShareSource().stream_package(PACKAGE, 6, consume)
        self.assertEqual(received, [b'MZ'])

    async def test_async_consumer_is_rejected(self):
        async def consume(*args):
            pass
        h = Harness(fixtures(package=True))
        with patch.object(self.aiohttp, 'ClientSession', h.session):
            with self.assertRaisesRegex(share.ShareError, '同步'):
                await share.ShareSource().stream_package(PACKAGE, 6, consume)

    async def test_consumer_exception_is_not_retried(self):
        class ConsumerCancelled(Exception):
            pass
        def consume(*args):
            raise ConsumerCancelled()
        h = Harness(fixtures(package=True))
        with patch.object(self.aiohttp, 'ClientSession', h.session):
            with self.assertRaises(ConsumerCancelled):
                await share.ShareSource().stream_package(PACKAGE, 6, consume)
        self.assertEqual(len(h.sessions), 1)
        self.assertTrue(h.sessions[0].closed)

    async def test_timeout_inputs_and_maximum_budget(self):
        for timeout in (0, -1, True, float('nan'), float('inf'), '20'):
            with self.assertRaises(share.ShareError):
                await share.ShareSource().read_manifest(timeout=timeout)
        _, h = await self.run_manifest(fixtures(), timeout=1000)
        self.assertEqual(h.options[0]['timeout'].total, 20)
        h = Harness(fixtures(package=True))
        with patch.object(self.aiohttp, 'ClientSession', h.session):
            await share.ShareSource().stream_package(PACKAGE, 6, lambda *args: None, timeout=1000)
        self.assertEqual(h.options[0]['timeout'].total, 300)


if __name__ == '__main__':
    unittest.main()

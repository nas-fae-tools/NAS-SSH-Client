"""隔离测试：网络仅 loopback，进程及 PE 就位使用 mock，不运行任何 EXE。"""
import asyncio
import base64
import copy
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'source'))
import updater as u
from aiohttp import web
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, utils

# 仅在测试内存中生成临时测试密钥，不读取或生成生产私钥。
KEY = ec.generate_private_key(ec.SECP256R1())
PUBLIC = base64.b64encode(KEY.public_key().public_bytes(
    serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)).decode()
DATA = b'MZ' + b'isolated package' * 8192


def signed(data=DATA, version='2.10', **changes):
    value = dict(product=u.PRODUCT, version=version,
                 package=f'{version}/NAS-SSH-Client-v{version}.exe',
                 size=len(data), sha256=hashlib.sha256(data).hexdigest(), notes='局域网更新说明')
    value.update(changes)
    signature = KEY.sign(u._json_bytes([value[k] for k in u._FIELDS]), ec.ECDSA(hashes.SHA256()))
    r, s = utils.decode_dss_signature(signature)
    value['sig'] = base64.b64encode(r.to_bytes(32, 'big') + s.to_bytes(32, 'big')).decode()
    return value


def pe_info(version='2.10.2026.106-1737'):
    return dict(FileVersion=version, ProductName=u.PE_PRODUCT, FileDescription=u.PE_PRODUCT)


class ManifestTests(unittest.TestCase):
    def test_numeric_versions(self):
        self.assertEqual(u.parse_version('2.09'), (2, 9))
        self.assertLess(u.parse_version('2.09'), u.parse_version('2.10'))
        self.assertGreater(u.parse_version('2.10'), u.parse_version('2.9'))
        self.assertEqual(u.parse_version('2.09'), u.parse_version('2.9'))
        for value in ('v2.10', '2.10.1.1', '2', '2.1e2', '2.-1', '2.65536', '02.10', 2.10):
            with self.subTest(value=value), self.assertRaises(u.UpdateError):
                u.parse_version(value)

    def test_signature_canonical_utf8_p1363(self):
        value = signed()
        self.assertEqual(u.verify_manifest(value, PUBLIC), value)
        self.assertEqual(len(base64.b64decode(value['sig'])), 64)
        self.assertNotIn(b'\\u', u._json_bytes([value[k] for k in u._FIELDS]))
        changed = dict(value, notes='被篡改')
        with self.assertRaises(u.UpdateError):
            u.verify_manifest(changed, PUBLIC)
        with self.assertRaises(u.UpdateError):
            u.verify_manifest(value)

    def test_signature_required(self):
        for sig in (None, '', 'not base64', base64.b64encode(b'x' * 63).decode()):
            value = signed()
            value['sig'] = sig
            with self.subTest(sig=sig), self.assertRaises(u.UpdateError):
                u.verify_manifest(value, PUBLIC)
        value.pop('sig')
        with self.assertRaises(u.UpdateError):
            u.verify_manifest(value, PUBLIC)

    def test_cross_product_and_paths(self):
        changes = [dict(product='diagnostic-assistant'), dict(version='2.10.1.1'),
                   dict(package='../evil.exe'), dict(package='https://1.1.1.1/evil.exe'),
                   dict(package='2.09/NAS-SSH-Client-v2.10.exe'),
                   dict(package='2.10/NAS-SSH-Client-v2.10.exe?x=1'),
                   dict(package='2.10\\NAS-SSH-Client-v2.10.exe'),
                   dict(package='2.10/%2e%2e/evil.exe'), dict(size=True), dict(size=0),
                   dict(size=u.MAX_PACKAGE_BYTES + 1), dict(sha256='A' * 64),
                   dict(notes='字' * 8192)]
        for change in changes:
            with self.subTest(change=change), self.assertRaises(u.UpdateError):
                u.verify_manifest(signed(**change), PUBLIC)
        with self.assertRaises(u.UpdateError):
            u.verify_manifest(dict(signed(), extra='x'), PUBLIC)

    def test_url_boundary(self):
        for url in ('http://10.0.0.1:8788/ssh-client/', 'https://172.31.0.2/',
                    'http://192.168.1.2/', 'http://127.0.0.1:65535/'):
            self.assertEqual(u.validate_source(url), url)
        for url in ('http://example.com/', 'http://8.8.8.8/', 'http://169.254.1.1/',
                    'http://100.64.1.1/', 'http://0.0.0.0/', 'http://[::1]/',
                    'http://127.0.0.1:0/', 'http://127.0.0.1:65536/',
                    'http://u:p@127.0.0.1/', 'http://127.0.0.1/?',
                    'http://127.0.0.1/#', 'http://127.0.0.1/../',
                    'http://127.0.0.1/%2e%2e/', 'http://127.0.0.1/a',
                    'http://127.0.0.1/\\evil/', 'ftp://127.0.0.1/',
                    'http://127.0.0.1/\n'):
            with self.subTest(url=url), self.assertRaises(u.UpdateError):
                u.validate_source(url)

    def test_duplicate_json(self):
        with self.assertRaises(u.UpdateError):
            u._decode_json(b'{"version":"2.10","version":"2.9"}')
        with self.assertRaises(u.UpdateError):
            u._decode_json(b'{"size":NaN}')

    def test_package_checks(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'package.exe'
            path.write_bytes(DATA)
            with mock.patch.object(u, '_read_pe_info', return_value=pe_info()):
                u.verify_package(path, signed(), PUBLIC)
                for manifest in (signed(size=len(DATA) - 1), signed(sha256='0' * 64)):
                    with self.assertRaises(u.UpdateError):
                        u.verify_package(path, manifest, PUBLIC)
            for info in (pe_info('2.09.2026.106-1737'), dict(pe_info(), ProductName='Other'),
                         dict(pe_info(), FileDescription='Other')):
                with mock.patch.object(u, '_read_pe_info', return_value=info), self.assertRaises(u.UpdateError):
                    u.verify_package(path, signed(), PUBLIC)

    @unittest.skipUnless(os.name == 'nt', '基底资源仅在 Windows 上读取')
    def test_real_base_pe_read_only(self):
        path = Path(__file__).resolve().parents[1] / 'base/NAS-SSH-Client-v1.34.exe'
        info = u._product_info(path)
        self.assertEqual(info['ProductName'], 'NAS SSH Client')
        self.assertEqual(u.read_pe_version(path), '1.34.2026.827-1949')

    def test_reparse_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'file'
            path.write_bytes(b'x')
            info = mock.Mock(st_mode=0o100600, st_file_attributes=0x400)
            with mock.patch.object(Path, 'lstat', return_value=info), self.assertRaises(u.UpdateError):
                u._safe_path(path)


class NetworkTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.manifest = signed()
        self.mode = 'normal'
        self.started = asyncio.Event()
        self.finish = asyncio.Event()
        self.external = 0
        self.package_hits = 0
        self.runner = web.AppRunner(self.application())
        await self.runner.setup()
        self.site = web.TCPSite(self.runner, '127.0.0.1', 0)
        await self.site.start()
        port = self.site._server.sockets[0].getsockname()[1]
        self.source = f'http://127.0.0.1:{port}/'
        self.client = u.UpdateClient(self.source, '2.09', self.root / 'updates', PUBLIC)

    def application(self):
        app = web.Application()
        app.router.add_get('/latest.json', self.handle_manifest)
        app.router.add_get('/2.10/NAS-SSH-Client-v2.10.exe', self.handle_package)
        app.router.add_get('/redirect-target', self.handle_external)
        return app

    async def handle_external(self, request):
        self.external += 1
        return web.Response(body=DATA)

    async def handle_manifest(self, request):
        if self.mode == 'manifest_redirect':
            return web.Response(status=302, headers={'Location': '/redirect-target'})
        if self.mode == 'manifest_large':
            return web.Response(body=b'x' * (u.MAX_MANIFEST_BYTES + 1))
        if self.mode == 'manifest_large_stream':
            response = web.StreamResponse()
            await response.prepare(request)
            try:
                await response.write(b'x' * (u.MAX_MANIFEST_BYTES + 1))
                await response.write_eof()
            except ConnectionError:
                pass
            return response
        if self.mode == 'compressed':
            return web.Response(body=b'x', headers={'Content-Encoding': 'gzip'})
        if self.mode == 'slow_check':
            self.started.set()
            await self.finish.wait()
        return web.Response(body=u._json_bytes(self.manifest))

    async def handle_package(self, request):
        self.package_hits += 1
        self.last_package_query = dict(request.query)
        if self.mode == 'redirect':
            return web.Response(status=307, headers={'Location': 'http://8.8.8.8/evil.exe'})
        if self.mode == 'wrong_hash':
            return web.Response(body=b'x' * len(DATA))
        if self.mode == 'oversize':
            return web.Response(body=DATA + b'x')
        if self.mode == 'undersize':
            return web.Response(body=DATA[:-1])
        if self.mode == 'oversize_stream':
            response = web.StreamResponse()
            await response.prepare(request)
            try:
                await response.write(DATA + b'x')
                await response.write_eof()
            except ConnectionError:
                pass
            return response
        if self.mode == 'slow':
            response = web.StreamResponse()
            await response.prepare(request)
            await response.write(DATA[:1024])
            self.started.set()
            await self.finish.wait()
            try:
                await response.write(DATA[1024:])
                await response.write_eof()
            except ConnectionError:
                pass
            return response
        return web.Response(body=DATA)

    async def asyncTearDown(self):
        self.finish.set()
        await self.runner.cleanup()
        self.temporary.cleanup()

    async def test_check_download(self):
        with mock.patch.object(u, '_read_pe_info', return_value=pe_info()), \
                mock.patch.dict(os.environ, {'HTTP_PROXY': 'http://127.0.0.1:1',
                                             'ALL_PROXY': 'http://127.0.0.1:1'}):
            self.assertEqual((await self.client.check())['version'], '2.10')
            self.assertTrue(self.client.status()['available'])
            result = await self.client.download()
        self.assertEqual(Path(result).read_bytes(), DATA)
        self.assertEqual(self.last_package_query, {'sha256': self.manifest['sha256']})
        self.assertEqual(self.client.status()['state'], 'downloaded')
        self.assertEqual(self.client.status()['progress'], 1.0)
        self.assertFalse(self.client.status()['busy'])
        self.assertFalse(list(self.root.rglob('*.part')))

    async def test_download_reuses_cached_package(self):
        """v2.13: 重复点击下载不再整包重拉——同内容包只从服务器拉一次。"""
        with mock.patch.object(u, '_read_pe_info', return_value=pe_info()):
            await self.client.check()
            first = await self.client.download()
            second = await self.client.download()
        self.assertEqual(Path(first), Path(second))
        self.assertEqual(self.package_hits, 1)
        exes = list(self.root.rglob('*.exe'))
        self.assertEqual(len(exes), 1, '不得堆积随机名重复副本')
        self.assertEqual(Path(first).read_bytes(), DATA)
        self.assertEqual(self.client.status()['state'], 'downloaded')

    async def test_download_cleans_duplicate_copies(self):
        """v2.13: 历史随机名堆积的同内容副本在下载后自动清理。"""
        downloads = self.root / 'updates'
        downloads.mkdir(parents=True, exist_ok=True)
        dup = downloads / 'NAS-SSH-Client-v2.10-deadbeefdeadbeefdeadbeefdeadbeef.exe'
        dup.write_bytes(DATA)
        with mock.patch.object(u, '_read_pe_info', return_value=pe_info()):
            await self.client.check()
            await self.client.download()
        self.assertFalse(dup.exists())

    async def test_corrupt_cached_package_is_redownloaded(self):
        """v2.13: 缓存包损坏（大小同但哈希不符）时必须重新下载覆盖。"""
        downloads = self.root / 'updates'
        downloads.mkdir(parents=True, exist_ok=True)
        manifest = self.manifest
        bad = downloads / (f'NAS-SSH-Client-v{manifest["version"]}'
                           f'-{manifest["sha256"][:32]}.exe')
        bad.write_bytes(b'x' * manifest['size'])
        with mock.patch.object(u, '_read_pe_info', return_value=pe_info()):
            await self.client.check()
            result = await self.client.download()
        self.assertEqual(Path(result).read_bytes(), DATA)
        self.assertEqual(self.package_hits, 1)

    def test_target_name_pattern(self):
        """v2.13: 目标名放宽——分发改名 NAS-SSH-Client*.exe 也可安全更新。"""
        self.assertTrue(u._TARGET.fullmatch('NAS-SSH-Client.exe'))
        self.assertTrue(u._TARGET.fullmatch('UGREEN-nas-ssh-client-v2.10.EXE'))
        self.assertTrue(u._TARGET.fullmatch('NAS-SSH-Client.exe'))
        self.assertTrue(u._TARGET.fullmatch('NAS-SSH-Client-v2.12.exe'))
        self.assertFalse(u._TARGET.fullmatch('client.exe'))
        self.assertFalse(u._TARGET.fullmatch('NAS-SSH-Client-backup.exe'))

    async def test_cross_major_directly_downloads_latest(self):
        self.manifest = signed(version='4.20')
        # 使用同一签名协议，验证只请求最新包，不请求中间版本。
        calls = []
        async def stream(url, limit, timeout, consumer):
            calls.append(url)
            consumer(DATA, len(DATA))
            return len(DATA)
        await self.client.check()
        self.assertEqual(self.client.manifest['version'], '4.20')
        with mock.patch.object(self.client, '_stream', side_effect=stream), \
                mock.patch.object(u, '_read_pe_info', return_value=pe_info('4.20.2026.1013-1425')):
            await self.client.download()
        self.assertEqual(calls, [self.source + self.manifest['package'] + '?sha256=' + self.manifest['sha256']])

    async def test_no_downgrade_or_same_version(self):
        for current in ('2.10', '2.11'):
            client = u.UpdateClient(self.source, current, self.root / 'updates', PUBLIC)
            await client.check()
            self.assertFalse(client.status()['available'])
            with self.assertRaises(u.UpdateError):
                await client.download()
        self.manifest = signed(version='2.9')
        await self.client.check()
        self.assertFalse(self.client.status()['available'])
        with self.assertRaises(u.UpdateError):
            await self.client.download()

    async def test_invalid_manifest_resets_availability(self):
        await self.client.check()
        self.manifest['sig'] = ''
        with self.assertRaises(u.UpdateError):
            await self.client.check()
        self.assertFalse(self.client.status()['available'])
        self.assertIsNone(self.client.manifest)

    async def test_reject_manifest_responses(self):
        for mode in ('manifest_redirect', 'manifest_large', 'manifest_large_stream', 'compressed'):
            self.mode = mode
            with self.subTest(mode=mode), self.assertRaises(u.UpdateError):
                await self.client.check()
        self.assertEqual(self.external, 0)

    async def test_download_errors_remove_partial(self):
        await self.client.check()
        for mode in ('redirect', 'wrong_hash', 'oversize', 'undersize', 'oversize_stream'):
            self.mode = mode
            with self.subTest(mode=mode), self.assertRaises(u.UpdateError):
                await self.client.download()
            self.assertFalse(list(self.root.rglob('*.part')))
            self.assertIsNone(self.client.downloaded_path)
        self.assertEqual(self.external, 0)

    async def test_cancel_and_operation_mutex(self):
        await self.client.check()
        self.mode = 'slow'
        task = asyncio.create_task(self.client.download())
        await asyncio.wait_for(self.started.wait(), 2)
        self.assertTrue(self.client.status()['busy'])
        with self.assertRaises(u.UpdateError):
            await self.client.check()
        # cancel 可从 UI 线程调用。
        await asyncio.to_thread(self.client.cancel)
        # UI 线程先设取消标志再调度 task.cancel；流读取可能先观察到标志。
        # 两条路径都必须完成下方相同的状态、互斥和临时文件清理断言。
        with self.assertRaises((asyncio.CancelledError, u.UpdateCancelled)):
            await task
        self.finish.set()
        self.assertEqual(self.client.status()['state'], 'cancelled')
        self.assertFalse(self.client.status()['busy'])
        self.assertFalse(list(self.root.rglob('*.part')))
        self.mode = 'normal'
        await self.client.check()
        self.assertTrue(self.client.status()['available'])

    async def test_download_cancel_flag_before_scheduled_task_cancel(self):
        await self.client.check()
        self.mode = 'slow'
        task = asyncio.create_task(self.client.download())
        await asyncio.wait_for(self.started.wait(), 2)
        # 暂缓 task.cancel 的效果，确定性覆盖网络循环先读取取消标志的路径。
        with mock.patch.object(task, 'cancel', return_value=False) as scheduled_cancel:
            await asyncio.to_thread(self.client.cancel)
            self.finish.set()
            with self.assertRaises(u.UpdateCancelled):
                await task
            self.assertTrue(scheduled_cancel.called)
        self.assertEqual(self.client.status()['state'], 'cancelled')
        self.assertFalse(self.client.status()['busy'])
        self.assertIsNone(self.client.downloaded_path)
        self.assertFalse(list(self.root.rglob('*.part')))
        self.assertEqual(self.external, 0)
        self.mode = 'normal'
        await self.client.check()
        self.assertTrue(self.client.status()['available'])

    async def test_download_external_task_cancel(self):
        await self.client.check()
        self.mode = 'slow'
        task = asyncio.create_task(self.client.download())
        await asyncio.wait_for(self.started.wait(), 2)
        # 不设置客户端取消标志，确定性覆盖 asyncio 任务取消路径。
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.finish.set()
        self.assertEqual(self.client.status()['state'], 'cancelled')
        self.assertFalse(self.client.status()['busy'])
        self.assertIsNone(self.client.downloaded_path)
        self.assertFalse(list(self.root.rglob('*.part')))
        self.assertEqual(self.external, 0)
        self.mode = 'normal'
        await self.client.check()
        self.assertTrue(self.client.status()['available'])

    async def test_external_task_cancellation(self):
        self.mode = 'slow_check'
        task = asyncio.create_task(self.client.check())
        await asyncio.wait_for(self.started.wait(), 2)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.finish.set()
        self.assertFalse(self.client.status()['busy'])

    async def test_timeout(self):
        self.mode = 'slow_check'
        with mock.patch.object(u, 'CHECK_TIMEOUT', 0.05), self.assertRaises(TimeoutError):
            await self.client.check()
        self.finish.set()
        self.assertEqual(self.client.status()['state'], 'error')


class FakeChild:
    def __init__(self, stop_error=False):
        self.stopped = False
        self.released = False
        self.stop_error = stop_error

    def alive(self):
        return not self.stopped

    def stop(self):
        if self.stop_error:
            raise u.UpdateError('模拟进程树无法停止')
        self.stopped = True

    def release(self):
        self.released = True


class HandoffTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.work = self.root / 'updates' / ('handoff-' + 'a' * 32)
        self.work.mkdir(parents=True)
        self.target = self.root / 'NAS-SSH-Client-v2.09.exe'
        self.target.write_bytes(b'old executable')
        self.helper = self.work / 'NAS-SSH-Updater.exe'
        self.helper.write_bytes(DATA)
        self.job_path = self.work / 'job.json'
        self.job = dict(schema=1, product=u.PRODUCT, manifest=signed(), target=str(self.target),
                        helper=str(self.helper), old_hash=u._hash_file(self.target),
                        old_version='2.09.2026.106-1737', processes=[{'pid': 123456, 'created': 456}],
                        ready=str(self.work / 'ready.json'), commit=str(self.work / 'commit.json'),
                        health=str(self.work / 'health.json'), token='b' * 64, restart_args=[],
                        source=u.DEFAULT_SOURCE, created=time.time())
        self.real_verify = u.verify_manifest
        self.patches = [mock.patch.object(u, 'verify_manifest',
                                        side_effect=lambda value, public_key=u.PUBLIC_KEY:
                                        self.real_verify(value, PUBLIC)),
                        mock.patch.object(u, '_read_pe_info', side_effect=self.info)]
        for patch in self.patches:
            patch.start()
        u._write_json(self.job_path, self.job)

    def info(self, path):
        return pe_info('2.09.2026.106-1737' if Path(path).read_bytes() == b'old executable'
                       else '2.10.2026.106-1737')

    def tearDown(self):
        for patch in reversed(self.patches):
            patch.stop()
        self.temporary.cleanup()

    def test_validate_boundary_and_token(self):
        self.assertEqual(u._validate_job(self.job_path, runtime=False)['target'], str(self.target))
        for change in (dict(target=str(self.root / 'not-client.exe')),
                       dict(health=str(self.root / 'personal.json')),
                       dict(token='x'), dict(restart_args=['--evil']),
                       dict(created=time.time() - 601), dict(processes=[]),
                       dict(old_hash='x'), dict(old_version='2.11')):
            value = dict(self.job, **change)
            u._write_json(self.job_path, value)
            with self.subTest(change=change), self.assertRaises(u.UpdateError):
                u._validate_job(self.job_path, runtime=False)
        u._write_json(self.job_path, self.job)
        with self.assertRaises(u.UpdateError):
            u._validate_job(self.job_path)

    def test_ready_and_commit(self):
        self.assertFalse(u.wait_ready(self.job_path, timeout=0.01))
        with self.assertRaises(u.UpdateError):
            u.commit_handoff(self.job_path)
        u._write_json(self.job['ready'], {'token': self.job['token']})
        self.assertTrue(u.wait_ready(self.job_path, timeout=0.1))
        with mock.patch.object(sys, 'frozen', True, create=True), \
                mock.patch.object(sys, 'executable', str(self.target)), \
                mock.patch.object(u.os, 'getpid', return_value=123456):
            u.commit_handoff(self.job_path)
        self.assertTrue(u._marker(self.job['commit'], self.job['token']))
        u._write_json(self.job['ready'], {'token': 'c' * 64})
        with self.assertRaises(u.UpdateError):
            u.wait_ready(self.job_path, timeout=0.1)

    def test_success_backup_removed_after_health(self):
        child = FakeChild()
        windows = mock.Mock()
        windows.launch.return_value = child
        backup = self.target.with_name(self.target.name + '.' + 'c' * 32 + '.bak')
        retained = {
            self.target.with_name(self.target.name + '.' + 'd' * 32 + '.bak'): b'historical',
            self.root / 'historical.exe.bak': b'historical orphan',
            self.root / 'other.exe.bak': b'other orphan',
        }
        for path, data in retained.items():
            path.write_bytes(data)
        real_health = u._wait_health
        real_cleanup = u._cleanup_success_backup
        def health_check(actual_child, job):
            self.assertIs(actual_child, child)
            self.assertTrue(backup.exists())
            self.assertEqual(backup.read_bytes(), b'old executable')
            self.assertEqual(self.target.read_bytes(), DATA)
            self.assertFalse(child.released)
            cleanup.assert_not_called()
            u._write_json(job['health'], {'token': job['token'], 'version': '2.10'})
            real_health(actual_child, job)
            self.assertTrue(backup.exists())
        def cleanup_after_release(*args):
            self.assertTrue(child.released)
            return real_cleanup(*args)
        with mock.patch.object(u.secrets, 'token_hex', return_value='c' * 32), \
                mock.patch.object(u, 'HEALTH_STABLE_SECONDS', 0), \
                mock.patch.object(u, '_cleanup_success_backup', side_effect=cleanup_after_release) as cleanup, \
                mock.patch.object(u, '_wait_health', side_effect=health_check) as health:
            u._replace_and_restart(self.job, windows)
            health.assert_called_once_with(child, self.job)
            cleanup.assert_called_once_with(backup, self.target, self.job, child)
        self.assertEqual(self.target.read_bytes(), DATA)
        self.assertFalse(backup.exists())
        for path, data in retained.items():
            self.assertEqual(path.read_bytes(), data)
        self.assertEqual(set(self.root.glob('*.bak')), set(retained))
        self.assertIn('已清理本次更新旧版备份', (self.work / 'update.log').read_text(encoding='utf-8'))
        windows.launch.assert_called_once_with(self.target,
            ['--after-update', self.job['health'], self.job['token']])
        self.assertTrue(child.released)
        self.assertFalse(child.stopped)
        self.assertFalse(list(self.root.glob('*.new')))
        self.assertFalse(list(self.root.glob('*.lock')))

    def test_cleanup_permission_error_retains_backup_without_stop_or_rollback(self):
        child = FakeChild()
        windows = mock.Mock()
        windows.launch.return_value = child
        backup = self.target.with_name(self.target.name + '.' + 'c' * 32 + '.bak')
        real_unlink = Path.unlink
        def deny_backup_unlink(path, *args, **kwargs):
            if path == backup:
                self.assertTrue(child.released)
                raise PermissionError('模拟备份被占用')
            return real_unlink(path, *args, **kwargs)
        with mock.patch.object(u.secrets, 'token_hex', return_value='c' * 32), \
                mock.patch.object(u, '_wait_health'), \
                mock.patch.object(Path, 'unlink', autospec=True, side_effect=deny_backup_unlink) as unlink, \
                mock.patch.object(u, '_atomic_replace', wraps=u._atomic_replace) as replace, \
                mock.patch.object(child, 'stop', wraps=child.stop) as stop, \
                mock.patch.object(child, 'release', wraps=child.release) as release:
            u._replace_and_restart(self.job, windows)
            stop.assert_not_called()
            release.assert_called_once_with()
            self.assertEqual(replace.call_args_list, [
                mock.call(self.target, backup),
                mock.call(self.target.with_name(self.target.name + '.' + 'c' * 32 + '.new'), self.target),
            ])
            self.assertEqual(sum(call.args[0] == backup for call in unlink.call_args_list), 1)
        self.assertEqual(self.target.read_bytes(), DATA)
        self.assertEqual(backup.read_bytes(), b'old executable')
        self.assertTrue(child.alive())
        windows.launch.assert_called_once()
        log = (self.work / 'update.log').read_text(encoding='utf-8')
        self.assertIn('新客户端健康确认成功', log)
        self.assertIn('旧版备份暂未清理', log)
        self.assertIn('模拟备份被占用', log)
        self.assertNotIn('已恢复旧客户端', log)
        self.assertFalse(list(self.root.glob('*.new')))
        self.assertFalse(list(self.root.glob('*.lock')))

    def test_backup_tampered_during_health_is_retained_without_rollback(self):
        child = FakeChild()
        windows = mock.Mock()
        windows.launch.return_value = child
        backup = self.target.with_name(self.target.name + '.' + 'c' * 32 + '.bak')
        def tamper_backup(actual_child, job):
            self.assertIs(actual_child, child)
            self.assertEqual(backup.read_bytes(), b'old executable')
            backup.write_bytes(b'tampered backup')
        with mock.patch.object(u.secrets, 'token_hex', return_value='c' * 32), \
                mock.patch.object(u, '_wait_health', side_effect=tamper_backup), \
                mock.patch.object(child, 'stop', wraps=child.stop) as stop, \
                mock.patch.object(u, '_atomic_replace', wraps=u._atomic_replace) as replace:
            u._replace_and_restart(self.job, windows)
            stop.assert_not_called()
            self.assertEqual(replace.call_count, 2)
        self.assertEqual(self.target.read_bytes(), DATA)
        self.assertEqual(backup.read_bytes(), b'tampered backup')
        self.assertTrue(child.released)
        self.assertTrue(child.alive())
        log = (self.work / 'update.log').read_text(encoding='utf-8')
        self.assertIn('旧版备份暂未清理', log)
        self.assertIn('旧版备份身份已改变', log)
        self.assertNotIn('已恢复旧客户端', log)

    def test_child_exits_after_health_returns_rolls_back_before_cleanup(self):
        child = FakeChild()
        windows = mock.Mock()
        windows.launch.return_value = child
        def exit_after_health(actual_child, job):
            self.assertIs(actual_child, child)
            actual_child.stopped = True
        with mock.patch.object(u, '_wait_health', side_effect=exit_after_health), \
                mock.patch.object(u, '_cleanup_success_backup') as cleanup, \
                mock.patch.object(child, 'stop', wraps=child.stop) as stop, \
                mock.patch.object(child, 'release', wraps=child.release) as release:
            with self.assertRaisesRegex(u.UpdateError, '健康确认后已退出'):
                u._replace_and_restart(self.job, windows)
            cleanup.assert_not_called()
            stop.assert_called_once_with()
            release.assert_called_once_with()
        self.assertTrue(child.stopped)
        self.assertTrue(child.released)
        self.assertEqual(self.target.read_bytes(), b'old executable')
        backups = list(self.root.glob('*.bak'))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_bytes(), b'old executable')
        self.assertIn('已恢复旧客户端', (self.work / 'update.log').read_text(encoding='utf-8'))
        self.assertFalse(list(self.root.glob('*.new')))
        self.assertFalse(list(self.root.glob('*.lock')))

    def prepare_cleanup_backup(self):
        backup = self.target.with_name(self.target.name + '.' + 'c' * 32 + '.bak')
        backup.write_bytes(self.target.read_bytes())
        self.target.write_bytes(DATA)
        return backup

    def test_cleanup_rejects_backup_name_mismatch(self):
        self.target.write_bytes(DATA)
        for name in ('other.exe.' + 'c' * 32 + '.bak', self.target.name + '.bak',
                     self.target.name + '.' + 'c' * 31 + '.bak',
                     self.target.name + '.' + 'c' * 33 + '.bak',
                     self.target.name + '.' + 'g' * 32 + '.bak',
                     self.target.name + '.' + 'C' * 32 + '.bak',
                     self.target.name + '.' + 'c' * 32 + '.bak.extra'):
            backup = self.root / name
            backup.write_bytes(b'old executable')
            with self.subTest(name=name), mock.patch.object(Path, 'unlink') as unlink:
                with self.assertRaisesRegex(u.UpdateError, '路径不属于'):
                    u._cleanup_success_backup(backup, self.target, self.job, FakeChild())
                unlink.assert_not_called()
            self.assertEqual(backup.read_bytes(), b'old executable')

    def test_cleanup_rejects_backup_outside_target_parent(self):
        self.target.write_bytes(DATA)
        sibling = self.root / 'sibling'
        sibling.mkdir()
        for parent in (sibling, self.work):
            backup = parent / (self.target.name + '.' + 'c' * 32 + '.bak')
            backup.write_bytes(b'old executable')
            with self.subTest(parent=parent.name), mock.patch.object(Path, 'unlink') as unlink:
                with self.assertRaisesRegex(u.UpdateError, '路径不属于'):
                    u._cleanup_success_backup(backup, self.target, self.job, FakeChild())
                unlink.assert_not_called()
            self.assertEqual(backup.read_bytes(), b'old executable')

    def test_cleanup_rejects_reparse_backup_target_or_parent(self):
        backup = self.prepare_cleanup_backup()
        real_lstat = Path.lstat
        for reparse in (backup, self.target, self.root):
            def reparse_stat(path, *args, **kwargs):
                if path == reparse:
                    return SimpleNamespace(st_mode=0o100600, st_file_attributes=0x400)
                return real_lstat(path, *args, **kwargs)
            with self.subTest(path=reparse.name), \
                    mock.patch.object(Path, 'lstat', autospec=True, side_effect=reparse_stat), \
                    mock.patch.object(Path, 'unlink') as unlink:
                with self.assertRaisesRegex(u.UpdateError, 'reparse'):
                    u._cleanup_success_backup(backup, self.target, self.job, FakeChild())
                unlink.assert_not_called()
            self.assertEqual(backup.read_bytes(), b'old executable')

    def test_cleanup_rejects_backup_hardlink_without_creating_links(self):
        backup = self.prepare_cleanup_backup()
        real_stat = Path.stat
        def hardlink_stat(path, *args, **kwargs):
            info = real_stat(path, *args, **kwargs)
            if path == backup:
                fields = {name: getattr(info, name) for name in dir(info) if name.startswith('st_')}
                return SimpleNamespace(**dict(fields, st_nlink=2))
            return info
        with mock.patch.object(Path, 'stat', autospec=True, side_effect=hardlink_stat), \
                mock.patch.object(Path, 'unlink') as unlink:
            with self.assertRaisesRegex(u.UpdateError, '硬链接'):
                u._cleanup_success_backup(backup, self.target, self.job, FakeChild())
            unlink.assert_not_called()
        self.assertEqual(backup.read_bytes(), b'old executable')
        self.assertEqual(self.target.read_bytes(), DATA)

    def test_cleanup_rejects_invalid_target_package(self):
        backup = self.prepare_cleanup_backup()
        invalid_sig = dict(self.job['manifest'], notes='篡改签名内容')
        for case, data, manifest, info in (
                ('hash', b'MZ' + b'x' * (len(DATA) - 2), self.job['manifest'], pe_info()),
                ('signature', DATA, invalid_sig, pe_info()),
                ('version', DATA, self.job['manifest'], pe_info('2.09.2026.106-1737')),
                ('product', DATA, self.job['manifest'], dict(pe_info(), ProductName='Other'))):
            self.target.write_bytes(data)
            job = dict(self.job, manifest=manifest)
            with self.subTest(case=case), \
                    mock.patch.object(u, '_read_pe_info', return_value=info), \
                    mock.patch.object(Path, 'unlink') as unlink:
                with self.assertRaises(u.UpdateError):
                    u._cleanup_success_backup(backup, self.target, job, FakeChild())
                unlink.assert_not_called()
            self.assertEqual(backup.read_bytes(), b'old executable')
            self.assertEqual(self.target.read_bytes(), data)

    def test_cleanup_rejects_old_hash_or_pe_version_mismatch(self):
        backup = self.prepare_cleanup_backup()
        for change in (dict(old_hash='0' * 64), dict(old_version='2.08.2026.106-1737')):
            with self.subTest(change=change), mock.patch.object(Path, 'unlink') as unlink:
                with self.assertRaisesRegex(u.UpdateError, '旧版备份身份已改变'):
                    u._cleanup_success_backup(backup, self.target, dict(self.job, **change), FakeChild())
                unlink.assert_not_called()
            self.assertEqual(backup.read_bytes(), b'old executable')

    def test_cleanup_rejects_backup_identity_change_during_validation(self):
        backup = self.prepare_cleanup_backup()
        real_stat = Path.stat
        real_product_info = u._product_info
        for field in ('st_dev', 'st_ino', 'st_size', 'st_mtime_ns', 'st_nlink'):
            validated = False
            def changed_stat(path, *args, **kwargs):
                info = real_stat(path, *args, **kwargs)
                if path == backup and validated:
                    fields = {name: getattr(info, name) for name in dir(info) if name.startswith('st_')}
                    fields[field] += 1
                    return SimpleNamespace(**fields)
                return info
            def validate_then_change(path):
                nonlocal validated
                info = real_product_info(path)
                if Path(path) == backup:
                    validated = True
                return info
            with self.subTest(field=field), \
                    mock.patch.object(Path, 'stat', autospec=True, side_effect=changed_stat), \
                    mock.patch.object(u, '_product_info', side_effect=validate_then_change), \
                    mock.patch.object(Path, 'unlink') as unlink:
                with self.assertRaisesRegex(u.UpdateError, '检查期间发生变化'):
                    u._cleanup_success_backup(backup, self.target, self.job, FakeChild())
                unlink.assert_not_called()
            self.assertTrue(validated)
            self.assertEqual(backup.read_bytes(), b'old executable')

    def test_cleanup_already_dead_child_retains_backup(self):
        backup = self.prepare_cleanup_backup()
        child = FakeChild()
        child.stopped = True
        child.release()
        with mock.patch.object(Path, 'unlink') as unlink, \
                mock.patch.object(child, 'stop', wraps=child.stop) as stop:
            with self.assertRaisesRegex(u.UpdateError, '新客户端已退出'):
                u._cleanup_success_backup(backup, self.target, self.job, child)
            unlink.assert_not_called()
            stop.assert_not_called()
        self.assertEqual(backup.read_bytes(), b'old executable')
        self.assertEqual(self.target.read_bytes(), DATA)

    def test_failed_health_stops_only_owned_child_and_rolls_back(self):
        child = FakeChild()
        windows = mock.Mock()
        windows.launch.return_value = child
        with mock.patch.object(u, '_wait_health', side_effect=u.UpdateError('模拟健康失败')):
            with self.assertRaises(u.UpdateError):
                u._replace_and_restart(self.job, windows)
        self.assertTrue(child.stopped)
        self.assertTrue(child.released)
        self.assertEqual(self.target.read_bytes(), b'old executable')
        self.assertEqual(len(list(self.root.glob('*.bak'))), 1)
        self.assertFalse(list(self.root.glob('*.new')))

    def test_launch_failure_rolls_back(self):
        windows = mock.Mock()
        windows.launch.side_effect = u.UpdateError('模拟启动失败')
        with self.assertRaises(u.UpdateError):
            u._replace_and_restart(self.job, windows)
        self.assertEqual(self.target.read_bytes(), b'old executable')
        self.assertEqual(len(list(self.root.glob('*.bak'))), 1)

    def test_stop_failure_prevents_unsafe_rollback(self):
        child = FakeChild(stop_error=True)
        windows = mock.Mock()
        windows.launch.return_value = child
        with mock.patch.object(u, '_wait_health', side_effect=u.UpdateError('模拟健康失败')):
            with self.assertRaisesRegex(u.UpdateError, '无法停止'):
                u._replace_and_restart(self.job, windows)
        self.assertEqual(self.target.read_bytes(), DATA)
        self.assertEqual(list(self.root.glob('*.bak'))[0].read_bytes(), b'old executable')

    def test_unsafe_launch_never_overwrites_running_new_file(self):
        windows = mock.Mock()
        windows.launch.side_effect = u._UnsafeLaunch('模拟新进程无法确认退出')
        with self.assertRaises(u._UnsafeLaunch):
            u._replace_and_restart(self.job, windows)
        self.assertEqual(self.target.read_bytes(), DATA)
        self.assertEqual(list(self.root.glob('*.bak'))[0].read_bytes(), b'old executable')

    def test_write_health_requires_target_and_verified_version(self):
        self.target.write_bytes(DATA)
        with mock.patch.object(sys, 'frozen', True, create=True), \
                mock.patch.object(sys, 'executable', str(self.target)):
            u.write_health(self.job['health'], self.job['token'], '2.10.2026.106-1737')
            self.assertTrue(u._marker(self.job['health'], self.job['token'], '2.10'))
            with self.assertRaises(u.UpdateError):
                u.write_health(self.job['health'], self.job['token'], '2.09')
            with self.assertRaises(u.UpdateError):
                u.write_health(self.job['health'], 'c' * 64, '2.10')
        with self.assertRaises(u.UpdateError):
            u.write_health(self.job['health'], self.job['token'], '2.10')

    def test_capture_old_rejects_pid_reuse(self):
        windows = object.__new__(u._Windows)
        windows.parents = mock.Mock(return_value={os.getpid(): 123456, 123456: 0})
        windows.open = mock.Mock(return_value=11)
        windows.exited = mock.Mock(return_value=False)
        windows.identity = mock.Mock(return_value=999)
        windows.image = mock.Mock(return_value=self.target)
        windows.close = mock.Mock()
        with self.assertRaisesRegex(u.UpdateError, '身份已变化'):
            windows.capture_old(self.job['processes'], self.target)
        windows.close.assert_called_once_with(11)

    def test_capture_old_rejects_missing_same_image_parent(self):
        windows = object.__new__(u._Windows)
        windows.parents = mock.Mock(return_value={os.getpid(): 123456, 123456: 222})
        windows.open = mock.Mock(side_effect=lambda pid: pid)
        windows.exited = mock.Mock(return_value=False)
        windows.identity = mock.Mock(return_value=456)
        windows.image = mock.Mock(return_value=self.target)
        windows.close = mock.Mock()
        with self.assertRaisesRegex(u.UpdateError, '遗漏'):
            windows.capture_old(self.job['processes'], self.target)
        self.assertEqual(windows.close.call_args_list, [mock.call(222), mock.call(123456)])

    def test_atomic_replace_permission_retry_is_bounded(self):
        with mock.patch.object(u.os, 'replace', side_effect=PermissionError('被占用')) as replace, \
                mock.patch.object(u.time, 'monotonic', side_effect=[0, 1, 4]), \
                mock.patch.object(u.time, 'sleep'):
            with self.assertRaises(PermissionError):
                u._atomic_replace(self.helper, self.target)
        self.assertEqual(replace.call_count, 2)
        self.assertEqual(self.target.read_bytes(), b'old executable')

    def test_switch_failure_restores_old(self):
        original = u.os.replace
        def fail_new(source, target):
            if str(source).endswith('.new') and Path(source).read_bytes() == DATA:
                raise OSError('模拟原子就位失败')
            return original(source, target)
        with mock.patch.object(u.os, 'replace', side_effect=fail_new), self.assertRaises(OSError):
            u._replace_and_restart(self.job, mock.Mock())
        self.assertEqual(self.target.read_bytes(), b'old executable')
        self.assertEqual(len(list(self.root.glob('*.bak'))), 1)

    def test_old_hash_changed_no_replacement(self):
        self.target.write_bytes(b'user changed file')
        windows = mock.Mock()
        with self.assertRaises(u.UpdateError):
            u._replace_and_restart(self.job, windows)
        self.assertEqual(self.target.read_bytes(), b'user changed file')
        windows.launch.assert_not_called()
        self.assertFalse(list(self.root.glob('*.bak')))

    def test_helper_requires_commit_and_closes_handles(self):
        windows = mock.Mock()
        windows.capture_old.return_value = [11, 22]
        with mock.patch.object(u, '_validate_job', return_value=self.job), \
                mock.patch.object(u, '_Windows', return_value=windows), \
                mock.patch.object(u, 'COMMIT_TIMEOUT', 0.01), \
                mock.patch.object(u, '_replace_and_restart') as replace:
            self.assertEqual(u.run_helper(self.job_path), 1)
            replace.assert_not_called()
        self.assertTrue(u._marker(self.job['ready'], self.job['token']))
        self.assertEqual(self.target.read_bytes(), b'old executable')
        windows.wait_old.assert_not_called()
        self.assertEqual(windows.close.call_args_list, [mock.call(11), mock.call(22)])

    def test_capture_before_ready_and_wait_before_replace(self):
        events = []
        windows = mock.Mock()
        windows.capture_old.side_effect = lambda *args: events.append('capture') or [11]
        windows.wait_old.side_effect = lambda *args: events.append('wait')
        def commit(job):
            self.assertTrue(u._marker(job['ready'], job['token']))
            events.append('commit')
        with mock.patch.object(u, '_validate_job', return_value=self.job), \
                mock.patch.object(u, '_Windows', return_value=windows), \
                mock.patch.object(u, '_wait_commit', side_effect=commit), \
                mock.patch.object(u, '_replace_and_restart', side_effect=lambda *args: events.append('replace')):
            self.assertEqual(u.run_helper(self.job_path), 0)
        self.assertEqual(events, ['capture', 'commit', 'wait', 'replace'])

    def test_probe_checks_real_identity_without_waiting_for_commit_or_replacing(self):
        u._write_json(self.work / 'probe.json', {'token': self.job['token']})
        windows = mock.Mock()
        windows.capture_old.return_value = [11, 22]
        with mock.patch.object(sys, 'frozen', True, create=True), \
                mock.patch.object(sys, 'executable', str(self.helper)), \
                mock.patch.object(u, '_Windows', return_value=windows), \
                mock.patch.object(u, '_wait_commit') as wait, \
                mock.patch.object(u, '_replace_and_restart') as replace:
            self.assertEqual(u.run_helper(self.job_path), 0)
        self.assertTrue(u._marker(self.job['ready'], self.job['token']))
        windows.capture_old.assert_called_once()
        wait.assert_not_called()
        replace.assert_not_called()
        self.assertEqual(windows.close.call_args_list, [mock.call(11), mock.call(22)])
        with mock.patch.object(sys, 'frozen', True, create=True), \
                mock.patch.object(sys, 'executable', str(self.target)), \
                mock.patch.object(u.os, 'getpid', return_value=123456):
            with self.assertRaisesRegex(u.UpdateError, '预检任务不能提交'):
                u.commit_handoff(self.job_path)

    def test_pre_ready_exit_fails_immediately_and_logs_exit_code(self):
        process = mock.Mock(poll=lambda: 42)
        handoff = u.Handoff(str(self.job_path), self.job['ready'], process)
        with mock.patch.object(u.time, 'sleep') as sleep:
            with self.assertRaisesRegex(u.UpdateError, '退出码 42'):
                u.wait_ready(self.job_path, handoff=handoff)
            sleep.assert_not_called()
        self.assertIn('退出码 42', (self.work / 'update.log').read_text(encoding='utf-8'))

    def test_early_validation_error_logs_only_in_own_handoff_directory(self):
        self.job_path.write_text('{}', encoding='utf-8')
        with mock.patch.object(sys, 'frozen', True, create=True), \
                mock.patch.object(sys, 'executable', str(self.target)):
            self.assertEqual(u.run_helper(self.job_path), 1)
        self.assertFalse((self.work / 'update.log').exists())
        with mock.patch.object(sys, 'frozen', True, create=True), \
                mock.patch.object(sys, 'executable', str(self.helper)):
            self.assertEqual(u.run_helper(self.job_path), 1)
        self.assertIn('任务校验：交接任务格式无效', (self.work / 'update.log').read_text(encoding='utf-8'))
        self.assertFalse((self.work / 'ready.json').exists())

    def test_helper_rejects_preexisting_commit(self):
        u._write_json(self.job['commit'], {'token': self.job['token']})
        windows = mock.Mock()
        windows.capture_old.return_value = [11]
        with mock.patch.object(u, '_validate_job', return_value=self.job), \
                mock.patch.object(u, '_Windows', return_value=windows), \
                mock.patch.object(u, '_replace_and_restart') as replace:
            self.assertEqual(u.run_helper(self.job_path), 1)
            replace.assert_not_called()
        self.assertFalse(Path(self.job['ready']).exists())
        windows.close.assert_called_once_with(11)

    def test_old_exit_timeout_never_replaces_or_kills(self):
        windows = mock.Mock()
        windows.capture_old.return_value = [11]
        windows.wait_old.side_effect = u.UpdateError('旧程序仍在运行')
        with mock.patch.object(u, '_validate_job', return_value=self.job), \
                mock.patch.object(u, '_Windows', return_value=windows), \
                mock.patch.object(u, '_wait_commit'), \
                mock.patch.object(u, '_replace_and_restart') as replace:
            self.assertEqual(u.run_helper(self.job_path), 1)
            replace.assert_not_called()
        windows.launch.assert_not_called()
        windows.close.assert_called_once_with(11)

    def test_progress_only_after_commit_and_never_during_probe(self):
        win = mock.Mock()
        win.capture_old.return_value = [11]
        with mock.patch.object(u, '_validate_job', return_value=self.job), \
                mock.patch.object(u, '_Windows', return_value=win), \
                mock.patch.object(u, '_wait_commit', side_effect=u.UpdateError('cancelled')), \
                mock.patch.object(u, '_start_progress') as start:
            self.assertEqual(u.run_helper(self.job_path, show_progress=True), 1)
            Path(self.job['ready']).unlink()
            u._write_json(self.work / 'probe.json', {'token': self.job['token']})
            self.assertEqual(u.run_helper(self.job_path, show_progress=True), 0)
            start.assert_not_called()
        win.wait_old.assert_not_called()

    def test_progress_tracks_health_and_verified_restore(self):
        class Recorder:
            def __init__(self):
                self.events = ['prepare']

            @property
            def phase(self):
                return self.events[-1]

            @phase.setter
            def phase(self, phase):
                self.events.append(phase)

            def finish(self):
                self.events.append('closed')

        for fault in ['old_busy', 'child_dead', 'cannot_stop', 'healthy']:
            with self.subTest(fault=fault):
                progress = Recorder()
                win = mock.Mock()
                win.capture_old.return_value = [11]
                child = FakeChild(stop_error=fault=='cannot_stop')
                win.launch.return_value = child
                if fault == 'old_busy':
                    win.wait_old.side_effect = u.UpdateError('still running')
                elif fault == 'healthy':
                    win.launch.side_effect = lambda *a: (u._write_json(self.job['health'],
                        {'token':self.job['token'], 'version':'2.10'}), child)[1]
                else:
                    child.stopped = True
                with mock.patch.object(u, '_validate_job', return_value=self.job), \
                        mock.patch.object(u, '_Windows', return_value=win), \
                        mock.patch.object(u, '_wait_commit'), \
                        mock.patch.object(u, 'HEALTH_STABLE_SECONDS', 0), \
                        mock.patch.object(u, '_start_progress', return_value=progress):
                    self.assertEqual(u.run_helper(self.job_path, show_progress=True), int(fault!='healthy'))
                expected = {'old_busy':['error'], 'child_dead':['install','launch','restoring','restored'],
                            'cannot_stop':['install','launch','error'], 'healthy':['install','launch','check','success']}
                self.assertEqual(progress.events, ['prepare', *expected[fault], 'closed'])
                win.close.assert_called_once_with(11)
                Path(self.job['ready']).unlink()
                self.target.write_bytes(b'old executable')

    def test_progress_failure_does_not_affect_install(self):
        import update_progress
        with mock.patch.object(update_progress, 'Progress', side_effect=OSError('desktop unavailable')):
            self.assertIsNone(u._start_progress(self.work))
        with mock.patch.object(update_progress, 'Progress') as window:
            (self.root / 'theme.json').write_text('{"name":"sage"}', encoding='utf-8')
            u._start_progress(self.work)
            self.assertTrue(window.call_args.args[0])
            (self.root / 'theme.json').write_text('malformed', encoding='utf-8')
            u._start_progress(self.work)
            self.assertFalse(window.call_args.args[0])


    def test_health_marker_and_liveness(self):
        child = FakeChild()
        u._write_json(self.job['health'], {'token': self.job['token'], 'version': '2.10'})
        with mock.patch.object(u, 'HEALTH_STABLE_SECONDS', 0):
            u._wait_health(child, self.job)
        child.stopped = True
        with self.assertRaises(u.UpdateError):
            u._wait_health(child, self.job)
        child.stopped = False
        u._write_json(self.job['health'], {'token': self.job['token'], 'version': '2.09'})
        with self.assertRaises(u.UpdateError):
            u._wait_health(child, self.job)

    def test_marker_created_between_missing_check_and_exception_handling_is_retried(self):
        path = Path(self.job['health'])
        read_json = u._read_json

        def appearing_marker(value, limit):
            try:
                return read_json(value, limit)
            except u.UpdateError:
                u._write_json(path, {'token': self.job['token'], 'version': '2.10'})
                raise

        with mock.patch.object(u, '_read_json', side_effect=appearing_marker):
            self.assertFalse(u._marker(path, self.job['token'], '2.10'))
        self.assertTrue(u._marker(path, self.job['token'], '2.10'))

    def test_marker_still_rejects_directory_and_invalid_token(self):
        path = Path(self.job['health'])
        path.mkdir()
        with self.assertRaises(u.UpdateError):
            u._marker(path, self.job['token'], '2.10')
        path.rmdir()
        u._write_json(path, {'token': 'wrong', 'version': '2.10'})
        with self.assertRaises(u.UpdateError):
            u._marker(path, self.job['token'], '2.10')

    def test_cross_helper_mutex_does_not_delete_existing_lock(self):
        lock = self.target.with_name(self.target.name + '.update.lock')
        lock.write_bytes(b'another operation')
        with self.assertRaises(FileExistsError):
            u._replace_and_restart(self.job, mock.Mock())
        self.assertEqual(lock.read_bytes(), b'another operation')
        self.assertEqual(self.target.read_bytes(), b'old executable')

    def test_prepare_handoff_only_current_frozen_exe(self):
        windows = mock.Mock()
        windows.capture_current.return_value = self.job['processes']
        with mock.patch.object(sys, 'frozen', True, create=True), \
                mock.patch.object(sys, 'executable', str(self.target)), \
                mock.patch.object(u, '_Windows', return_value=windows), \
                mock.patch.object(u.subprocess, 'Popen') as launch:
            handoff = u.prepare_handoff(self.target, self.helper, self.job['manifest'], self.root / 'data')
        job_path, ready = handoff.job_path, handoff.ready_path
        self.assertIs(handoff.process, launch.return_value)
        self.assertEqual(launch.call_args.kwargs['env']['PYINSTALLER_RESET_ENVIRONMENT'], '1')
        job = u._read_json(job_path)
        self.assertEqual(job['target'], str(self.target))
        self.assertEqual(job['ready'], ready)
        self.assertEqual(Path(job['helper']).read_bytes(), DATA)
        self.assertEqual(launch.call_args.args[0],
                         [job['helper'], '--update-helper', job_path])
        self.assertEqual(self.target.read_bytes(), b'old executable')
        with self.assertRaises(u.UpdateError):
            u.prepare_handoff(self.target, self.helper, self.job['manifest'], self.root / 'data')

    def test_locally_prefixed_target_keeps_helper_prefix_and_neutral_protocol(self):
        self.target = self.target.rename(self.root / ('ugreen-' + self.target.name))
        windows = mock.Mock()
        windows.capture_current.return_value = self.job['processes']
        with mock.patch.object(sys, 'frozen', True, create=True), \
                mock.patch.object(sys, 'executable', str(self.target)), \
                mock.patch.object(u, '_Windows', return_value=windows), \
                mock.patch.object(u.subprocess, 'Popen') as launch:
            handoff = u.prepare_handoff(self.target, self.helper, self.job['manifest'], self.root / 'data')
        job = u._validate_job(handoff.job_path, runtime=False)
        self.assertEqual(Path(job['helper']).name, 'ugreen-NAS-SSH-Updater.exe')
        self.assertEqual(job['product'], u.PRODUCT)
        self.assertEqual(job['manifest'], self.job['manifest'])
        self.assertEqual(Path(job['helper']).read_bytes(), DATA)
        self.assertEqual(launch.call_args.args[0][0], job['helper'])
        # Arbitrary helper names and unrelated target/helper pairs remain forbidden.
        job['helper'] = str(Path(job['helper']).with_name('arbitrary.exe'))
        u._write_json(handoff.job_path, job)
        with self.assertRaises(u.UpdateError):
            u._validate_job(handoff.job_path, runtime=False)

    def test_windows_prototypes_and_current_process_identity_read_only(self):
        if os.name != 'nt':
            self.skipTest('Windows 句柄测试')
        windows = u._Windows()
        self.assertIs(windows.k.OpenProcess.restype, u.wintypes.HANDLE)
        handle = windows.open(os.getpid())
        try:
            self.assertGreater(windows.identity(handle), 0)
            # 指定 python.exe 是环境启动器，内核映像可能解析到 vendor/python。
            image = windows.image(handle)
            self.assertEqual(image.suffix.lower(), '.exe')
            self.assertTrue(image.is_file())
            self.assertFalse(windows.exited(handle))
            self.assertIn(os.getpid(), windows.parents())
        finally:
            windows.close(handle)


if __name__ == '__main__':
    unittest.main()

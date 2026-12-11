"""patch 版本离线回归：临时测试密钥、mock 传输和进程，不访问网络、不运行 EXE。"""
import ast
import json
from pathlib import Path
import socket
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'source'))
sys.path.insert(0, str(ROOT / 'tests'))
import updater as u
import update_runtime as runtime
import test_updater as legacy


class VersionTests(unittest.TestCase):
    def test_parse_compatibility_and_order(self):
        for text, expected in (('2.09', (2, 9)), ('2.15', (2, 15)),
                               ('2.15.0', (2, 15)), ('2.15.1', (2, 15, 1)),
                               ('65535.65535.65535', (65535, 65535, 65535))):
            with self.subTest(text=text):
                self.assertEqual(u.parse_version(text), expected)
        versions = ['2.09', '2.10', '2.15', '2.15.1', '2.15.2', '2.15.10', '2.16', '2.17', '3.0']
        for old, new in zip(versions, versions[1:]):
            self.assertLess(u.parse_version(old), u.parse_version(new))
        self.assertEqual(u.parse_version('2.09.0'), u.parse_version('2.9'))

    def test_invalid_versions(self):
        for text in (None, 2.15, '', '2', 'v2.15.1', '02.15.1', '2.15.01',
                     '2.15.-1', '2.15.+1', '2.15.1.0', '2.15.65536', '65536.15.1',
                     '2.65536.1', '2.15.100000', '2.15.1\n', ' 2.15.1',
                     '2.15.1-beta', '2.15.1/../x', '2.１５.1', '2.15.1\x00'):
            with self.subTest(text=text), self.assertRaises(u.UpdateError):
                u.parse_version(text)

    def test_pe_legacy_and_patch(self):
        for full, expected, display in (
                ('2.09.2026.106-1737', (2, 9), '2.09'),
                ('1.34.2026.827-1949', (1, 34), '1.34'),
                ('2.15.2026.1023-1242', (2, 15), '2.15'),
                ('2.16.2027.1013', (2, 16), '2.16'),
                ('2.12.20261015-1014', (2, 12), '2.12'),
                ('2.13.20261015-1729', (2, 13), '2.13'),
                ('2.14.20261017-2245', (2, 14), '2.14'),
                ('2.15.20261023-1242', (2, 15), '2.15'),
                ('2.15.1.20261023-1242', (2, 15, 1), '2.15.1'),
                ('2.15.2026.20261023-1242', (2, 15, 2026), '2.15.2026'),
                ('2.15.0.20261023-0000', (2, 15), '2.15'),
                ('2.15.1.20240229-2359', (2, 15, 1), '2.15.1'),
                ('2.15', (2, 15), '2.15'), ('2.15.1', (2, 15, 1), '2.15.1')):
            with self.subTest(full=full):
                self.assertEqual(u._pe_short(full), expected)
                self.assertEqual(u.pe_version(full), display)
        self.assertGreater(u._pe_short('2.16.2026.1023-1242'),
                           u._pe_short('2.15.1.20261023-1242'))

    def test_pe_rejects_invalid_or_mixed_dates(self):
        for full in (None, '', '2.15.1.2026.1023-1242',
                     '2.15.1.1023-1242', '2.15.1.20261023', '2.15.1.2026',
                     '2.15.1.1023', '2.15.1.65536',
                     '2.15.1.20261023-124200', '2.15.1.20261023-2400',
                     '2.15.1.20261023-1260', '2.15.1.20260229-1242',
                     '2.15.1.20261301-1242', '2.15.1.20261000-1242',
                     '2.15.1.00001023-1242', '2.15.2026.229-1242',
                     '2.15.2026.1331-1242', '2.15.2026.1023-2400',
                     '2.15.65536.20261023-1242', '2.65536.2026.1023-1242',
                     '2.12.20260229-1242', '2.12.20261301-1242', '2.12.20261015-2400',
                     '2.12.00001015-1242', '2.12.20261015-1260', '2.12.20261015-124200',
                     '2.12.20261015-1242\n', '2.12.20261015-1242/../x',
                     '2.15.1.20261023-1242\n', '2.15.1.20261023-1242/../x'):
            with self.subTest(full=full), self.assertRaises(u.UpdateError):
                u._pe_short(full)

    def test_target_only_one_optional_patch(self):
        for name in ('NAS-SSH-Client.exe', 'NAS-SSH-Client-v2.15.exe',
                     'NAS-SSH-Client-v2.15.1.exe', 'UGREEN-nas-ssh-client-v2.15.1.EXE'):
            self.assertIsNotNone(u._TARGET.fullmatch(name))
        for name in ('../NAS-SSH-Client-v2.15.1.exe', 'x/NAS-SSH-Client-v2.15.1.exe',
                     'NAS-SSH-Client-v2.15.1.0.exe', 'NAS-SSH-Client-v2.15.1.exe.bak',
                     'NAS-SSH-Client-v2.15.-1.exe', 'NAS-SSH-Client-v2.15.1-beta.exe',
                     'NAS-SSH-Client-v2.15.1.exe\n', 'NAS-SSH-Client-v2.15.1.exe:stream',
                     'NAS-SSH-Client-v2.15.1\\evil.exe', 'client.exe'):
            with self.subTest(name=name):
                self.assertIsNone(u._TARGET.fullmatch(name))


class PackageTests(unittest.TestCase):
    def test_manifest_canonical_and_exact_binding(self):
        value = legacy.signed(version='2.15.1')
        self.assertEqual(u.verify_manifest(value, legacy.PUBLIC), value)
        self.assertEqual(u._json_bytes([value[k] for k in u._FIELDS]),
                         json.dumps([value[k] for k in u._FIELDS], ensure_ascii=False,
                                    separators=(',', ':'), allow_nan=False).encode('utf-8'))
        for package in ('2.15/NAS-SSH-Client-v2.15.1.exe',
                        '2.15.1/NAS-SSH-Client-v2.15.exe',
                        '2.15.1/NAS-SSH-Client-v2.15.01.exe',
                        '../2.15.1/NAS-SSH-Client-v2.15.1.exe',
                        value['package'] + '?x=1', value['package'] + '#x',
                        value['package'].replace('/', '\\'),
                        value['package'].replace('/', '/%2e%2e/'),
                        'https://127.0.0.1/' + value['package']):
            with self.subTest(package=package), self.assertRaises(u.UpdateError):
                u.verify_manifest(legacy.signed(version='2.15.1', package=package), legacy.PUBLIC)
        # 即使 version 和 package 同时改成合法对应值，也必须重新签名。
        for change in (dict(version='2.16', package='2.16/NAS-SSH-Client-v2.16.exe'),
                       dict(notes='篡改'), dict(sha256='0' * 64), dict(product='other')):
            with self.subTest(change=change), self.assertRaises(u.UpdateError):
                u.verify_manifest(dict(value, **change), legacy.PUBLIC)
        zero = legacy.signed(version='2.15.0')
        self.assertEqual(u.verify_manifest(zero, legacy.PUBLIC), zero)
        with self.assertRaises(u.UpdateError):
            u.verify_manifest(dict(zero, version='2.15', package='2.15/NAS-SSH-Client-v2.15.exe'), legacy.PUBLIC)

    def test_verified_pe_must_match_patch_and_product(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'renamed.exe'
            path.write_bytes(legacy.DATA)
            for version, full in (('2.15.1', '2.15.1.20261023-1242'),
                                  ('2.15.0', '2.15.2026.1023-1242'),
                                  ('2.15', '2.15.0.20261023-1242'),
                                  ('2.16', '2.16.2026.1023-1242')):
                with mock.patch.object(u, '_read_pe_info', return_value=legacy.pe_info(full)):
                    u.verify_package(path, legacy.signed(version=version), legacy.PUBLIC)
            for info in (legacy.pe_info('2.15.2026.1023-1242'),
                         legacy.pe_info('2.15.2.20261023-1242'),
                         legacy.pe_info('2.16.2026.1023-1242'),
                         legacy.pe_info('2.15.1.2026.1023-1242'),
                         dict(legacy.pe_info('2.15.1.20261023-1242'), ProductName='Other'),
                         dict(legacy.pe_info('2.15.1.20261023-1242'), FileDescription='Other')):
                with self.subTest(info=info), mock.patch.object(u, '_read_pe_info', return_value=info):
                    with self.assertRaises(u.UpdateError):
                        u.verify_package(path, legacy.signed(version='2.15.1'), legacy.PUBLIC)


class ClientAndDisplayTests(unittest.IsolatedAsyncioTestCase):
    async def test_offline_check_download_and_downgrade(self):
        with tempfile.TemporaryDirectory() as directory, \
                mock.patch.object(socket.socket, 'connect', side_effect=AssertionError('禁止网络')):
            for old, new, available in (('2.15', '2.15.1', True),
                                        ('2.15.1', '2.16', True), ('2.15.1', '2.17', True),
                                        ('2.15.1', '2.15', False), ('2.15.1', '2.15.0', False),
                                        ('2.15', '2.15.0', False), ('2.15.0', '2.15', False),
                                        ('2.15.1', '2.15.1', False)):
                with self.subTest(old=old, new=new):
                    manifest = legacy.signed(version=new)
                    client = u.UpdateClient(current=old, directory=Path(directory) / new,
                                            public_key=legacy.PUBLIC)
                    async def stream(url, limit, timeout, consumer):
                        data = u._json_bytes(manifest) if url.endswith('latest.json') else legacy.DATA
                        consumer(data, len(data))
                        return len(data)
                    with mock.patch.object(client, '_stream', side_effect=stream) as transport:
                        await client.check()
                        self.assertEqual(client.status()['available'], available)
                        if available:
                            full = new + ('.20261023-1242' if len(new.split('.')) == 3 else '.2026.1023-1242')
                            with mock.patch.object(u, '_read_pe_info', return_value=legacy.pe_info(full)):
                                path = Path(await client.download())
                                self.assertIn('-v' + new + '-', path.name)
                                self.assertEqual(path.read_bytes(), legacy.DATA)
                        else:
                            with self.assertRaisesRegex(u.UpdateError, '禁止同版更新或降级'):
                                await client.download()
                            self.assertEqual(transport.call_count, 1)

    async def test_runtime_current_uses_formal_helper(self):
        with tempfile.TemporaryDirectory() as directory:
            for full, expected in (('2.15.2026.1023-1242', '2.15'),
                                    ('2.15.1.20261023-1242', '2.15.1'),
                                    ('2.16.2026.1023-1242', '2.16')):
                with mock.patch.object(u, 'pe_version', wraps=u.pe_version) as helper:
                    rt = runtime.UpdateRuntime(SimpleNamespace(_sessions={}), directory,
                                               {'auto_update_check': False}, lambda: full,
                                               lambda: None, lambda: None)
                    self.assertEqual(rt.current, expected)
                    self.assertEqual(rt.status()['current'], expected)
                    self.assertEqual(rt.client.current, u.parse_version(expected))
                    helper.assert_called_once_with(full)
                    await rt.close()
            with mock.patch.object(sys, 'frozen', True, create=True):
                for full in ('', '2.15.1.2026.1023-1242'):
                    with self.assertRaises(u.UpdateError):
                        runtime.UpdateRuntime(None, directory, {}, lambda: full, None, None)

    async def test_api_version_uses_formal_helper_without_importing_gui(self):
        tree = ast.parse((ROOT / 'source/main.py').read_text(encoding='utf-8'))
        nodes = [n for n in tree.body if isinstance(n, ast.ImportFrom) and n.module == 'updater']
        nodes += [n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == 'api_version']
        module = ast.parse('from __future__ import annotations')
        module.body.extend(nodes)
        for full, expected in (('2.09.2026.106-1737', 'v2.09'),
                                ('2.15.1.20261023-1242', 'v2.15.1'),
                                ('2.16.2026.1023-1242', 'v2.16'), ('', ''),
                                ('2.15.1.2026.1023-1242', '')):
            with mock.patch.object(u, 'pe_version', wraps=u.pe_version) as helper:
                namespace = {'_pe_file_version': lambda: full, 'json_ok': lambda data: data}
                exec(compile(module, str(ROOT / 'source/main.py'), 'exec'), namespace)
                self.assertEqual(await namespace['api_version'](None), {'full': full, 'short': expected})
                if full:
                    helper.assert_called_once_with(full)


class PatchHandoffTests(unittest.TestCase):
    def setUp(self):
        self.fixture = legacy.HandoffTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.tearDown)
        f = self.fixture
        target = f.root / 'NAS-SSH-Client-v2.15.1.exe'
        f.target.rename(target)
        f.target = target
        f.job.update(target=str(target), old_version='2.15.2026.1023-1242',
                     manifest=legacy.signed(version='2.15.1'))
        u._write_json(f.job_path, f.job)
        patch = mock.patch.object(u, '_read_pe_info', side_effect=lambda path: legacy.pe_info(
            f.job['old_version'] if Path(path).read_bytes() == b'old executable'
            else f.job['manifest']['version'] + ('.20261023-1242'
                 if len(f.job['manifest']['version'].split('.')) == 3 else '.2026.1023-1242')))
        patch.start()
        self.addCleanup(patch.stop)

    def test_patch_target_prepare_and_job(self):
        f = self.fixture
        f.test_prepare_handoff_only_current_frozen_exe()
        self.assertEqual(u._validate_job(f.job_path, runtime=False)['manifest']['version'], '2.15.1')
        for old, new in (('2.15.1.20261023-1242', '2.15'),
                         ('2.15.1.20261023-1242', '2.15.0'),
                         ('2.15.0.20261023-1242', '2.15'),
                         ('2.15.2026.1023-1242', '2.15.0'),
                         ('2.15.1.20261023-1242', '2.15.1')):
            job = dict(f.job, old_version=old, manifest=legacy.signed(version=new))
            u._write_json(f.job_path, job)
            with self.subTest(old=old, new=new), self.assertRaises(u.UpdateError):
                u._validate_job(f.job_path, runtime=False)
        job = dict(f.job, old_version='2.15.1.20261023-1242', manifest=legacy.signed(version='2.16'))
        u._write_json(f.job_path, job)
        self.assertEqual(u._validate_job(f.job_path, runtime=False)['manifest']['version'], '2.16')
        with mock.patch.object(sys, 'frozen', True, create=True), \
                mock.patch.object(sys, 'executable', str(f.target)):
            f.job['old_version'] = '2.15.1.20261023-1242'
            for new in ('2.15', '2.15.0', '2.15.1'):
                with self.subTest(new=new), self.assertRaises(u.UpdateError):
                    u.prepare_handoff(f.target, f.helper, legacy.signed(version=new), f.root / 'data')

    def test_patch_health_success_and_wrong_identity_rejected(self):
        f = self.fixture
        f.target.write_bytes(legacy.DATA)
        full = '2.15.1.20261023-1242'
        with mock.patch.object(sys, 'frozen', True, create=True), \
                mock.patch.object(sys, 'executable', str(f.target)):
            u.write_health(f.job['health'], f.job['token'], full)
            self.assertTrue(u._marker(f.job['health'], f.job['token'], '2.15.1'))
            for version in ('2.15.2026.1023-1242', '2.15.2.20261023-1242'):
                with self.assertRaises(u.UpdateError):
                    u.write_health(f.job['health'], f.job['token'], version)
            with self.assertRaises(u.UpdateError):
                u.write_health(f.job['health'], 'c' * 64, full)
            with mock.patch.object(u, '_read_pe_info', return_value=legacy.pe_info('2.15.2026.1023-1242')):
                with self.assertRaises(u.UpdateError):
                    u.write_health(f.job['health'], f.job['token'], full)
        with mock.patch.object(u, 'HEALTH_STABLE_SECONDS', 0):
            u._wait_health(legacy.FakeChild(), f.job)
        with self.assertRaises(u.UpdateError):
            u.write_health(f.job['health'], f.job['token'], full)

    def test_patch_replace_success_real_health(self):
        f = self.fixture
        child = legacy.FakeChild()
        windows = mock.Mock()
        windows.launch.return_value = child
        real_wait = u._wait_health
        def health(actual_child, job):
            with mock.patch.object(sys, 'frozen', True, create=True), \
                    mock.patch.object(sys, 'executable', str(f.target)):
                u.write_health(job['health'], job['token'], u.read_pe_version(f.target))
            real_wait(actual_child, job)
        with mock.patch.object(u, 'HEALTH_STABLE_SECONDS', 0), \
                mock.patch.object(u, '_wait_health', side_effect=health):
            u._replace_and_restart(f.job, windows)
        self.assertEqual(f.target.read_bytes(), legacy.DATA)
        self.assertTrue(child.released)
        self.assertFalse(child.stopped)
        self.assertFalse(list(f.root.glob('*.bak')))

    def test_next_two_part_minor_prepare_replace_and_health(self):
        f = self.fixture
        f.job.update(old_version='2.15.1.20261023-1242', manifest=legacy.signed(version='2.16'))
        u._write_json(f.job_path, f.job)
        f.test_prepare_handoff_only_current_frozen_exe()
        self.assertEqual(u._validate_job(f.job_path, runtime=False)['manifest']['version'], '2.16')
        self.test_patch_replace_success_real_health()
        self.assertTrue(u._marker(f.job['health'], f.job['token'], '2.16'))

    def test_patch_health_failure_rolls_back(self):
        self.fixture.test_failed_health_stops_only_owned_child_and_rolls_back()

    def test_patch_stop_failure_prevents_unsafe_rollback(self):
        self.fixture.test_stop_failure_prevents_unsafe_rollback()

    def test_patch_unsafe_launch_keeps_backup(self):
        self.fixture.test_unsafe_launch_never_overwrites_running_new_file()

    def test_patch_helper_waits_for_old_exit(self):
        self.fixture.test_old_exit_timeout_never_replaces_or_kills()

    def test_patch_helper_requires_commit(self):
        self.fixture.test_helper_requires_commit_and_closes_handles()


if __name__ == '__main__':
    unittest.main()

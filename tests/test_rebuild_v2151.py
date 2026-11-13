"""隔离静态回归；仅临时 P-256 密钥，不读生产私钥、不启动 EXE 或网络。"""
import ast
import base64
import datetime
import hashlib
import importlib.util
import json
import marshal
import os
from pathlib import Path
import socket
import sys
import tempfile
import types
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('rebuild_v2151', ROOT / 'extracted/rebuild_v2151.py')
r = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(r)
NOW = datetime.datetime(2026, 10, 23, 16, 45)


def read_base_fixture():
    path = Path(os.environ.get('V215_TEST_BASE', str(
        ROOT.parent / 'outputs/v215-final/ugreen-NAS-SSH-Client-v2.15.exe'))).resolve()
    required = os.environ.get('SSH_CLIENT_REQUIRE_BASE') == '1'
    if not path.is_file():
        reason = f'缺正式 2.15 只读 EXE 素材：{path}'
        if required:
            raise AssertionError('CI 必须运行真实基底测试，不能 skip：' + reason)
        raise unittest.SkipTest(reason)
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != r.BASE_SHA256:
        raise AssertionError(f'正式 2.15 基底 SHA256 不匹配：{path}')
    return path, raw


class GuardTests(unittest.TestCase):
    def test_constants_match_authorized_report(self):
        self.assertEqual(r.BASE_SHA256, '558ef0495f052aeb79013691d429d7085027c51915ea63a00be74aeb7b5fae74')
        self.assertEqual(r.BASE_ENTRIES, 326)
        self.assertEqual(r.PYZ_MODULES, ('updater', 'update_runtime'))
        self.assertEqual(r.PACKAGE_NAME, 'ugreen-NAS-SSH-Client-v2.15.1.exe')

    def test_fixture_missing_is_optional_only_outside_required_ci(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory) / 'missing.exe'
            for required, error in (('0', unittest.SkipTest), ('1', AssertionError)):
                with self.subTest(required=required), mock.patch.dict(os.environ, {
                    'V215_TEST_BASE': str(base), 'SSH_CLIENT_REQUIRE_BASE': required,
                }), self.assertRaises(error):
                    read_base_fixture()

    def test_fixture_wrong_hash_never_skips(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory) / 'wrong.exe'
            base.write_bytes(b'not-the-authorized-v215')
            for required in ('0', '1'):
                with self.subTest(required=required), mock.patch.dict(os.environ, {
                    'V215_TEST_BASE': str(base), 'SSH_CLIENT_REQUIRE_BASE': required,
                }), self.assertRaisesRegex(AssertionError, 'SHA256'):
                    read_base_fixture()

    def test_fixture_needs_only_exe_not_original_manifest(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory) / 'fixture.exe'
            raw = b'fixture-exe-only'
            base.write_bytes(raw)
            with mock.patch.dict(os.environ, {
                'V215_TEST_BASE': str(base), 'SSH_CLIENT_REQUIRE_BASE': '1',
            }), mock.patch.object(r, 'BASE_SHA256', hashlib.sha256(raw).hexdigest()):
                self.assertEqual(read_base_fixture(), (base.resolve(), raw))
            self.assertEqual(list(Path(directory).iterdir()), [base])

    def test_output_must_not_exist(self):
        with tempfile.TemporaryDirectory() as directory:
            work = Path(directory).resolve()
            base = work / 'base.exe'
            base.write_bytes('只读基底'.encode('utf-8'))
            for path in (work, base, work / 'missing' / 'output'):
                with self.subTest(path=path), self.assertRaises(ValueError):
                    r._paths(base, path)
            self.assertEqual(r._paths(base, work / 'new'), (base, work / 'new'))
            self.assertEqual(base.read_bytes(), '只读基底'.encode('utf-8'))

    def test_preview_rejected_and_source_untouched(self):
        text = (r.SOURCE / 'main.py').read_text(encoding='utf-8-sig')
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory)
            for name in ('main', *r.PYZ_MODULES):
                (source / f'{name}.py').write_text((r.SOURCE / f'{name}.py').read_text(encoding='utf-8-sig'), encoding='utf-8')
            for changed in (text.replace('UI_PREVIEW = False', 'UI_PREVIEW = True'),
                            text + '\nUI_PREVIEW = False\n',
                            text.replace('UI_PREVIEW = False', 'UI_PREVIEW = bool(0)')):
                (source / 'main.py').write_text(changed, encoding='utf-8')
                with mock.patch.object(r, 'SOURCE', source), self.assertRaises(r.RebuildError):
                    r._sources()
        self.assertEqual((r.SOURCE / 'main.py').read_text(encoding='utf-8-sig'), text)

    def test_cli_notes_file_and_explicit_key(self):
        with tempfile.TemporaryDirectory() as directory:
            notes = Path(directory) / 'notes.txt'
            notes.write_text('自定义补丁说明', encoding='utf-8-sig')
            with mock.patch.object(r, 'rebuild', return_value=(None, None, {})) as build, \
                    mock.patch('builtins.print'):
                self.assertEqual(r.main(['--base', 'base.exe', '--output-dir', 'new',
                                         '--notes-file', str(notes), '--signing-key', 'fixture.pem']), 0)
            build.assert_called_once_with(Path('base.exe'), Path('new'), Path('fixture.pem'), notes='自定义补丁说明')

    def test_environment_guards(self):
        import PyInstaller
        for value in ('6.11.0', '6.20.0'):
            with mock.patch.object(PyInstaller, '__version__', value), self.assertRaises(r.RebuildError):
                r._environment()
        with mock.patch.object(r.sys, 'version_info', (3, 12)), self.assertRaises(r.RebuildError):
            r._environment()


@unittest.skipUnless(sys.platform == 'win32', '真实 PE 静态重建仅支持 Windows')
class IsolatedBuildTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # v2.22 起源码包含独立终端快照模块（term_snapshot.py）并新增前端文件，
        # 超出本工具冻结的文件清单；v2.22+ 发布流程改用 PyInstaller 全量构建 +
        # 签名清单校验，历史 surgical 基线重建回归按版本边界停用。
        if (ROOT / 'source' / 'term_snapshot.py').exists():
            raise unittest.SkipTest('源码已演进到 v2.22+，本工具只覆盖 v2.21 及以前的文件清单')
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        from PyInstaller.archive.readers import CArchiveReader, ZlibArchiveReader
        cls.Reader, cls.Pyz = CArchiveReader, ZlibArchiveReader
        cls.project_base, cls.original = read_base_fixture()
        cls.temp = tempfile.TemporaryDirectory(prefix='test-v2151-')
        cls.addClassCleanup(cls.temp.cleanup)
        cls.work = Path(cls.temp.name).resolve()
        cls.source = cls.work / 'source'
        (cls.source / 'public/js').mkdir(parents=True)
        for relative in ('main.py', 'updater.py', 'update_runtime.py', 'public/js/app.js'):
            (cls.source / relative).write_bytes((r.SOURCE / relative).read_bytes())
        cls.key = ec.generate_private_key(ec.SECP256R1())
        cls.public = base64.b64encode(cls.key.public_key().public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)).decode('ascii')
        cls.key_path = cls.work / 'fixture.pem'
        cls.key_path.write_bytes(cls.key.private_bytes(serialization.Encoding.PEM,
                                                      serialization.PrivateFormat.PKCS8,
                                                      serialization.NoEncryption()))
        path = cls.source / 'updater.py'
        text = path.read_text(encoding='utf-8')
        node = next(n for n in ast.parse(text).body if isinstance(n, ast.Assign)
                    and any(isinstance(t, ast.Name) and t.id == 'PUBLIC_KEY' for t in n.targets))
        text = text.replace(ast.get_source_segment(text, node), f'PUBLIC_KEY = {cls.public!r}', 1)
        path.write_text(text, encoding='utf-8')
        cls.helper = r._helpers()
        original_ar = cls.Reader(str(cls.project_base))
        old_pyz = original_ar.extract('PYZ-00.pyz')
        pyz_path = cls.work / 'original.pyz'
        pyz_path.write_bytes(old_pyz)
        pyz = cls.Pyz(str(pyz_path))
        old_updater = r._updater(pyz.extract('updater'), '_fixture_old_updater')
        def fixture_key(code):
            return code.replace(co_consts=tuple(fixture_key(v) if isinstance(v, types.CodeType)
                                else cls.public if v == old_updater.PUBLIC_KEY else v for v in code.co_consts))
        fixture_code = fixture_key(pyz.extract('updater'))
        cls.base = cls.work / 'base.exe'
        overlay = r._archive_overlay(cls.original, original_ar,
                    {'PYZ-00.pyz': cls.helper._rebuild_pyz(old_pyz, pyz, {'updater': fixture_code}, {})}, cls.helper)
        cls.helper._join_carchive(cls.base, cls.original[:original_ar._start_offset], overlay)
        cls.base_raw = cls.base.read_bytes()
        cls.base_sha = hashlib.sha256(cls.base_raw).hexdigest()
        cls.base.with_suffix('.build.json').write_text(json.dumps(dict(
            sha256=cls.base_sha, entries=326, size=len(cls.base_raw), preview=False)), encoding='utf-8')
        cls.old = r._updater(fixture_code, '_fixture_signed_old')
        manifest = dict(product=cls.old.PRODUCT, version='2.15',
                        package='2.15/ugreen-NAS-SSH-Client-v2.15.exe', size=len(cls.base_raw),
                        sha256=cls.base_sha, notes='隔离基底')
        cls.latest_raw = json.dumps(cls.helper._sign(manifest, cls.key_path, cls.old)).encode('utf-8')
        (cls.work / 'latest.json').write_bytes(cls.latest_raw)
        cls.output = cls.work / 'result'
        # 只允许临时测试密钥路径；误读生产密钥会立即失败。
        read_bytes = Path.read_bytes
        def guarded_read(path):
            if path.suffix == '.pem' and path != cls.key_path:
                raise AssertionError('禁止读取生产私钥')
            return read_bytes(path)
        with mock.patch.object(r, 'SOURCE', cls.source), mock.patch.object(r, 'BASE_SHA256', cls.base_sha), \
                mock.patch.object(Path, 'read_bytes', guarded_read), \
                mock.patch.object(socket.socket, 'connect', side_effect=AssertionError('禁止网络')):
            cls.exe, cls.latest, cls.report = r.rebuild(cls.base, cls.output, cls.key_path, notes='隔离补丁说明', now=NOW)
        cls.ar = cls.Reader(str(cls.base))
        cls.ar2 = cls.Reader(str(cls.exe))
        cls.result_raw = cls.exe.read_bytes()
        verify = cls.work / 'result.pyz'
        verify.write_bytes(cls.ar2.extract('PYZ-00.pyz'))
        cls.pyz2 = cls.Pyz(str(verify))
        cls.new = r._updater(cls.pyz2.extract('updater'), '_fixture_result')
        cls.manifest = json.loads(cls.latest.read_bytes())

    def tearDown(self):
        self.assertEqual(self.project_base.read_bytes(), self.original)
        self.assertEqual(self.base.read_bytes(), self.base_raw)
        self.assertEqual((self.work / 'latest.json').read_bytes(), self.latest_raw)

    def test_exact_surgical_scope_and_raw_preservation(self):
        self.assertEqual(self.report['replaced'], ['main', r.APP_ENTRY, 'PYZ-00.pyz'])
        self.assertEqual(self.report['untouched_compressed_entries'], 323)
        self.assertEqual(list(self.ar.toc), list(self.ar2.toc))
        self.assertEqual(self.ar.options, self.ar2.options)
        for name, (pos, size, *_) in self.ar.toc.items():
            if name not in self.report['replaced']:
                pos2, size2 = self.ar2.toc[name][:2]
                self.assertEqual(self.base_raw[self.ar._start_offset + pos:self.ar._start_offset + pos + size],
                                 self.result_raw[self.ar2._start_offset + pos2:self.ar2._start_offset + pos2 + size2])
        replacements = {'main': marshal.dumps(compile((self.source / 'main.py').read_text(encoding='utf-8-sig'), 'main.py', 'exec')),
                        r.APP_ENTRY: (self.source / 'public/js/app.js').read_bytes(),
                        'PYZ-00.pyz': self.ar2.extract('PYZ-00.pyz')}
        damaged = bytearray(self.result_raw)
        pos = self.ar2.toc[r'public\index.html'][0] + self.ar2._start_offset
        damaged[pos] ^= 1
        with self.assertRaises(r.RebuildError):
            r._verify_archive(self.base_raw, self.ar, damaged, self.ar2, replacements)

    def test_pyz_two_modules_only_and_tampering_rejected(self):
        old_raw = self.ar.extract('PYZ-00.pyz')
        path = self.work / 'fixture-old.pyz'
        path.write_bytes(old_raw)
        old = self.Pyz(str(path))
        new_raw = self.ar2.extract('PYZ-00.pyz')
        codes = {name: compile((self.source / f'{name}.py').read_text(encoding='utf-8-sig'), name + '.py', 'exec')
                 for name in r.PYZ_MODULES}
        count = r._verify_pyz(old_raw, old, new_raw, self.pyz2, codes)
        self.assertEqual(count, len(old.toc) - 2)
        damaged = bytearray(new_raw)
        other = next(name for name in old.toc if name not in r.PYZ_MODULES)
        damaged[self.pyz2.toc[other][1]] ^= 1
        with self.assertRaises(r.RebuildError):
            r._verify_pyz(old_raw, old, damaged, self.pyz2, codes)
        codes['updater'] = compile('raise RuntimeError', 'updater.py', 'exec')
        with self.assertRaises(r.RebuildError):
            r._verify_pyz(old_raw, old, new_raw, self.pyz2, codes)

    def test_pe_version_numeric_and_protected_data(self):
        import pefile
        self.assertEqual(self.report['version'], '2.15.1.20261023-1645')
        self.assertEqual(self.new.pe_version(self.report['version']), '2.15.1')
        with pefile.PE(str(self.exe)) as pe:
            self.assertEqual(pe.OPTIONAL_HEADER.DATA_DIRECTORY[4].Size, 0)
            for fixed in pe.VS_FIXEDFILEINFO:
                for ms, ls in ((fixed.FileVersionMS, fixed.FileVersionLS),
                               (fixed.ProductVersionMS, fixed.ProductVersionLS)):
                    self.assertEqual((ms >> 16, ms & 65535, ls >> 16, ls & 65535), (2, 15, 1, 1023))
            for group in pe.FileInfo:
                for child in group:
                    if child.Key == b'StringFileInfo':
                        for table in child.StringTable:
                            for field in (b'FileVersion', b'ProductVersion'):
                                self.assertEqual(table.entries[field].decode(), self.report['version'])
        before, protected, _ = self.helper._pe_snapshot(self.base_raw[:self.ar._start_offset])
        after, protected2, _ = self.helper._pe_snapshot(self.result_raw[:self.ar2._start_offset])
        self.assertEqual(protected, protected2)
        self.assertEqual(set(before), set(after))
        for key in before:
            if key[0] != 16:
                self.assertEqual(before[key], after[key])

    def test_signed_package_and_future_versions(self):
        self.new.verify_package(self.exe, self.manifest)
        self.assertEqual(self.manifest['version'], '2.15.1')
        self.assertEqual(self.manifest['package'], '2.15.1/' + r.PACKAGE_NAME)
        self.assertEqual(self.manifest['notes'], '隔离补丁说明')
        self.assertEqual(self.manifest['sha256'], hashlib.sha256(self.result_raw).hexdigest())
        with self.assertRaises(self.new.UpdateError):
            self.new.verify_manifest(dict(self.manifest, notes='篡改'))
        with self.assertRaises(self.old.UpdateError):
            self.old.parse_version('2.15.1')
        for flag in ('manual_only', 'public_latest_unchanged', 'base_embedded_updater_rejects_patch',
                     'target_dependencies_verified', 'verify_package_passed', 'product_public_key_unchanged'):
            self.assertTrue(self.report[flag])
        self.assertFalse(self.report['old_2_15_online_compatible'])
        self.assertFalse(self.report['server_written'])
        self.assertFalse(self.report['preview'])
        self.assertEqual(self.old.PUBLIC_KEY, self.new.PUBLIC_KEY)
        self.assertLess(self.new.parse_version('2.15.1'), self.new.parse_version('2.16'))
        self.assertLess(self.new.parse_version('2.16'), self.new.parse_version('2.17'))

    def test_rejects_wrong_base_and_existing_output_without_writes(self):
        output = self.work / 'must-not-exist'
        with mock.patch.object(r, 'SOURCE', self.source):
            with self.assertRaisesRegex(r.RebuildError, 'SHA256'):
                r.rebuild(self.base, output, self.key_path)
        self.assertFalse(output.exists())
        with mock.patch.object(r, 'SOURCE', self.source), mock.patch.object(r, 'BASE_SHA256', self.base_sha):
            with self.assertRaisesRegex(r.RebuildError, '输出目录必须不存在'):
                r.rebuild(self.base, self.output, self.key_path)

    def test_compatibility_guard_does_not_claim_old_online_support(self):
        with mock.patch.object(self.old, 'parse_version', side_effect=self.new.parse_version):
            with self.assertRaisesRegex(r.RebuildError, '未严格拒绝'):
                r._legacy_compatibility(self.old, self.new)
        with mock.patch.object(self.new, 'PUBLIC_KEY', 'changed'):
            with self.assertRaisesRegex(r.RebuildError, '禁止改变'):
                r._legacy_compatibility(self.old, self.new)


if __name__ == '__main__':
    unittest.main()

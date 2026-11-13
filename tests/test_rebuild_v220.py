"""真实 v2.16 到 v2.20；仅临时测试密钥，不读生产私钥、不启动 EXE。"""
import base64
from contextlib import redirect_stdout
import ctypes
import datetime
import importlib.util
import io
import json
import os
from pathlib import Path
import struct
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from PyInstaller.archive.readers import CArchiveReader

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('rebuild_v220', ROOT / 'extracted/rebuild_v220.py')
v = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(v)
NOW = datetime.datetime(2026, 10, 29, 23, 30, tzinfo=datetime.timezone(datetime.timedelta(hours=8)))


def read_base_fixture():
    value = os.environ.get('V216_TEST_BASE')
    if not value or not Path(value).is_file():
        if os.environ.get('SSH_CLIENT_REQUIRE_BASE') == '1':
            raise AssertionError('必须提供正式 v2.16 基底 V216_TEST_BASE')
        raise unittest.SkipTest('需要正式 v2.16 只读基底 V216_TEST_BASE')
    path = Path(value).resolve()
    raw = path.read_bytes()
    if v.digest(raw) != v.BASE_SHA256:
        raise AssertionError('正式 v2.16 基底 SHA256 不匹配')
    return path, raw


class FixtureTests(unittest.TestCase):
    def test_fixture_missing_only_skips_when_optional(self):
        for required, error in [('0', unittest.SkipTest), ('1', AssertionError)]:
            with self.subTest(required=required), mock.patch.dict(os.environ, {
                'V216_TEST_BASE': '', 'SSH_CLIENT_REQUIRE_BASE': required,
            }), self.assertRaises(error):
                read_base_fixture()

    def test_wrong_fixture_hash_never_skips(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'wrong.exe'
            path.write_bytes(b'MZwrong')
            for required in ('0', '1'):
                with self.subTest(required=required), mock.patch.dict(os.environ, {
                    'V216_TEST_BASE': str(path), 'SSH_CLIENT_REQUIRE_BASE': required,
                }), self.assertRaisesRegex(AssertionError, 'SHA256'):
                    read_base_fixture()

    def test_cli_uses_notes_file_and_explicit_key(self):
        with tempfile.TemporaryDirectory() as directory:
            notes = Path(directory) / 'notes.txt'
            notes.write_text('v2.20 测试说明', encoding='utf-8')
            with mock.patch.object(v, 'build') as build:
                v.main(['--base', 'base.exe', '--output', 'out.exe', '--signing-key', 'fixture.pem',
                        '--notes-file', str(notes)])
            build.assert_called_once_with(Path('base.exe'), Path('out.exe'),
                                          signing_key=Path('fixture.pem'), notes='v2.20 测试说明')


class Rebuild220Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # v2.22 起源码包含独立终端快照模块（term_snapshot.py）并新增前端文件，
        # 超出本工具冻结的文件清单；v2.22+ 发布流程改用 PyInstaller 全量构建 +
        # 签名清单校验，历史 surgical 基线重建回归按版本边界停用。
        if (ROOT / 'source' / 'term_snapshot.py').exists():
            raise unittest.SkipTest('源码已演进到 v2.22+，本工具只覆盖 v2.21 及以前的文件清单')
        cls.base, cls.raw = read_base_fixture()
        cls.previous = v._load('_v220_test_previous', ROOT / 'extracted/rebuild_v2151.py')
        cls.helper = cls.previous._helpers()
        cls.updater = cls.helper._load_updater()
        cls.archive = CArchiveReader(str(cls.base))
        cls.boot = cls.raw[:cls.archive._start_offset]
        cls.resources, cls.protected, cls.pe_end = cls.helper._pe_snapshot(cls.boot)
        cls.icon_raw = (ROOT / 'source/assets/app-icon.ico').read_bytes()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        self.output = self.folder / v.PACKAGE_NAME
        self.commit = 'a' * 40
        self.git = mock.patch.object(v, '_git_state', return_value=(self.commit, []))
        self.git.start()
        self.addCleanup(self.git.stop)

    def tearDown(self):
        self.assertEqual(self.base.read_bytes(), self.raw, '只读基底发生改变')

    def build(self, **kwargs):
        with redirect_stdout(io.StringIO()):
            return v.build(self.base, self.output, now=NOW, **kwargs)

    def no_outputs(self):
        self.assertFalse(self.output.exists())
        self.assertFalse(self.output.with_suffix('.build.json').exists())
        self.assertFalse((self.folder / 'latest.json').exists())

    def fixture_key(self):
        key = ec.generate_private_key(ec.SECP256R1())
        public = base64.b64encode(key.public_key().public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)).decode()
        path = self.folder / 'fixture.pem'
        path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                          serialization.NoEncryption()))
        return path, public

    def test_signed_build_verifies_archive_pe_signature_and_native_icons(self):
        key_path, public = self.fixture_key()
        loader = v._load
        helper = self.previous._helpers()
        updater = helper._load_updater()
        sign, verify = helper._sign, updater.verify_package
        release_key = v._load('_v220_fixture_key', ROOT / 'extracted/release_key.py')

        def load(name, path):
            if name == '_v220_archive_helpers':
                previous = loader(name, path)
                previous._helpers = lambda: helper
                return previous
            if name == '_v220_release_key':
                return SimpleNamespace(resolve_signing_key=lambda path:
                    release_key.resolve_signing_key(path, public_key=public))
            return loader(name, path)

        # Inject the ephemeral test key only at signing/verification boundaries.
        # Source, frozen updater and their production public key stay untouched.
        with mock.patch.object(v, '_load', side_effect=load), \
             mock.patch.object(helper, '_load_updater', return_value=updater), \
             mock.patch.object(helper, '_sign', side_effect=lambda manifest, path, unused:
                 sign(manifest, path, SimpleNamespace(_safe_path=updater._safe_path, PUBLIC_KEY=public))), \
             mock.patch.object(updater, 'verify_package', side_effect=lambda path, manifest:
                 verify(path, manifest, public_key=public)):
            self.build(signing_key=key_path)
        manifest = updater.verify_manifest(json.loads((self.folder / 'latest.json').read_bytes()), public)
        verify(self.output, manifest, public_key=public)
        self.assertEqual(manifest['version'], '2.20')
        self.assertEqual(manifest['package'], '2.20/' + v.PACKAGE_NAME)
        report = json.loads(self.output.with_suffix('.build.json').read_bytes())
        self.assertTrue(report['signed_manifest'])
        self.assertEqual(report['source_commit'], self.commit)
        self.assertFalse(report['source_dirty'])
        self.assertEqual(report['numeric_version'], [2, 20, 2026, 1029])
        self.assertEqual(report['untouched_compressed_entries'], 320)
        self.assertEqual(report['entries'], 326)
        self.assertEqual(report['replaced'], ['main', 'public\\css\\style.css', 'public\\index.html',
                                            'public\\js\\app.js', 'public\\js\\device.js', 'public\\js\\status.js'])
        self.assertTrue(report['pyz_byte_identical'])
        self.assertTrue(report['target_dependencies_verified'])
        self.assertTrue(report['product_public_key_unchanged'])
        candidate = self.output.read_bytes()
        updated = CArchiveReader(str(self.output))
        for asset in v.PUBLIC_FILES:
            self.assertEqual(updated.extract(asset.replace('/', '\\')), (ROOT / 'source' / asset).read_bytes())
        self.assertEqual(updated._start_offset, self.archive._start_offset)
        self.assertEqual(updated.extract('PYZ-00.pyz'), self.archive.extract('PYZ-00.pyz'))
        for name, metadata in self.archive.toc.items():
            if name in report['replaced']:
                continue
            pos, size = metadata[:2]
            pos2, size2 = updated.toc[name][:2]
            self.assertEqual(metadata[1:], updated.toc[name][1:])
            self.assertEqual(self.raw[self.archive._start_offset + pos:self.archive._start_offset + pos + size],
                             candidate[updated._start_offset + pos2:updated._start_offset + pos2 + size2])
        resources, protected, end = self.helper._pe_snapshot(candidate[:updated._start_offset])
        self.assertEqual(protected, self.protected)
        self.assertEqual(end, self.pe_end)
        self.assertEqual(set(resources), set(self.resources))
        changed = {key for key in resources if resources[key] != self.resources[key]}
        self.assertEqual(changed, {key for key in resources if key[0] in (3, 14, 16)})
        self.assertEqual(resources[(24, 1, 0)], self.resources[(24, 1, 0)])
        expected_icons, _ = v._icon_resources(self.icon_raw, self.resources)
        for key, value in expected_icons.items():
            self.assertEqual(resources[key], value)
        self.assertEqual(updater._product_info(self.output)['FileVersion'], '2.20.2026.1029-2330')
        shell32, user32 = ctypes.WinDLL('shell32'), ctypes.WinDLL('user32')
        extract = shell32.ExtractIconExW
        extract.argtypes = [ctypes.c_wchar_p, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p),
                            ctypes.POINTER(ctypes.c_void_p), ctypes.c_uint]
        extract.restype = ctypes.c_uint
        user32.DestroyIcon.argtypes, user32.DestroyIcon.restype = [ctypes.c_void_p], ctypes.c_int
        large, small = ctypes.c_void_p(), ctypes.c_void_p()
        try:
            self.assertGreater(extract(str(self.output), 0, ctypes.byref(large), ctypes.byref(small), 1), 0)
            self.assertTrue(large.value)
            self.assertTrue(small.value)
        finally:
            for handle in {large.value, small.value} - {None}:
                user32.DestroyIcon(handle)

    def test_unsigned_build_never_resolves_a_key_or_emits_latest(self):
        loader = v._load
        def load(name, path):
            self.assertNotEqual(name, '_v220_release_key')
            return loader(name, path)
        with mock.patch.object(v, '_load', side_effect=load):
            self.build()
        self.assertTrue(self.output.exists())
        self.assertFalse((self.folder / 'latest.json').exists())
        self.assertFalse(json.loads(self.output.with_suffix('.build.json').read_bytes())['signed_manifest'])

    def test_dirty_signed_source_fails_before_reading_key(self):
        with mock.patch.object(v, '_git_state', return_value=(self.commit, ['?? secret-untracked.py'])), \
             self.assertRaisesRegex(ValueError, '干净源码'):
            self.build(signing_key=self.folder / 'does-not-exist.pem')
        self.no_outputs()

    def test_wrong_base_fails_without_outputs(self):
        wrong = self.folder / 'wrong.exe'
        wrong.write_bytes(b'MZwrong')
        with self.assertRaisesRegex(ValueError, 'SHA256'):
            v.build(wrong, self.output)
        self.no_outputs()

    def test_existing_outputs_never_overwritten(self):
        for name in (v.PACKAGE_NAME, Path(v.PACKAGE_NAME).with_suffix('.build.json').name, 'latest.json'):
            with self.subTest(name=name):
                path = self.folder / name
                path.write_bytes(b'preserved')
                with self.assertRaises(ValueError):
                    self.build()
                self.assertEqual(path.read_bytes(), b'preserved')
                path.unlink()
                self.no_outputs()

    def test_preview_source_is_refused(self):
        read = v._read_file
        def changed(path, updater):
            raw = read(path, updater)
            return raw.replace(b'UI_PREVIEW = False', b'UI_PREVIEW = True', 1) if path.name == 'main.py' else raw
        with mock.patch.object(v, '_read_file', side_effect=changed), self.assertRaisesRegex(ValueError, 'UI_PREVIEW'):
            self.build()
        self.no_outputs()

    def test_changed_unshipped_frontend_is_refused(self):
        read = v._read_file
        def changed(path, updater):
            raw = read(path, updater)
            return raw + b'\nconst unshipped = true;\n' if path.name == 'sftp.js' else raw
        with mock.patch.object(v, '_read_file', side_effect=changed), self.assertRaisesRegex(ValueError, '未打包的前端'):
            self.build()
        self.no_outputs()

    def test_changed_unshipped_python_is_refused(self):
        read = v._read_file
        def changed(path, updater):
            raw = read(path, updater)
            return raw + b'\nunshipped = True\n' if path.name == 'utils.py' else raw
        with mock.patch.object(v, '_read_file', side_effect=changed), self.assertRaisesRegex(ValueError, '未打包的 Python'):
            self.build()
        self.no_outputs()

    def test_invalid_icon_directory_ranges_and_dimensions_are_refused(self):
        variants = [b'', self.icon_raw[:40]]
        wrong_size = bytearray(self.icon_raw)
        wrong_size[6] = 17
        variants.append(wrong_size)
        outside = bytearray(self.icon_raw)
        struct.pack_into('<I', outside, 6 + 12, len(outside))
        variants.append(outside)
        overlap = bytearray(self.icon_raw)
        struct.pack_into('<I', overlap, 6 + 16 + 12, struct.unpack_from('<I', overlap, 6 + 12)[0])
        variants.append(overlap)
        for value in variants:
            with self.subTest(length=len(value)), self.assertRaises(ValueError):
                v._icon_resources(value, self.resources)

    def test_resource_capacity_and_unrelated_resource_are_refused(self):
        for replacements in ({(3, 1, 0): b'x' * (len(self.resources[(3, 1, 0)]) + 1)},
                             {(24, 1, 0): self.resources[(24, 1, 0)]}, {(3, 99, 0): b'not-present'}):
            with self.subTest(keys=list(replacements)), self.assertRaises(ValueError):
                v._patch_resources(self.boot, self.helper, replacements)

    def test_shorter_date_version_keeps_layout_and_updates_both_strings(self):
        from PyInstaller.utils.win32 import versioninfo
        replacements, version, numeric = v._version_resources(
            self.resources, self.helper, datetime.datetime(2027, 1, 2, 3, 4))
        patched = v._patch_resources(self.boot, self.helper, replacements)
        resources, protected, end = self.helper._pe_snapshot(patched)
        self.assertEqual(protected, self.protected)
        self.assertEqual(end, self.pe_end)
        self.assertEqual(version, '2.20.2027.102-0304')
        self.assertEqual(numeric, (2, 20, 2027, 102))
        info = versioninfo.VSVersionInfo()
        info.fromRaw(resources[(16, 1, 0)])
        versions = [item.val for child in info.kids if isinstance(child, versioninfo.StringFileInfo)
                    for table in child.kids for item in table.kids if item.name in ('FileVersion', 'ProductVersion')]
        self.assertEqual(versions, [version, version])

    def test_corrupted_pe_code_fails_before_output(self):
        import pefile
        patch = v._patch_resources
        def damage(boot, helper, replacements):
            raw = bytearray(patch(boot, helper, replacements))
            with pefile.PE(data=bytes(raw)) as pe:
                text = next(section for section in pe.sections if section.Name.rstrip(b'\0') == b'.text')
                raw[text.PointerToRawData] ^= 1
            return bytes(raw)
        with mock.patch.object(v, '_patch_resources', side_effect=damage), self.assertRaisesRegex(ValueError, '最终 PE'):
            self.build()
        self.no_outputs()

    def test_git_drift_fails_before_output(self):
        with mock.patch.object(v, '_git_state', side_effect=[(self.commit, []), ('b' * 40, [])]), \
             self.assertRaisesRegex(ValueError, '构建期间 Git'):
            self.build()
        self.no_outputs()

    def test_source_drift_fails_before_output(self):
        read, seen = v._read_file, 0
        def changed(path, updater):
            nonlocal seen
            raw = read(path, updater)
            if path.name == 'main.py':
                seen += 1
                if seen > 1:
                    return raw + b'\n# changed during build\n'
            return raw
        with mock.patch.object(v, '_read_file', side_effect=changed), self.assertRaisesRegex(ValueError, '源文件改变'):
            self.build()
        self.no_outputs()

    def test_wrong_signing_key_fails_without_artifacts(self):
        key, _ = self.fixture_key()
        with self.assertRaisesRegex(ValueError, 'PUBLIC_KEY.*不匹配'):
            self.build(signing_key=key)
        self.no_outputs()

    def test_output_race_preserves_conflicting_file_and_removes_only_owned_files(self):
        first, conflict = self.folder / 'first', self.folder / 'conflict'
        conflict.write_bytes(b'other-owner')
        with self.assertRaises(FileExistsError):
            v._write_outputs([(first, b'owned'), (conflict, b'new')])
        self.assertFalse(first.exists())
        self.assertEqual(conflict.read_bytes(), b'other-owner')


if __name__ == '__main__':
    unittest.main()

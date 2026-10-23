"""仅复制项目基底到临时目录，静态检查 PE/CArchive，不执行任何 EXE。"""
import datetime
import hashlib
import importlib.util
import os
from pathlib import Path
import struct
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('rebuild_v210', ROOT / 'extracted/rebuild_v210.py')
r = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(r)
OLD = '2.09.2026.106-1737'
NOW = datetime.datetime(2026, 10, 13, 9, 7)
NEW = '2.10.2026.1013-0907'


@unittest.skipUnless(os.name == 'nt', '真实资源更新仅在 Windows 上运行')
class VersionResourceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PyInstaller.archive.readers import CArchiveReader
        from PyInstaller.utils.win32 import versioninfo
        cls.Reader = CArchiveReader
        cls.vi = versioninfo
        cls.project_base = ROOT / 'base/ugreen-NAS-SSH-Client-v1.34.exe'
        cls.original_bytes = cls.project_base.read_bytes()
        cls.original_hash = hashlib.sha256(cls.original_bytes).hexdigest()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='test-v210-')
        self.addCleanup(self.temp.cleanup)
        self.work = Path(self.temp.name)
        self.base = self.work / 'mock-v209.exe'
        self.output = self.work / 'v210.exe'
        # 项目保存的 1.34 基底作为资源/归档素材；仅临时副本模拟正式 2.09 版本。
        self.base.write_bytes(self.original_bytes)
        original = self.Reader(str(self.base))
        self.overlay = self.original_bytes[original._start_offset:]
        pe_path = self.work / 'fixture-bootloader.exe'
        pe_path.write_bytes(self.original_bytes[:original._start_offset])
        resources, _, _ = r._pe_snapshot(pe_path.read_bytes())
        replacements = {key: r._version_resource(raw, OLD, (2, 9, 106, 1737))
                        for key, raw in resources.items() if key[0] == 16}
        r._update_pe_resources(pe_path, replacements)
        self.base.write_bytes(pe_path.read_bytes() + self.overlay)
        self.base_bytes = self.base.read_bytes()
        self.ar = self.Reader(str(self.base))
        self.bootloader = self.base_bytes[:self.ar._start_offset]

    def tearDown(self):
        self.assertEqual(self.base.read_bytes(), self.base_bytes)
        self.assertEqual(hashlib.sha256(self.project_base.read_bytes()).hexdigest(), self.original_hash)

    def resource_map(self, path):
        # 独立使用 pefile 读取实际数据，不以生产校验函数代替测试断言。
        import pefile
        with pefile.PE(str(path)) as pe:
            resources = {}
            for kind in pe.DIRECTORY_ENTRY_RESOURCE.entries:
                for name in kind.directory.entries:
                    for language in name.directory.entries:
                        data = language.data.struct
                        resources[(kind.id, name.id, language.id)] = pe.get_data(data.OffsetToData, data.Size)
            return resources

    def assert_version(self, path, expected, numeric):
        import pefile
        with pefile.PE(str(path)) as pe:
            for fixed in pe.VS_FIXEDFILEINFO:
                self.assertEqual((fixed.FileVersionMS >> 16, fixed.FileVersionMS & 65535,
                                  fixed.FileVersionLS >> 16, fixed.FileVersionLS & 65535), numeric)
                self.assertEqual((fixed.ProductVersionMS >> 16, fixed.ProductVersionMS & 65535,
                                  fixed.ProductVersionLS >> 16, fixed.ProductVersionLS & 65535), numeric)
            tables = [table for group in pe.FileInfo for child in group
                      if child.Key == b'StringFileInfo' for table in child.StringTable]
            self.assertTrue(tables)
            for table in tables:
                self.assertEqual(table.entries[b'FileVersion'].decode('utf-8'), expected)
                self.assertEqual(table.entries[b'ProductVersion'].decode('utf-8'), expected)
        # Windows 加载仅作为数据文件，不执行入口点。
        windows_info = self.vi.read_version_info_from_executable(str(path))
        values = [s.val for child in windows_info.kids if isinstance(child, self.vi.StringFileInfo)
                  for table in child.kids for s in table.kids if s.name in ('FileVersion', 'ProductVersion')]
        self.assertTrue(values)
        self.assertEqual(set(values), {expected})

    def assert_archive_unchanged(self, path):
        updated = self.Reader(str(path))
        whole = path.read_bytes()
        self.assertEqual(whole[updated._start_offset:], self.overlay)
        self.assertEqual(updated.toc, self.ar.toc)
        self.assertEqual(updated.options, self.ar.options)
        self.assertEqual(whole[-88:], self.base_bytes[-88:])
        for name, (offset, length, _, _, _) in self.ar.toc.items():
            with self.subTest(entry=name):
                self.assertEqual(whole[updated._start_offset + offset:updated._start_offset + offset + length],
                                 self.base_bytes[self.ar._start_offset + offset:self.ar._start_offset + offset + length])
        self.assertEqual(updated.extract('PYZ-00.pyz'), self.ar.extract('PYZ-00.pyz'))

    def test_longer_version_preserves_resources_imports_archive(self):
        self.assertEqual(len(OLD), 18)
        self.assertEqual(len(NEW), len(OLD) + 1)
        self.assert_version(self.base, OLD, (2, 9, 106, 1737))
        before = self.resource_map(self.base)
        result, version = r.update_version_resource(self.base, self.output, NOW)
        self.assertEqual(result.resolve(), self.output.resolve())
        self.assertEqual(version, NEW)
        self.assert_version(result, NEW, (2, 10, 2026, 1013))
        after = self.resource_map(result)
        self.assertEqual(set(before), set(after))
        self.assertTrue({3, 14, 24} <= {key[0] for key in before})
        for key, blob in before.items():
            if key[0] != 16:
                self.assertEqual(after[key], blob)
        old_info = self.vi.VSVersionInfo()
        old_info.fromRaw(before[(16, 1, 0)])
        new_info = self.vi.VSVersionInfo()
        new_info.fromRaw(after[(16, 1, 0)])
        def other_fields(info):
            return [(table.name, string.name, string.val) for child in info.kids
                    if isinstance(child, self.vi.StringFileInfo) for table in child.kids
                    for string in table.kids if string.name not in ('FileVersion', 'ProductVersion')]
        self.assertEqual(other_fields(old_info), other_fields(new_info))
        self.assertEqual([kid.toRaw() for kid in old_info.kids if isinstance(kid, self.vi.VarFileInfo)],
                         [kid.toRaw() for kid in new_info.kids if isinstance(kid, self.vi.VarFileInfo)])
        for field in ('sig', 'strucVersion', 'fileFlagsMask', 'fileFlags', 'fileOS',
                      'fileType', 'fileSubtype', 'fileDateMS', 'fileDateLS'):
            self.assertEqual(getattr(old_info.ffi, field), getattr(new_info.ffi, field))
        import pefile
        with pefile.PE(str(self.base)) as old, pefile.PE(str(result)) as new:
            def imports(pe):
                return [(i.dll, [(s.name, s.ordinal, s.address) for s in i.imports])
                        for i in pe.DIRECTORY_ENTRY_IMPORT]
            self.assertEqual(imports(old), imports(new))
            old_sections = [(s.Name, s.VirtualAddress, s.get_data()) for s in old.sections if s.Name.rstrip(b'\0') != b'.rsrc']
            new_sections = [(s.Name, s.VirtualAddress, s.get_data()) for s in new.sections if s.Name.rstrip(b'\0') != b'.rsrc']
            self.assertEqual(old_sections, new_sections)
            self.assertEqual(old.OPTIONAL_HEADER.AddressOfEntryPoint, new.OPTIONAL_HEADER.AddressOfEntryPoint)
        self.assert_archive_unchanged(result)

    def test_uses_current_datetime_and_full_time(self):
        clock = mock.Mock()
        clock.now.return_value = datetime.datetime(2026, 12, 31, 23, 59)
        with mock.patch.object(r.datetime, 'datetime', clock):
            _, version = r.update_version_resource(self.base, self.output)
        clock.now.assert_called_once_with()
        self.assertEqual(version, '2.10.2026.1231-2359')
        self.assert_version(self.output, version, (2, 10, 2026, 1231))
        self.assert_archive_unchanged(self.output)

    def test_shorter_date_is_not_length_workaround(self):
        _, version = r.update_version_resource(self.base, self.output, datetime.datetime(2026, 1, 2, 3, 4))
        self.assertEqual(version, '2.10.2026.102-0304')
        self.assert_version(self.output, version, (2, 10, 2026, 102))
        self.assert_archive_unchanged(self.output)

    def test_changed_bootloader_length_relocates_cookie(self):
        patched, version = r._version_patch(self.bootloader, OLD, NOW)
        patched += b'\0' * 512
        with mock.patch.object(r, '_version_patch', return_value=(patched, version)):
            r.update_version_resource(self.base, self.output, NOW)
        self.assertEqual(self.Reader(str(self.output))._start_offset, len(patched))
        self.assert_archive_unchanged(self.output)

    def test_real_resource_growth_changes_pe_size_and_preserves_archive(self):
        resources, _, _ = r._pe_snapshot(self.bootloader)
        # 真实 Windows 资源扩容，不以 mock 尺寸变化代替：VERSIONINFO 增长超过文件对齐。
        large_version = NEW + '.isolated-test' * 200
        replacements = {key: r._version_resource(raw, large_version, (2, 10, 2026, 1013), OLD)
                        for key, raw in resources.items() if key[0] == 16}
        pe_path = self.work / 'grown-bootloader.exe'
        pe_path.write_bytes(self.bootloader)
        r._update_pe_resources(pe_path, replacements)
        grown = pe_path.read_bytes()
        self.assertNotEqual(len(grown), len(self.bootloader))
        r._join_carchive(self.output, grown, self.overlay)
        self.assertEqual(self.Reader(str(self.output))._start_offset, len(grown))
        self.assert_archive_unchanged(self.output)
        self.assert_version(self.output, large_version, (2, 10, 2026, 1013))
        after = self.resource_map(self.output)
        for key, raw in resources.items():
            if key[0] != 16:
                self.assertEqual(after[key], raw)

    def test_windows_receives_pe_only_and_prefix_overlay_is_preserved(self):
        update = r._update_pe_resources
        seen = []
        def inspect(path, replacements):
            raw = path.read_bytes()
            seen.append(len(raw))
            self.assertNotIn(self.overlay[-88:], raw)
            self.assertEqual(r._pe_snapshot(raw)[2], len(raw))
            update(path, replacements)
        prefix = b'isolated-prefix-overlay'
        with mock.patch.object(r, '_update_pe_resources', side_effect=inspect):
            patched, _ = r._version_patch(self.bootloader + prefix, OLD, NOW)
        self.assertEqual(seen, [len(self.bootloader)])
        self.assertTrue(patched.endswith(prefix))

    def test_refuses_resource_and_code_damage_without_output(self):
        update = r._update_pe_resources
        for target in ('icon', 'code'):
            def corrupt(path, replacements):
                update(path, replacements)
                import pefile
                with pefile.PE(str(path)) as pe:
                    if target == 'icon':
                        leaf = next(e for e in pe.DIRECTORY_ENTRY_RESOURCE.entries if e.id == 3).directory.entries[0].directory.entries[0]
                        offset = pe.get_offset_from_rva(leaf.data.struct.OffsetToData)
                    else:
                        offset = pe.sections[0].PointerToRawData
                raw = bytearray(path.read_bytes())
                raw[offset] ^= 1
                path.write_bytes(raw)
            with self.subTest(target=target), mock.patch.object(r, '_update_pe_resources', side_effect=corrupt):
                with self.assertRaises(r.RebuildError):
                    r.update_version_resource(self.base, self.output, NOW)
                self.assertFalse(self.output.exists())

    def test_update_failure_is_discarded_and_base_untouched(self):
        api = self.vi.win32api
        with mock.patch.object(api, 'UpdateResource', side_effect=OSError('隔离资源失败')), \
             mock.patch.object(api, 'EndUpdateResource', wraps=api.EndUpdateResource) as end:
            with self.assertRaises(OSError):
                r.update_version_resource(self.base, self.output, NOW)
        self.assertTrue(end.call_args.args[1])
        self.assertFalse(self.output.exists())

    def test_refuses_existing_output_invalid_year_and_wrong_version(self):
        with self.assertRaises(r.RebuildError):
            r.update_version_resource(self.base, self.base, NOW)
        self.output.write_bytes(b'existing')
        with self.assertRaises(r.RebuildError):
            r.update_version_resource(self.base, self.output, NOW)
        self.assertEqual(self.output.read_bytes(), b'existing')
        for version, now in ((OLD, datetime.datetime(2027, 1, 1)), ('1.34.2026.827-1949', NOW)):
            with self.subTest(version=version), self.assertRaises(r.RebuildError):
                r._version_patch(self.bootloader, version, now)

    def test_rejoin_rejects_invalid_cookie(self):
        bad = bytearray(self.overlay)
        struct.pack_into('!I', bad, len(bad) - 80, len(bad) - 1)
        with self.assertRaises(r.RebuildError):
            r._join_carchive(self.output, self.bootloader, bytes(bad))
        self.assertFalse(self.output.exists())


if __name__ == '__main__':
    unittest.main()

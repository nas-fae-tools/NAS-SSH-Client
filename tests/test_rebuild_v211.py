"""真实 v2.10/2.11 PE、原始压缩字节与生产签名的隔离验证；不执行 EXE。"""
import argparse
import asyncio
import datetime
import ctypes
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
import marshal
import os
from pathlib import Path
import sys
import tempfile
import threading
import types
import unittest
from unittest import mock

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'extracted'))
import rebuild_v211 as r
from PyInstaller.archive.readers import CArchiveReader, ZlibArchiveReader
from PyInstaller.utils.win32 import versioninfo
import pefile

NOW = datetime.datetime(2026, 10, 14, 12, 34)
NEW = '2.11.2026.1014-1234'


def resource_map(path):
    # 独立解析实际磁盘资源，不以生产 snapshot 代替此断言。
    with pefile.PE(str(path)) as pe:
        return {(kind.id, name.id, language.id):
                pe.get_data(language.data.struct.OffsetToData, language.data.struct.Size)
                for kind in pe.DIRECTORY_ENTRY_RESOURCE.entries
                for name in kind.directory.entries for language in name.directory.entries}


class PackageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not os.environ.get('V211_SIGNING_KEY'):
            raise unittest.SkipTest('双版本生产包验收需发布者显式提供库外 V211_SIGNING_KEY；普通源码回归不读取生产私钥')
        cls.temp = tempfile.TemporaryDirectory(prefix='test-v211-')
        cls.addClassCleanup(cls.temp.cleanup)
        cls.work = Path(cls.temp.name)
        base_dir = Path(os.environ['V210_OUTPUT_DIR']) if os.environ.get('V210_OUTPUT_DIR') else ROOT.parent / 'outputs/v2.10'
        cls.base = base_dir / 'ugreen-NAS-SSH-Client-v2.10.exe'
        cls.base_manifest = base_dir / 'latest.json'
        cls.key = Path(os.environ['V211_SIGNING_KEY'])
        cls.updater = r._load_updater()
        cls.base_bytes = cls.base.read_bytes()
        cls.base_json = cls.updater._read_json(cls.base_manifest)
        cls.original = CArchiveReader(str(cls.base))
        cls.boot = cls.base_bytes[:cls.original._start_offset]
        cls.old = cls.updater.read_pe_version(cls.base)
        if os.environ.get('V211_OUTPUT_DIR'):
            cls.package = Path(os.environ['V211_OUTPUT_DIR']) / r.PACKAGE_NAME
            cls.latest = cls.package.parent / 'latest.json'
        else:
            cls.package, cls.latest = r.rebuild(cls.base, cls.base_manifest, cls.work, cls.key, now=NOW)
        cls.signed = cls.updater._read_json(cls.latest)
        cls.new_bytes = cls.package.read_bytes()
        cls.updated = CArchiveReader(str(cls.package))
        cls.version = cls.updater.read_pe_version(cls.package)

    def setUp(self):
        self.case = tempfile.TemporaryDirectory(prefix='case-', dir=self.work)
        self.addCleanup(self.case.cleanup)
        self.directory = Path(self.case.name)

    def tearDown(self):
        self.assertEqual(self.base.read_bytes(), self.base_bytes)
        self.assertEqual(hashlib.sha256(self.base_bytes).hexdigest(), r.BASE_SHA256)

    def signed_file(self, value):
        path = self.directory / 'latest.json'
        path.write_text(json.dumps(r._sign(value, self.key, self.updater), ensure_ascii=False), encoding='utf-8')
        return path

    def test_verified_base_signature_hash_product_pe(self):
        path, whole, archive, version = r.verify_base(self.base, self.base_manifest)
        self.assertEqual((path, whole, archive.toc, version),
                         (self.base, self.base_bytes, self.original.toc, self.old))
        self.assertEqual(self.updater._product_info(self.base)['ProductName'], self.updater.PE_PRODUCT)
        app_js = self.original.extract(r'public\js\app.js').decode('utf-8')
        self.assertIn('function showUpdateNotice', app_js)
        self.assertIn('updateStartupPollingUntil', app_js)
        self.assertIn('update-notice-modal', self.original.extract(r'public\index.html').decode('utf-8'))

    def test_real_versions_numeric_and_strings(self):
        self.assertRegex(self.version, r'^2\.11\.2026\.1014-\d{4}$')
        with pefile.PE(str(self.package)) as pe:
            self.assertTrue(pe.VS_FIXEDFILEINFO)
            for fixed in pe.VS_FIXEDFILEINFO:
                for ms, ls in ((fixed.FileVersionMS, fixed.FileVersionLS),
                               (fixed.ProductVersionMS, fixed.ProductVersionLS)):
                    self.assertEqual((ms >> 16, ms & 65535, ls >> 16, ls & 65535), r.NUMERIC)
            tables = [table for group in pe.FileInfo for child in group
                      if child.Key == b'StringFileInfo' for table in child.StringTable]
            self.assertTrue(tables)
            for table in tables:
                for field in (b'FileVersion', b'ProductVersion'):
                    self.assertEqual(table.entries[field].decode(), self.version)

    def test_other_resources_and_version_metadata_unchanged(self):
        before, after = resource_map(self.base), resource_map(self.package)
        self.assertEqual(set(before), set(after))
        for key, raw in before.items():
            if key[0] != 16:
                self.assertEqual(after[key], raw)
                continue
            old, new = versioninfo.VSVersionInfo(), versioninfo.VSVersionInfo()
            old.fromRaw(raw)
            new.fromRaw(after[key])
            def metadata(info):
                return [(table.name, s.name, s.val) for child in info.kids
                        if isinstance(child, versioninfo.StringFileInfo) for table in child.kids
                        for s in table.kids if s.name not in ('FileVersion', 'ProductVersion')]
            self.assertEqual(metadata(old), metadata(new))
            self.assertEqual([c.toRaw() for c in old.kids if isinstance(c, versioninfo.VarFileInfo)],
                             [c.toRaw() for c in new.kids if isinstance(c, versioninfo.VarFileInfo)])
            for field in ('sig', 'strucVersion', 'fileFlagsMask', 'fileFlags', 'fileOS',
                          'fileType', 'fileSubtype', 'fileDateMS', 'fileDateLS'):
                self.assertEqual(getattr(old.ffi, field), getattr(new.ffi, field))

    def test_protected_pe_sections_imports_headers_unchanged(self):
        self.assertEqual(r._pe_snapshot(self.boot)[1],
                         r._pe_snapshot(self.new_bytes[:self.updated._start_offset])[1])
        with pefile.PE(str(self.base)) as old, pefile.PE(str(self.package)) as new:
            def sections(pe):
                resource = pe.get_section_by_rva(pe.OPTIONAL_HEADER.DATA_DIRECTORY[2].VirtualAddress)
                return [(s.Name, s.VirtualAddress, s.Misc_VirtualSize, s.Characteristics, s.get_data())
                        for s in pe.sections if s is not resource]
            def imports(pe):
                return [(i.dll, [(s.name, s.ordinal, s.address) for s in i.imports])
                        for i in pe.DIRECTORY_ENTRY_IMPORT]
            self.assertEqual(sections(old), sections(new))
            self.assertEqual(imports(old), imports(new))
            self.assertEqual(old.OPTIONAL_HEADER.AddressOfEntryPoint, new.OPTIONAL_HEADER.AddressOfEntryPoint)

    def test_entire_raw_overlay_and_every_compressed_entry_unchanged(self):
        self.assertEqual(self.new_bytes[self.updated._start_offset:], self.base_bytes[self.original._start_offset:])
        self.assertEqual(self.updated.toc, self.original.toc)
        self.assertEqual(self.updated.options, self.original.options)
        for name, (offset, length, _, _, _) in self.original.toc.items():
            with self.subTest(entry=name):
                self.assertEqual(self.new_bytes[self.updated._start_offset + offset:self.updated._start_offset + offset + length],
                                 self.base_bytes[self.original._start_offset + offset:self.original._start_offset + offset + length])
        self.assertEqual(self.updated.extract('main'), self.original.extract('main'))
        self.assertEqual(self.updated.extract('PYZ-00.pyz'), self.original.extract('PYZ-00.pyz'))
        self.assertEqual(self.new_bytes[-88:], self.base_bytes[-88:])

    def test_signed_manifest_fields_and_real_package(self):
        self.updater.verify_manifest(self.signed)
        self.updater.verify_package(self.package, self.signed)
        self.assertEqual(self.signed['product'], self.updater.PRODUCT)
        self.assertEqual(self.signed['version'], '2.11')
        self.assertEqual(self.signed['package'], '2.11/' + r.PACKAGE_NAME)
        self.assertEqual(self.signed['notes'], r.NOTES)
        self.assertEqual(self.signed['sha256'], hashlib.sha256(self.new_bytes).hexdigest())
        self.assertEqual(self.signed['size'], len(self.new_bytes))

    def test_rejects_signed_base209(self):
        manifest = dict(self.base_json, version='2.09', package='2.09/ugreen-NAS-SSH-Client-v2.09.exe')
        with self.assertRaises(r.RebuildError):
            r.verify_base(self.base, self.signed_file(manifest))
        with self.assertRaises(r.RebuildError):
            r._version_patch(self.boot, '2.09.2026.1014-1106', NOW)

    def test_rejects_signed_same_version211(self):
        with self.assertRaises(r.RebuildError):
            r.verify_base(self.package, self.latest)
        with self.assertRaises(r.RebuildError):
            r._version_patch(self.boot, NEW, NOW)

    def test_rejects_tampered_base_and_manifest(self):
        bad = self.directory / 'tampered.exe'
        data = bytearray(self.base_bytes)
        data[-1000] ^= 1
        bad.write_bytes(data)
        with self.assertRaises(self.updater.UpdateError):
            r.verify_base(bad, self.base_manifest, self.updater)
        manifest = dict(self.base_json, notes='篡改说明')
        path = self.directory / 'bad.json'
        path.write_text(json.dumps(manifest), encoding='utf-8')
        with self.assertRaises(self.updater.UpdateError):
            r.verify_base(self.base, path, self.updater)
        # 有合法生产签名也不能将不同哈希的包当作授权基底。
        manifest.update(sha256=hashlib.sha256(data).hexdigest())
        with self.assertRaises(r.RebuildError):
            r.verify_base(bad, self.signed_file(manifest))

    def test_rejects_tampered_new_package(self):
        bad = self.directory / 'new-tampered.exe'
        data = bytearray(self.new_bytes)
        data[-1000] ^= 1
        bad.write_bytes(data)
        with self.assertRaises(self.updater.UpdateError):
            self.updater.verify_package(bad, self.signed)

    def test_current_clock_and_pe_only_preserve_prefix(self):
        update = r._update_pe_resources
        def inspect(path, replacements):
            raw = path.read_bytes()
            self.assertEqual(r._pe_snapshot(raw)[2], len(raw))
            self.assertNotIn(self.base_bytes[-88:], raw)
            self.assertTrue(replacements)
            self.assertEqual({key[0] for key in replacements}, {16})
            update(path, replacements)
        clock = mock.Mock()
        clock.now.return_value = NOW
        prefix = b'isolated-prefix-overlay'
        with mock.patch.object(r.datetime, 'datetime', clock), \
             mock.patch.object(r, '_update_pe_resources', side_effect=inspect):
            patched, version = r._version_patch(self.boot + prefix, self.old)
        clock.now.assert_called_once_with()
        self.assertEqual(version, NEW)
        self.assertTrue(patched.endswith(prefix))

    def test_rejects_other_date_existing_output_wrong_key(self):
        with self.assertRaises(r.RebuildError):
            r._version_patch(self.boot, self.old, datetime.datetime(2026, 10, 15))
        (self.directory / r.PACKAGE_NAME).write_bytes(b'existing')
        with self.assertRaises(r.RebuildError):
            r.rebuild(self.base, self.base_manifest, self.directory, self.key, now=NOW)
        self.assertEqual((self.directory / r.PACKAGE_NAME).read_bytes(), b'existing')
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        key = ec.generate_private_key(ec.SECP256R1())
        wrong = self.directory / 'wrong.pem'
        wrong.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                             serialization.NoEncryption()))
        with self.assertRaises(r.RebuildError):
            r._sign(self.signed, wrong, self.updater)

    def test_rejects_resource_or_protected_code_damage(self):
        update = r._update_pe_resources
        for target in ('icon', 'code'):
            def damage(path, replacements):
                update(path, replacements)
                with pefile.PE(str(path)) as pe:
                    if target == 'icon':
                        kind = next(k for k in pe.DIRECTORY_ENTRY_RESOURCE.entries if k.id == 3)
                        data = kind.directory.entries[0].directory.entries[0].data.struct
                        offset = pe.get_offset_from_rva(data.OffsetToData)
                    else:
                        offset = pe.sections[0].PointerToRawData
                raw = bytearray(path.read_bytes())
                raw[offset] ^= 1
                path.write_bytes(raw)
            with self.subTest(target=target), mock.patch.object(r, '_update_pe_resources', side_effect=damage):
                with self.assertRaises(r.RebuildError):
                    r._version_patch(self.boot, self.old, NOW)

    def test_archived_runtime_reads_real_pe_and_keeps_dev_default(self):
        pyz_path = self.directory / 'unchanged.pyz'
        pyz_path.write_bytes(self.updated.extract('PYZ-00.pyz'))
        archive = ZlibArchiveReader(str(pyz_path))
        code = archive.extract('update_runtime')
        self.assertEqual(code, compile((ROOT / 'source/update_runtime.py').read_text(encoding='utf-8-sig'),
                                       'update_runtime.py', 'exec'))
        scope = {'__name__': '_isolated_v211_runtime'}
        with mock.patch.dict(sys.modules, updater=self.updater):
            exec(code, scope)
        runtime = scope['UpdateRuntime']
        main = marshal.loads(self.updated.extract('main'))
        reader_code = next(c for c in main.co_consts if isinstance(c, types.CodeType)
                           and c.co_name == '_pe_file_version')
        # 只执行归档内无副作用的版本读取函数，不导入或执行 main 的入口。
        read_version = types.FunctionType(reader_code, {'ctypes': ctypes, 'sys': sys})
        with mock.patch.object(sys, 'frozen', True, create=True), \
             mock.patch.object(sys, 'executable', str(self.package)):
            self.assertEqual(read_version(), self.version)
            instance = runtime(None, self.directory, {}, read_version, lambda: None, lambda: None)
        self.assertEqual(instance.current, '2.11')
        self.assertEqual(instance.client.current, (2, 11))
        with mock.patch.object(sys, 'frozen', False, create=True):
            instance = runtime(None, self.directory, {}, lambda: '', lambda: None, lambda: None)
        self.assertEqual(instance.current, '2.10')
        main = marshal.loads(self.updated.extract('main'))
        self.assertIn('UpdateRuntime', main.co_names)

    def test_production_updateclient_loopback_real_package_download(self):
        payloads = {'/ssh-client/latest.json': self.latest.read_bytes(),
                    '/ssh-client/' + self.signed['package']: self.new_bytes}
        seen = []
        class Handler(BaseHTTPRequestHandler):
            def do_GET(handler):
                seen.append(handler.path)
                data = payloads.get(handler.path.split('?', 1)[0])
                if data is None:
                    handler.send_error(404)
                    return
                handler.send_response(200)
                handler.send_header('Content-Length', str(len(data)))
                handler.end_headers()
                handler.wfile.write(data)
            def log_message(handler, *args):
                pass
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        async def check_and_download():
            client = self.updater.UpdateClient(source=f'http://127.0.0.1:{server.server_port}/ssh-client/',
                                               current='2.10', directory=self.directory / 'isolated-downloads')
            manifest = await client.check()
            self.assertEqual(manifest, self.signed)
            self.assertTrue(client.status()['available'])
            downloaded = Path(await client.download())
            self.assertEqual(downloaded.read_bytes(), self.new_bytes)
            self.assertEqual(self.updater.read_pe_version(downloaded), self.version)
            self.updater.verify_package(downloaded, manifest)
            self.assertEqual(client.status()['state'], 'downloaded')
            client.current = (2, 11)
            await client.check()
            self.assertFalse(client.status()['available'])
            with self.assertRaises(self.updater.UpdateError):
                await client.download()
        try:
            asyncio.run(check_and_download())
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)
        self.assertEqual(seen, ['/ssh-client/latest.json', '/ssh-client/' + self.signed['package'] + '?sha256=' + self.signed['sha256'],
                                '/ssh-client/latest.json'])


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description='仅真实 PE 和 loopback 下载验证，不安装、不启动 GUI')
    parser.add_argument('--signing-key', required=True, help='库外生产私钥路径')
    parser.add_argument('--output-dir', help='可选已构建正式 v2.11 目录；否则使用临时真包')
    args, remaining = parser.parse_known_args()
    os.environ['V211_SIGNING_KEY'] = args.signing_key
    if args.output_dir:
        os.environ['V211_OUTPUT_DIR'] = args.output_dir
    unittest.main(argv=[sys.argv[0], *remaining])

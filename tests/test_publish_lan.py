"""隔离 LAN 发布测试：临时目录、内存合成密钥、mock PE；不触碰真实 NAS/用户文件。"""
import base64
import hashlib
import json
import multiprocessing
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'extracted'))
import publish_lan_v210 as p
import rebuild_v210 as rebuild
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, utils


def _lock_child(directory, connection):
    try:
        with p.publication_lock(directory):
            connection.send('acquired')
    except p.PublishError:
        connection.send('locked')
    finally:
        connection.close()


class PublishTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='isolated-lan-publish-')
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.directory = self.root / 'product'
        self.directory.mkdir()
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.public = base64.b64encode(self.key.public_key().public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)).decode()
        self.data = b'MZ' + b'isolated package' * 1024
        self.package = self.root / 'input.exe'
        self.package.write_bytes(self.data)
        self.manifest = self.root / 'input.json'
        self.value = self.signed()
        self.manifest.write_bytes(p.u._json_bytes(self.value))
        patch = mock.patch.object(p.u, '_read_pe_info', side_effect=self.pe_info)
        patch.start()
        self.addCleanup(patch.stop)

    def pe_info(self, path):
        version = '2.11' if '2.11' in str(path) else '2.10'
        return dict(FileVersion=version + '.2026.1013-1234',
                    ProductName=p.u.PE_PRODUCT, FileDescription=p.u.PE_PRODUCT)

    def signed(self, version='2.10', data=None, **changes):
        data = self.data if data is None else data
        value = dict(product=p.u.PRODUCT, version=version,
                     package=f'{version}/NAS-SSH-Client-v{version}.exe',
                     size=len(data), sha256=hashlib.sha256(data).hexdigest(), notes='局域网测试说明')
        value.update(changes)
        canonical = json.dumps([value[k] for k in rebuild.FIELDS], ensure_ascii=False,
                               separators=(',', ':')).encode('utf-8')
        r, s = utils.decode_dss_signature(self.key.sign(canonical, ec.ECDSA(hashes.SHA256())))
        value['sig'] = base64.b64encode(r.to_bytes(32, 'big') + s.to_bytes(32, 'big')).decode()
        return value

    def publish(self, value=None):
        if value is not None:
            self.manifest.write_bytes(p.u._json_bytes(value))
        return p.publish(self.package, self.manifest, self.directory, public_key=self.public)

    def test_signed_atomic_publish_and_readback(self):
        result = self.publish()
        self.assertTrue(result['latest_changed'])
        self.assertFalse(result['history_only'])
        self.assertEqual(Path(result['package']).read_bytes(), self.data)
        self.assertEqual(json.loads(Path(result['latest']).read_bytes()), self.value)
        self.assertEqual(json.loads((self.directory / '2.10/latest.json').read_bytes()), self.value)
        p.u.verify_package(result['package'], self.value, self.public)
        self.assertFalse(list(self.directory.rglob('*.tmp')))

    def test_legacy_incoming_manifest_rejected_before_destination_writes(self):
        legacy = self.signed(product=p.u.LEGACY_PRODUCT,
                             package='2.10/ugreen-NAS-SSH-Client-v2.10.exe')
        p.u.verify_manifest(legacy, self.public)
        with self.assertRaisesRegex(p.PublishError, '新发布'):
            self.publish(legacy)
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_obsolete_input_name_is_rejected_case_insensitively(self):
        self.package = self.package.rename(self.root / 'UGREEN-NAS-SSH-Client-v2.10.exe')
        with self.assertRaisesRegex(p.PublishError, '新发布'):
            self.publish()
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_new_publication_preserves_existing_legacy_package_and_manifest(self):
        legacy = self.signed(product=p.u.LEGACY_PRODUCT,
                             package='2.10/ugreen-NAS-SSH-Client-v2.10.exe')
        old_package = self.directory / legacy['package']
        old_package.parent.mkdir()
        old_package.write_bytes(self.data)
        old_bytes = p.u._json_bytes(legacy)
        old_manifest = old_package.parent / 'latest.json'
        old_manifest.write_bytes(old_bytes)
        (self.directory / 'latest.json').write_bytes(old_bytes)
        self.package = self.root / 'input-2.11.exe'
        self.package.write_bytes(self.data)
        incoming = self.signed(version='2.11')
        result = self.publish(incoming)
        self.assertTrue(result['latest_changed'])
        self.assertEqual(json.loads(Path(result['latest']).read_bytes()), incoming)
        self.assertEqual(old_package.read_bytes(), self.data)
        self.assertEqual(old_manifest.read_bytes(), old_bytes)
        backups = list(self.directory.glob('latest.2.10.*.bak.json'))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_bytes(), old_bytes)

    def test_private_transaction_keeps_lock_staging_and_backup_outside_public_root(self):
        private = self.root / 'private-2.11'
        private.mkdir()
        self.publish()
        newer = self.signed(version='2.11')
        self.package = self.root / 'input-2.11.exe'
        self.package.write_bytes(self.data)
        self.manifest.write_bytes(p.u._json_bytes(newer))
        replacements = []
        real_replace = os.replace
        def record(source, destination):
            replacements.append((Path(source), Path(destination)))
            return real_replace(source, destination)
        with mock.patch.object(p.os, 'replace', side_effect=record):
            result = p.publish(self.package, self.manifest, self.directory,
                               public_key=self.public, transaction_directory=private)
        self.assertTrue(result['latest_changed'])
        self.assertTrue((private / '.publish.lock').exists())
        self.assertEqual(len(list(private.glob('latest.2.10.*.bak.json'))), 1)
        self.assertFalse(list(self.directory.glob('*.bak.json')))
        self.assertTrue(all(src.parent == private for src, _ in replacements))
        self.assertEqual(replacements[-1][1], self.directory / 'latest.json')
        self.assertFalse(list(private.glob('*.tmp')))
        p.u.verify_package(result['package'], newer, self.public)

    def test_transaction_inside_public_root_or_parent_rejected_before_writes(self):
        inside = self.directory / 'private'
        inside.mkdir()
        for private in (self.directory, inside, self.root):
            with self.subTest(private=private), self.assertRaises(p.PublishError):
                p.publish(self.package, self.manifest, self.directory,
                          public_key=self.public, transaction_directory=private)
        self.assertFalse((self.directory / 'latest.json').exists())
        self.assertFalse((self.directory / '.publish.lock').exists())

    def test_idempotent_keeps_same_package_and_manifest(self):
        first = self.publish()
        package_stat = Path(first['package']).stat()
        manifest_bytes = Path(first['latest']).read_bytes()
        second = self.publish(self.signed(notes='同版不覆盖说明'))
        self.assertFalse(second['latest_changed'])
        self.assertEqual(Path(second['package']).stat().st_mtime_ns, package_stat.st_mtime_ns)
        self.assertEqual(Path(second['latest']).read_bytes(), manifest_bytes)
        self.assertFalse(list(self.directory.glob('*.bak.json')))

    def test_same_version_different_hash_rejected(self):
        first = self.publish()
        changed = b'MZdifferent package'
        self.package.write_bytes(changed)
        with self.assertRaisesRegex(p.PublishError, '同版'):
            self.publish(self.signed(data=changed))
        self.assertEqual(Path(first['package']).read_bytes(), self.data)
        self.assertEqual(json.loads(Path(first['latest']).read_bytes()), self.value)

    def test_upgrade_keeps_backup_and_history(self):
        self.publish()
        self.package = self.root / 'input-2.11.exe'
        self.package.write_bytes(self.data)
        newer = self.signed(version='2.11')
        result = self.publish(newer)
        self.assertTrue(result['latest_changed'])
        backups = list(self.directory.glob('latest.2.10.*.bak.json'))
        self.assertEqual(len(backups), 1)
        self.assertEqual(json.loads(backups[0].read_bytes()), self.value)
        self.assertTrue((self.directory / self.value['package']).exists())

    def test_higher_latest_can_fill_history_without_downgrade(self):
        self.package = self.root / 'input-2.11.exe'
        self.package.write_bytes(self.data)
        newer = self.signed(version='2.11')
        self.publish(newer)
        self.package = self.root / 'input.exe'
        result = self.publish(self.value)
        self.assertTrue(result['history_only'])
        self.assertFalse(result['latest_changed'])
        self.assertEqual(json.loads((self.directory / 'latest.json').read_bytes()), newer)
        self.assertTrue((self.directory / self.value['package']).exists())

    def test_history_conflict_even_when_latest_is_higher(self):
        self.publish()
        self.package = self.root / 'input-2.11.exe'
        self.package.write_bytes(self.data)
        self.publish(self.signed(version='2.11'))
        self.package = self.root / 'different-history.exe'
        changed = b'MZchanged history'
        self.package.write_bytes(changed)
        with self.assertRaisesRegex(p.PublishError, '同版'):
            self.publish(self.signed(data=changed))
        self.assertEqual((self.directory / self.value['package']).read_bytes(), self.data)

    def test_unsigned_tampered_wrong_key_and_product_rejected(self):
        unsigned = dict(self.value)
        unsigned.pop('sig')
        invalid = [unsigned, dict(self.value, notes='篡改'), dict(self.value, sig=''),
                   self.signed(product='other'), self.signed(package='../other.exe')]
        for value in invalid:
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.publish(value)
        self.manifest.write_bytes(p.u._json_bytes(self.value))
        with self.assertRaises(p.u.UpdateError):
            p.publish(self.package, self.manifest, self.directory)
        self.assertFalse((self.directory / 'latest.json').exists())

    def test_hash_size_and_wrong_pe_rejected(self):
        for value in (self.signed(size=len(self.data) - 1), self.signed(sha256='0' * 64)):
            with self.assertRaises(p.u.UpdateError):
                self.publish(value)
        for info in (dict(FileVersion='2.09.2026.1013-1234', ProductName=p.u.PE_PRODUCT,
                          FileDescription=p.u.PE_PRODUCT),
                     dict(FileVersion='2.10', ProductName='Other', FileDescription='Other')):
            with mock.patch.object(p.u, '_read_pe_info', return_value=info), self.assertRaises(p.u.UpdateError):
                self.publish(self.value)
        self.assertFalse((self.directory / 'latest.json').exists())

    def test_real_pe_check_rejects_synthetic_file(self):
        with mock.patch.object(p.u, '_read_pe_info', wraps=self.original_pe_reader):
            with self.assertRaises(p.u.UpdateError):
                self.publish()

    original_pe_reader = staticmethod(p.u._read_pe_info)

    def test_duplicate_json_rejected(self):
        self.manifest.write_bytes(b'{"sig":"x","sig":"y"}')
        with self.assertRaises(p.u.UpdateError):
            p.publish(self.package, self.manifest, self.directory, public_key=self.public)

    def test_destination_corruption_never_overwritten(self):
        result = self.publish()
        target = Path(result['package'])
        target.write_bytes(b'user changed file')
        with self.assertRaises(p.u.UpdateError):
            self.publish()
        self.assertEqual(target.read_bytes(), b'user changed file')

    def test_source_hardlink_rejected(self):
        link = self.root / 'hardlink.exe'
        os.link(self.package, link)
        with self.assertRaisesRegex(p.PublishError, '硬链接'):
            self.publish()

    def test_symlink_input_and_directory_rejected(self):
        link = self.root / 'link.exe'
        try:
            link.symlink_to(self.package)
        except OSError:
            self.skipTest('当前账户未获符号链接创建权限')
        if not link.is_symlink():
            self.skipTest('当前隔离环境未创建真实符号链接；reparse 拒绝另有 mock 覆盖')
        with self.assertRaises(p.u.UpdateError):
            p.publish(link, self.manifest, self.directory, public_key=self.public)
        directory_link = self.root / 'directory-link'
        directory_link.symlink_to(self.directory, target_is_directory=True)
        with self.assertRaises(p.u.UpdateError):
            p.publish(self.package, self.manifest, directory_link, public_key=self.public)

    def test_reparse_mock_rejected(self):
        info = mock.Mock(st_mode=0o100600, st_file_attributes=0x400)
        with mock.patch.object(Path, 'lstat', return_value=info), self.assertRaises(p.u.UpdateError):
            self.publish()

    def test_parent_traversal_path_rejected(self):
        with self.assertRaises(p.PublishError):
            p.publish(self.root / 'product/../input.exe', self.manifest,
                      self.directory, public_key=self.public)

    def test_history_manifest_must_match_directory(self):
        version_dir = self.directory / '2.10'
        version_dir.mkdir()
        (version_dir / 'latest.json').write_bytes(p.u._json_bytes(self.signed(version='2.11')))
        with self.assertRaisesRegex(p.PublishError, '历史清单'):
            self.publish()
        self.assertFalse((self.directory / 'latest.json').exists())

    def test_network_boundaries(self):
        for value in ('https://example.com/upload', '//8.8.8.8/share', '//server/share',
                      '//100.64.0.1/share', '//?/C:/product', '//./C:/product'):
            with self.subTest(value=value), self.assertRaises(p.PublishError):
                p.validate_directory(value)
        self.assertEqual(p.validate_directory(self.directory), self.directory)

    def test_lock_cross_process_and_release(self):
        context = multiprocessing.get_context('spawn')
        with p.publication_lock(self.directory):
            receiving, sending = context.Pipe(duplex=False)
            process = context.Process(target=_lock_child, args=(str(self.directory), sending))
            process.start()
            sending.close()
            self.assertTrue(receiving.poll(10), '子进程未返回锁结果')
            self.assertEqual(receiving.recv(), 'locked')
            process.join(10)
            self.assertEqual(process.exitcode, 0)
            receiving.close()
            with self.assertRaises(p.PublishError):
                self.publish()
        self.publish()
        self.assertTrue((self.directory / '.publish.lock').exists())

    def test_copy_failure_keeps_old_latest_and_cleans_partial(self):
        self.publish()
        old = (self.directory / 'latest.json').read_bytes()
        self.package = self.root / 'input-2.11.exe'
        self.package.write_bytes(self.data)
        with mock.patch.object(p.shutil, 'copyfileobj', side_effect=OSError('模拟写盘错误')):
            with self.assertRaises(OSError):
                self.publish(self.signed(version='2.11'))
        self.assertEqual((self.directory / 'latest.json').read_bytes(), old)
        self.assertFalse(list(self.directory.rglob('*.tmp')))
        self.assertFalse((self.directory / '2.11/NAS-SSH-Client-v2.11.exe').exists())

    def test_readback_failure_does_not_publish(self):
        original = p.u.verify_package
        def verify(path, manifest, public_key):
            if Path(path).name.startswith('.package.'):
                Path(path).write_bytes(b'corrupt temporary package')
            return original(path, manifest, public_key)
        with mock.patch.object(p.u, 'verify_package', side_effect=verify), self.assertRaises(p.u.UpdateError):
            self.publish()
        self.assertFalse((self.directory / 'latest.json').exists())
        self.assertFalse((self.directory / self.value['package']).exists())
        self.assertFalse(list(self.directory.rglob('*.tmp')))

    def test_latest_replace_failure_retains_old_and_recovers(self):
        self.publish()
        old = (self.directory / 'latest.json').read_bytes()
        self.package = self.root / 'input-2.11.exe'
        self.package.write_bytes(self.data)
        original = p.os.replace
        def replace(source, target):
            if Path(target) == self.directory / 'latest.json':
                raise OSError('模拟清单就位失败')
            return original(source, target)
        newer = self.signed(version='2.11')
        with mock.patch.object(p.os, 'replace', side_effect=replace), self.assertRaises(OSError):
            self.publish(newer)
        self.assertEqual((self.directory / 'latest.json').read_bytes(), old)
        self.assertTrue((self.directory / newer['package']).exists())
        self.assertFalse(list(self.directory.rglob('*.tmp')))
        self.assertTrue(self.publish(newer)['latest_changed'])

    def test_cli_no_test_key_argument(self):
        with self.assertRaises(SystemExit) as error:
            p.main(['--package', str(self.package), '--manifest', str(self.manifest),
                    '--directory', str(self.directory), '--public-key', self.public])
        self.assertEqual(error.exception.code, 2)


class RebuildTests(unittest.TestCase):
    def test_pyz_addition_keeps_original_compressed_bytes(self):
        import importlib.util
        import marshal
        import struct
        import zlib
        old_code = compile('value = 1', 'old.py', 'exec')
        old_blob = zlib.compress(marshal.dumps(old_code), 9)
        raw = b'PYZ\0' + importlib.util.MAGIC_NUMBER + b'\0' * 9 + old_blob
        archive = mock.Mock(toc={'old': (0, 17, len(old_blob))})
        updater_code = compile('value = 2', 'updater.py', 'exec')
        result = rebuild._rebuild_pyz(raw, archive, {}, {'updater': (0, updater_code)})
        toc_offset = struct.unpack('!i', result[8:12])[0]
        toc = dict(marshal.loads(result[toc_offset:]))
        self.assertEqual(set(toc), {'old', 'updater'})
        kind, offset, length = toc['old']
        self.assertEqual(result[offset:offset + length], old_blob)
        kind, offset, length = toc['updater']
        self.assertEqual(marshal.loads(zlib.decompress(result[offset:offset + length])), updater_code)

    def test_main_missing_helper_arguments_refused(self):
        code = compile('value = 1', 'main.py', 'exec')
        with self.assertRaisesRegex(rebuild.RebuildError, '助手/健康参数'):
            rebuild._verify_new(code, code, mock.Mock(), mock.Mock())

    def test_invalid_pe_not_accepted_as_equal_length_patch(self):
        import datetime
        old = '2.09.2026.106-1737'
        bootloader = b'MZfixed numeric' + old.encode('utf-16-le') + b'rest'
        # 不再用任意字节模拟 PE；真实跨日期资源及数值版本验收见 test_rebuild_v210。
        with self.assertRaises(Exception):
            rebuild._version_patch(bootloader, old, datetime.datetime(2026, 10, 13, 12, 34))

    def test_wrong_base_version_rejected(self):
        with self.assertRaises(rebuild.RebuildError):
            rebuild._version_patch(b'x', '2.08.2026.106-1737')

    def test_sign_key_must_match_and_p1363(self):
        key = ec.generate_private_key(ec.SECP256R1())
        public = base64.b64encode(key.public_key().public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)).decode()
        with tempfile.TemporaryDirectory(prefix='isolated-sign-') as directory:
            path = Path(directory) / 'test-only.pem'
            path.write_bytes(key.private_bytes(serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
            manifest = dict(product=p.u.PRODUCT, version='2.10',
                            package='2.10/NAS-SSH-Client-v2.10.exe', size=1,
                            sha256='0' * 64, notes='中文说明')
            with self.assertRaises(rebuild.RebuildError):
                rebuild._sign(manifest, path, p.u)
            with mock.patch.object(p.u, 'PUBLIC_KEY', public):
                signed = rebuild._sign(manifest, path, p.u)
                p.u.verify_manifest(signed, public)
            self.assertEqual(len(base64.b64decode(signed['sig'])), 64)


if __name__ == '__main__':
    unittest.main()

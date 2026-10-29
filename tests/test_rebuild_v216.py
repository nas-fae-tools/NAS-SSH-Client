"""真实 v2.15.1 归档到 v2.16；临时密钥，不读取生产私钥，不运行 EXE。"""
import base64
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'extracted'))
import rebuild_v216 as v
import rebuild_v2151 as previous
import release_key


class Rebuild216Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        value = os.environ.get('V2151_TEST_BASE')
        if not value or not Path(value).is_file():
            if os.environ.get('SSH_CLIENT_REQUIRE_BASE') == '1':
                raise AssertionError('必须提供正式 v2.15.1 基底 V2151_TEST_BASE')
            raise unittest.SkipTest('需要正式 v2.15.1 基底 V2151_TEST_BASE')
        cls.base = Path(value)

    def test_signed_build_preserves_archive_and_verifies_manifest(self):
        helper = previous._helpers()
        updater = helper._load_updater()
        verify_manifest = updater.verify_manifest
        key = ec.generate_private_key(ec.SECP256R1())
        public = base64.b64encode(key.public_key().public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)).decode()
        original_load = v._load
        def load(name, path):
            if name == '_v216_archive_helpers':
                result = original_load(name, path)
                result._helpers = lambda: helper
                return result
            if name == '_v216_release_key':
                return SimpleNamespace(resolve_signing_key=lambda path:
                    release_key.resolve_signing_key(path, public_key=public))
            return original_load(name, path)
        def git(args, **kwargs):
            return 'a' * 40 if args[1] == 'rev-parse' else ''
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            pem = root / 'test.pem'
            pem.write_bytes(key.private_bytes(serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
            output = root / v.PACKAGE_NAME
            with mock.patch.object(v, '_load', side_effect=load), \
                 mock.patch.object(helper, '_load_updater', return_value=updater), \
                 mock.patch.object(updater, 'PUBLIC_KEY', public), \
                 mock.patch.object(updater, 'verify_manifest', side_effect=lambda value, public_key=None:
                     verify_manifest(value, public)), \
                 mock.patch.object(v.subprocess, 'check_output', side_effect=git):
                v.build(self.base, output, signing_key=pem)
                signed = updater.verify_manifest(json.loads((root / 'latest.json').read_bytes()))
                updater.verify_package(output, signed)
            report = json.loads(output.with_suffix('.build.json').read_bytes())
            self.assertEqual(signed['version'], '2.16')
            self.assertEqual(report['untouched_compressed_entries'], 325)
            self.assertTrue(report['pyz_byte_identical'])
            self.assertTrue(report['pe_protected_fields_unchanged'])
            self.assertTrue(report['signed_manifest'])
            self.assertFalse(report['source_dirty'])
            self.assertEqual(report['source_commit'], 'a' * 40)
            self.assertEqual(report['replaced'], [v.CSS_ENTRY])

    def test_wrong_base_fails_without_creating_artifacts(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            base = root / 'wrong.exe'
            base.write_bytes(b'MZwrong')
            with self.assertRaisesRegex(ValueError, 'SHA256'):
                v.build(base, root / v.PACKAGE_NAME)
            self.assertFalse((root / v.PACKAGE_NAME).exists())
            self.assertFalse((root / 'latest.json').exists())

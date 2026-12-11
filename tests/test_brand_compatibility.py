"""Rename compatibility uses isolated data, fixture signatures and no real GUI."""
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

import test_updater as fixtures
from test_updater import DATA, PUBLIC, signed, u
import archive_defaults as defaults
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
import utils
import test_release_key as key_fixtures
from test_release_key import release_key


class ManifestBrandTests(unittest.TestCase):
    def test_signed_old_and_new_products_require_their_own_package_prefix(self):
        for product, prefix in ((u.PRODUCT, ''), (u.LEGACY_PRODUCT, 'ugreen-')):
            value = signed(product=product, package=f'2.10/{prefix}NAS-SSH-Client-v2.10.exe')
            self.assertEqual(u.verify_manifest(value, PUBLIC), value)
            other = '' if prefix else 'ugreen-'
            with self.assertRaises(u.UpdateError):
                u.verify_manifest(signed(product=product, package=f'2.10/{other}NAS-SSH-Client-v2.10.exe'), PUBLIC)


class HandoffBrandTests(unittest.TestCase):
    setUp = fixtures.HandoffTests.setUp
    tearDown = fixtures.HandoffTests.tearDown
    info = fixtures.HandoffTests.info

    def legacy_job(self):
        self.helper = self.helper.rename(self.work / 'ugreen-NAS-SSH-Updater.exe')
        self.job.update(product=u.LEGACY_PRODUCT, helper=str(self.helper),
                        manifest=signed(product=u.LEGACY_PRODUCT,
                                        package='2.10/ugreen-NAS-SSH-Client-v2.10.exe'))
        u._write_json(self.job_path, self.job)

    def test_old_handoff_validates_and_new_exe_writes_health(self):
        self.legacy_job()
        self.assertEqual(u._validate_job(self.job_path, runtime=False), self.job)
        self.target.write_bytes(DATA)
        with mock.patch.object(sys, 'frozen', True, create=True), mock.patch.object(sys, 'executable', str(self.target)):
            u.write_health(self.job['health'], self.job['token'], '2.10.2026.106-1737')
        self.assertTrue(u._marker(self.job['health'], self.job['token'], '2.10'))

    def test_compact_historical_pe_version_can_handoff_without_allowing_downgrade(self):
        self.legacy_job()
        self.job.update(old_version='2.12.20261015-1014', manifest=signed(version='2.38',
            product=u.LEGACY_PRODUCT, package='2.38/ugreen-NAS-SSH-Client-v2.38.exe'))
        u._write_json(self.job_path, self.job)
        self.assertEqual(u._validate_job(self.job_path, runtime=False)['old_version'], '2.12.20261015-1014')
        for old in ('2.38.20261211-1234', '2.39.20261211-1234', '2.12.20260229-1234'):
            self.job['old_version'] = old
            u._write_json(self.job_path, self.job)
            with self.subTest(old=old), self.assertRaises(u.UpdateError):
                u._validate_job(self.job_path, runtime=False)

    def test_product_and_helper_name_cannot_be_crossed(self):
        self.legacy_job()
        self.job['product'] = u.PRODUCT
        u._write_json(self.job_path, self.job)
        with self.assertRaises(u.UpdateError):
            u._validate_job(self.job_path, runtime=False)
        self.job['product'] = u.LEGACY_PRODUCT
        self.helper = self.helper.rename(self.work / 'NAS-SSH-Updater.exe')
        self.job['helper'] = str(self.helper)
        u._write_json(self.job_path, self.job)
        with self.assertRaises(u.UpdateError):
            u._validate_job(self.job_path, runtime=False)


class DataDirectoryBrandTests(unittest.TestCase):
    def test_new_install_and_legacy_install_keep_separate_existing_contents(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, APPDATA=tmp):
            root = Path(tmp)
            legacy = root / 'UGREEN/NAS-SSH-Client'
            legacy.mkdir(parents=True)
            file = legacy / 'settings.json'
            file.write_text('legacy fixture')
            self.assertEqual(utils.app_data_dir(), legacy)
            self.assertFalse((root / 'NAS-SSH-Client').exists())
            new = root / 'NAS-SSH-Client'
            new.mkdir()
            self.assertEqual(utils.app_data_dir(), new)
            self.assertEqual(file.read_text(), 'legacy fixture')

    def test_fresh_install_uses_new_name(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, APPDATA=tmp):
            self.assertEqual(utils.app_data_dir(), Path(tmp) / 'NAS-SSH-Client')
            self.assertFalse((Path(tmp) / 'UGREEN').exists())

    def test_home_fallback_retains_old_state(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ), mock.patch.object(Path, 'home', return_value=Path(tmp)):
            os.environ.pop('APPDATA', None)
            legacy = Path(tmp) / '.ugreen/nas-ssh-client'
            legacy.mkdir(parents=True)
            self.assertEqual(utils.app_data_dir(), legacy)


class DefaultsBrandTests(unittest.TestCase):
    def test_legacy_ciphertext_still_decrypts_but_wrong_aad_is_rejected(self):
        import asyncssh
        key = AESGCM.generate_key(bit_length=256)
        host_key = asyncssh.generate_private_key('ssh-ed25519')
        config = dict(host='192.0.2.5', port=22, username='fixture', password='fixture-only',
                      path='/fixture', host_key=host_key.export_public_key().decode(),
                      fingerprint=host_key.get_fingerprint(), enabled=True)
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / 'config.key').write_bytes(key)
            for aad in (defaults.AAD, defaults.LEGACY_AAD):
                nonce = os.urandom(12)
                (directory / 'config.enc').write_bytes(nonce + AESGCM(key).encrypt(nonce, json.dumps(config).encode(), aad))
                self.assertEqual(defaults.load(directory), config)
            nonce = os.urandom(12)
            (directory / 'config.enc').write_bytes(nonce + AESGCM(key).encrypt(nonce, b'{}', b'wrong-product'))
            with self.assertRaisesRegex(ValueError, '无法读取'):
                defaults.load(directory)


class SigningKeyBrandTests(unittest.TestCase):
    setUp = key_fixtures.ReleaseKeyTests.setUp
    resolve = key_fixtures.ReleaseKeyTests.resolve

    def test_legacy_environment_and_fixed_location_are_read_only_fallbacks(self):
        with mock.patch.dict(os.environ):
            os.environ.pop(release_key.LEGACY_ENV_NAME, None)
            legacy = self.home / release_key.LEGACY_KEY_LOCATION
            legacy.parent.mkdir(parents=True)
            legacy.write_bytes(self.pem)
            self.fixed.unlink()
            self.assertEqual(self.resolve(), legacy.resolve())
            self.assertFalse(self.fixed.exists())
            os.environ[release_key.LEGACY_ENV_NAME] = str(self.env_key)
            self.assertEqual(self.resolve(), self.env_key.resolve())
            os.environ[release_key.ENV_NAME] = str(self.explicit)
            self.assertEqual(self.resolve(), self.explicit.resolve())


class RemoteRegistryBrandTests(unittest.TestCase):
    def test_existing_workers_keep_their_registry_and_new_tasks_use_new_log_name(self):
        spec = importlib.util.spec_from_file_location('brand_task_agent', Path(__file__).resolve().parents[1] / 'source/remote/background_jobs.py')
        agent = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(agent)
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(agent.Path, 'home', return_value=Path(tmp)):
            legacy = Path(tmp) / '.local/state/ugreen-nas-ssh/jobs'
            legacy.mkdir(parents=True)
            self.assertEqual(agent.root_directory(), legacy)
            self.assertEqual(agent.default_log({'id': 'a' * 32}), '/tmp/nas-ssh-task-' + 'a' * 32 + '.log')
            self.assertFalse((Path(tmp) / '.local/state/nas-ssh-client').exists())


if __name__ == '__main__':
    unittest.main()

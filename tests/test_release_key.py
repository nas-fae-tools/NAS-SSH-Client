"""仅使用临时 fixture；不读取、创建或修改生产私钥。"""
import base64
import contextlib
import hashlib
import importlib.util
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('release_key', ROOT / 'extracted/release_key.py')
release_key = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(release_key)


class ReleaseKeyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.key = ec.derive_private_key(1, ec.SECP256R1())
        self.spki = self.key.public_key().public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
        self.public = base64.b64encode(self.spki).decode('ascii')
        self.pem = self.key.private_bytes(serialization.Encoding.PEM,
                                          serialization.PrivateFormat.PKCS8,
                                          serialization.NoEncryption())
        self.fixed = self.home / release_key.KEY_LOCATION
        self.fixed.parent.mkdir(parents=True)
        self.fixed.write_bytes(self.pem)
        self.explicit = self.home / 'explicit.pem'
        self.explicit.write_bytes(self.pem)
        self.env_key = self.home / 'env.pem'
        self.env_key.write_bytes(self.pem)
        self.addCleanup(mock.patch.stopall)
        mock.patch.object(release_key.Path, 'home', return_value=self.home).start()
        mock.patch.dict(os.environ).start()
        os.environ.pop(release_key.ENV_NAME, None)
        os.environ.pop(release_key.LEGACY_ENV_NAME, None)

    def resolve(self, explicit=None):
        return release_key.resolve_signing_key(explicit, public_key=self.public)

    def capture_cli(self, args):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            result = release_key.main(args)
        return result, stdout.getvalue(), stderr.getvalue()

    def assert_no_private_output(self, output):
        self.assertNotIn('PRIVATE KEY', output)
        for line in self.pem.decode().splitlines()[1:-1]:
            self.assertNotIn(line, output)

    def test_explicit_precedes_environment_and_fixed(self):
        os.environ[release_key.ENV_NAME] = str(self.env_key)
        self.assertEqual(self.resolve(self.explicit), self.explicit.resolve())

    def test_environment_precedes_fixed(self):
        os.environ[release_key.ENV_NAME] = str(self.env_key)
        self.assertEqual(self.resolve(), self.env_key.resolve())

    def test_fixed_home_path_and_matching_fixture(self):
        self.assertEqual(self.resolve(), self.fixed.resolve())

    def test_relative_explicit_becomes_absolute(self):
        # runner 工作区和 TEMP 可能不在同盘；在 fixture 目录内验证真实相对路径。
        previous = Path.cwd()
        try:
            os.chdir(self.home)
            self.assertEqual(self.resolve('explicit.pem'), self.explicit.resolve())
        finally:
            os.chdir(previous)

    def test_selected_missing_path_never_falls_back(self):
        missing = self.home / 'missing.pem'
        os.environ[release_key.ENV_NAME] = str(self.env_key)
        with self.assertRaisesRegex(release_key.SigningKeyError, 'NAS_SSH_SIGNING_KEY'):
            self.resolve(missing)
        os.environ[release_key.ENV_NAME] = str(missing)
        with self.assertRaisesRegex(release_key.SigningKeyError, '停止发布'):
            self.resolve()
        self.assertFalse(missing.exists())

    def test_missing_fixed_explains_configuration_without_creating_key(self):
        self.fixed.unlink()
        with self.assertRaisesRegex(release_key.SigningKeyError, '勿重新生成'):
            self.resolve()
        self.assertFalse(self.fixed.exists())

    def test_empty_explicit_or_environment_is_not_fallback(self):
        with self.assertRaisesRegex(release_key.SigningKeyError, '路径无效'):
            self.resolve('')
        os.environ[release_key.ENV_NAME] = ''
        with self.assertRaisesRegex(release_key.SigningKeyError, '路径无效'):
            self.resolve()

    def test_wrong_key_does_not_fall_back_to_matching_fixed(self):
        other = ec.derive_private_key(2, ec.SECP256R1())
        self.explicit.write_bytes(other.private_bytes(serialization.Encoding.PEM,
                                  serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        with self.assertRaisesRegex(release_key.SigningKeyError, '不匹配'):
            self.resolve(self.explicit)

    def test_wrong_curve_and_rsa_rejected(self):
        keys = (ec.derive_private_key(1, ec.SECP384R1()),
                rsa.generate_private_key(public_exponent=65537, key_size=2048))
        for key in keys:
            with self.subTest(key_type=type(key).__name__):
                self.explicit.write_bytes(key.private_bytes(serialization.Encoding.PEM,
                                          serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
                with self.assertRaisesRegex(release_key.SigningKeyError, 'P-256'):
                    self.resolve(self.explicit)

    def test_invalid_encrypted_or_public_pem_rejected_without_details(self):
        encrypted = self.key.private_bytes(serialization.Encoding.PEM,
                                            serialization.PrivateFormat.PKCS8,
                                            serialization.BestAvailableEncryption(b'fixture-password'))
        public_pem = self.key.public_key().public_bytes(serialization.Encoding.PEM,
                                                       serialization.PublicFormat.SubjectPublicKeyInfo)
        for data in (b'invalid-secret-fixture', encrypted, public_pem):
            self.explicit.write_bytes(data)
            with self.assertRaises(release_key.SigningKeyError) as error:
                self.resolve(self.explicit)
            self.assertIsNone(error.exception.__cause__)
            self.assert_no_private_output(str(error.exception))
            self.assertNotIn('invalid-secret-fixture', str(error.exception))

    def test_loader_uses_updater_not_main(self):
        original = release_key.importlib.util.spec_from_file_location
        with mock.patch.object(release_key.importlib.util, 'spec_from_file_location',
                               wraps=original) as loader:
            public = release_key._load_public_key()
        self.assertEqual(loader.call_count, 1)
        self.assertEqual(loader.call_args.args[1], ROOT / 'source/updater.py')
        self.assertEqual(len(base64.b64decode(public, validate=True)), 91)

    def test_loader_failure_hides_exception_details(self):
        with mock.patch.object(release_key.importlib.util, 'spec_from_file_location',
                               side_effect=RuntimeError(self.pem.decode())):
            with self.assertRaises(release_key.SigningKeyError) as error:
                release_key._load_public_key()
        self.assert_no_private_output(str(error.exception))
        self.assertIsNone(error.exception.__cause__)

    def test_missing_dependency_explains_installation(self):
        with mock.patch.dict(sys.modules, {'cryptography.hazmat.primitives': None}):
            with self.assertRaisesRegex(release_key.SigningKeyError, '安装'):
                self.resolve()

    def test_cli_requires_check_without_echoing_arguments(self):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            with self.assertRaises(SystemExit) as error:
                release_key.main(['--signing-key', self.pem.decode()])
        self.assertEqual(error.exception.code, 2)
        self.assert_no_private_output(stdout.getvalue() + stderr.getvalue())

    def test_default_trust_rejects_fixture(self):
        with self.assertRaisesRegex(release_key.SigningKeyError, '不匹配'):
            release_key.resolve_signing_key(self.explicit)

    def test_cli_success_only_prints_path_and_spki_fingerprint(self):
        original = self.fixed.read_bytes()
        with mock.patch.object(release_key, '_load_public_key', return_value=self.public):
            result, out, err = self.capture_cli(['--check'])
        self.assertEqual(result, 0)
        self.assertEqual(err, '')
        self.assertEqual(out.splitlines(), [f'resolved_path={self.fixed.resolve()}',
                         f'public_key_sha256={hashlib.sha256(self.spki).hexdigest()}'])
        self.assertEqual(self.fixed.read_bytes(), original)
        self.assert_no_private_output(out)

    def test_cli_failure_never_prints_key_or_underlying_exception(self):
        for exception in (ValueError(self.pem.decode()), PermissionError(self.pem.decode())):
            with mock.patch.object(release_key.Path, 'read_bytes', side_effect=exception):
                result, out, err = self.capture_cli(['--check', '--signing-key', str(self.explicit)])
            self.assertEqual(result, 1)
            self.assertEqual(out, '')
            self.assert_no_private_output(err)
        with mock.patch.object(release_key, 'resolve_signing_key', side_effect=RuntimeError(self.pem.decode())):
            result, out, err = self.capture_cli(['--check'])
        self.assertEqual(result, 1)
        self.assert_no_private_output(out + err)

    def test_cli_missing_explains_configuration(self):
        self.fixed.unlink()
        result, out, err = self.capture_cli(['--check'])
        self.assertEqual(result, 1)
        self.assertEqual(out, '')
        self.assertIn('NAS_SSH_SIGNING_KEY', err)
        self.assertIn('--signing-key', err)
        self.assertIn('停止发布', err)
        self.assertFalse(self.fixed.exists())

    def test_cli_cannot_override_production_public_key(self):
        for option in ('--public-key', '--public_key', '--public'):
            process = subprocess.run([sys.executable, '-B', str(ROOT / 'extracted/release_key.py'),
                                      '--check', '--signing-key', str(self.explicit), option,
                                      self.pem.decode()], capture_output=True, text=True, encoding='utf-8',
                                     env=dict(os.environ, PYTHONIOENCODING='utf-8'))
            self.assertEqual(process.returncode, 2)
            self.assertEqual(process.stdout, '')
            self.assert_no_private_output(process.stderr)
        environment = dict(os.environ, NAS_SSH_SIGNING_KEY=str(self.explicit), PYTHONIOENCODING='utf-8')
        process = subprocess.run([sys.executable, '-B', str(ROOT / 'extracted/release_key.py'),
                                  '--check'], env=environment, capture_output=True, text=True, encoding='utf-8')
        self.assertEqual(process.returncode, 1)
        self.assertIn('不匹配', process.stderr)
        self.assert_no_private_output(process.stdout + process.stderr)


if __name__ == '__main__':
    unittest.main()

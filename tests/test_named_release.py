"""Future release staging keeps the wire contract expected by old installations."""
import base64
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

from cryptography.hazmat.primitives import serialization

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'extracted'))
import prepare_named_release as release
import test_updater as fixture


class NamedReleaseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.exe = self.root / 'NAS-SSH-Client-v2.37.exe'
        self.exe.write_bytes(fixture.DATA)
        self.key = self.root / 'fixture.pem'
        self.key.write_bytes(fixture.KEY.private_bytes(serialization.Encoding.PEM,
                             serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        real_manifest, real_package = release.updater.verify_manifest, release.updater.verify_package
        self.patches = [
            mock.patch.object(release, 'resolve_signing_key', return_value=self.key),
            mock.patch.object(release.updater, '_read_pe_info', return_value=fixture.pe_info('2.37.2026.1208-2140')),
            mock.patch.object(release.updater, 'verify_manifest', side_effect=lambda value, public_key=None: real_manifest(value, fixture.PUBLIC)),
            mock.patch.object(release.updater, 'verify_package', side_effect=lambda path, value: real_package(path, value, fixture.PUBLIC)),
        ]
        for patch in self.patches:
            patch.start()
            self.addCleanup(patch.stop)

    def test_signed_manifest_uses_legacy_wire_identity_and_identical_new_primary(self):
        output = self.root / 'stage'
        manifest = release.prepare(self.exe, output, 'fixture notes')
        self.assertEqual(manifest['product'], release.updater.LEGACY_PRODUCT)
        self.assertEqual(manifest['package'], '2.37/ugreen-NAS-SSH-Client-v2.37.exe')
        self.assertEqual((output / '2.37/NAS-SSH-Client-v2.37.exe').read_bytes(), fixture.DATA)
        self.assertEqual((output / manifest['package']).read_bytes(), fixture.DATA)
        self.assertEqual(json.loads((output / 'latest.json').read_text(encoding='utf-8')), manifest)
        # Pin the old wire identity independently of the renamed display identity.
        self.assertEqual(manifest['product'], 'ugreen-nas-ssh-client')
        self.assertEqual(len(base64.b64decode(manifest['sig'], validate=True)), 64)
        fixture.u.verify_manifest(manifest, fixture.PUBLIC)

    def test_existing_stage_and_dev_named_inputs_are_rejected_without_overwrite(self):
        output = self.root / 'stage'
        output.mkdir()
        sentinel = output / 'user.txt'
        sentinel.write_text('preserve')
        with self.assertRaises(ValueError):
            release.prepare(self.exe, output, 'fixture')
        self.assertEqual(sentinel.read_text(), 'preserve')
        dev = self.exe.rename(self.root / 'NAS-SSH-Client-v2.37-dev-fixture.exe')
        with self.assertRaises(ValueError):
            release.prepare(dev, self.root / 'new-stage', 'fixture')
        self.assertFalse((self.root / 'new-stage').exists())

    def test_signature_failure_does_not_create_a_stage(self):
        output = self.root / 'stage'
        with mock.patch.object(release.updater, 'verify_manifest', side_effect=ValueError('fixture invalid key')):
            with self.assertRaises(ValueError):
                release.prepare(self.exe, output, 'fixture')
        self.assertFalse(output.exists())


if __name__ == '__main__':
    unittest.main()

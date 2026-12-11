"""Compatibility feeds preserve exact release bytes and every signature/transaction check."""
import json
from pathlib import Path
import unittest
from unittest import mock

import test_named_release as named_fixture
import test_publish_lan as publish_fixture
import prepare_update_compatibility as stage
import publish_lan_v210 as publisher


class CompatibilityStageTests(unittest.TestCase):
    def setUp(self):
        named_fixture.NamedReleaseTests.setUp(self)
        patch = mock.patch.object(stage, 'resolve_signing_key', return_value=self.key)
        patch.start()
        self.addCleanup(patch.stop)

    def stage(self, **kwargs):
        primary = self.root / 'primary'
        canonical = stage.release.prepare(self.exe, primary, 'canonical notes')
        output = self.root / 'compatibility'
        legacy = stage.prepare(self.exe, primary / 'latest.json', output, **kwargs)
        return primary, canonical, output, legacy

    def test_stages_only_metadata_for_identical_verified_release(self):
        primary, canonical, output, legacy = self.stage(notes='compatible notes')
        self.assertEqual(legacy['product'], stage.u.LEGACY_PRODUCT)
        self.assertEqual(legacy['package'], '2.37/ugreen-NAS-SSH-Client-v2.37.exe')
        for field in ('version', 'size', 'sha256'):
            self.assertEqual(legacy[field], canonical[field])
        self.assertEqual((output / 'canonical-latest.json').read_bytes(), (primary / 'latest.json').read_bytes())
        self.assertFalse(list(output.rglob('*.exe')))
        self.assertFalse(json.loads((output / 'compatibility-plan.json').read_bytes())['published'])
        self.assertEqual(json.loads((output / 'latest.json').read_bytes()), legacy)

    def test_invalid_release_and_wrong_key_leave_no_stage(self):
        primary = self.root / 'primary'
        stage.release.prepare(self.exe, primary, 'canonical notes')
        original = json.loads((primary / 'latest.json').read_bytes())
        (primary / 'latest.json').write_text(json.dumps(dict(original, notes='tampered')))
        with self.assertRaises(ValueError):
            stage.prepare(self.exe, primary / 'latest.json', self.root / 'compatibility')
        self.assertFalse((self.root / 'compatibility').exists())

    def test_existing_output_is_never_overwritten(self):
        primary, canonical, output, legacy = self.stage()
        before = {p.name: p.read_bytes() for p in output.iterdir()}
        with self.assertRaises(ValueError):
            stage.prepare(self.exe, primary / 'latest.json', output)
        self.assertEqual({p.name: p.read_bytes() for p in output.iterdir()}, before)


class CompatibilityPublicationTests(unittest.TestCase):
    setUp = publish_fixture.PublishTests.setUp
    pe_info = publish_fixture.PublishTests.pe_info
    signed = publish_fixture.PublishTests.signed
    publish = publish_fixture.PublishTests.publish

    def compatibility(self, canonical=None, **changes):
        canonical = self.value if canonical is None else canonical
        fields = {k: canonical[k] for k in ('version', 'size', 'sha256', 'notes')}
        fields.update(product=publisher.u.LEGACY_PRODUCT,
            package=canonical['version'] + '/ugreen-NAS-SSH-Client-v' + canonical['version'] + '.exe')
        fields.update(changes)
        value = self.signed(**fields)
        path = self.root / 'compatibility.json'
        path.write_bytes(publisher.u._json_bytes(value))
        return path, value

    def enable(self, canonical=None, **changes):
        canonical = self.value if canonical is None else canonical
        self.manifest.write_bytes(publisher.u._json_bytes(canonical))
        path, value = self.compatibility(canonical, **changes)
        return publisher.publish(self.package, self.manifest, self.directory,
            public_key=self.public, compatibility_manifest=path), value

    def test_same_version_switch_keeps_primary_history_and_bytes(self):
        first = self.publish()
        primary_bytes = Path(first['package']).read_bytes()
        archived = (self.directory / '2.10/latest.json').read_bytes()
        result, legacy = self.enable()
        self.assertTrue(result['latest_changed'])
        self.assertEqual(json.loads(Path(result['latest']).read_bytes()), legacy)
        self.assertEqual(Path(result['compatibility_package']).read_bytes(), primary_bytes)
        self.assertEqual(Path(result['package']).read_bytes(), primary_bytes)
        self.assertEqual((self.directory / '2.10/latest.json').read_bytes(), archived)
        self.assertEqual(len(list(self.directory.glob('latest.2.10.*.bak.json'))), 1)
        self.assertFalse(list(self.directory.rglob('*.tmp')))

    def test_idempotent_compatibility_does_not_overwrite_notes_or_signature(self):
        first, legacy = self.enable()
        before = Path(first['latest']).read_bytes()
        second, _ = self.enable(notes='new signed notes')
        self.assertFalse(second['latest_changed'])
        self.assertEqual(Path(second['latest']).read_bytes(), before)

    def test_invalid_pair_is_rejected_before_any_destination_writes(self):
        for changes in (dict(size=1), dict(sha256='0' * 64), dict(version='2.11',
                package='2.11/ugreen-NAS-SSH-Client-v2.11.exe'),
                dict(product=publisher.u.PRODUCT, package=self.value['package'])):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.enable(**changes)
            self.assertEqual(list(self.directory.iterdir()), [])

    def test_corrupt_alias_is_never_overwritten_and_feed_stays_original(self):
        first = self.publish()
        before = Path(first['latest']).read_bytes()
        _, legacy = self.compatibility()
        alias = self.directory / legacy['package']
        alias.write_bytes(b'MZcorrupted alias')
        with self.assertRaises(ValueError):
            self.enable()
        self.assertEqual(alias.read_bytes(), b'MZcorrupted alias')
        self.assertEqual(Path(first['latest']).read_bytes(), before)

    def test_alias_copy_failure_keeps_original_feed_and_cleans_partial(self):
        first = self.publish()
        before = Path(first['latest']).read_bytes()
        with mock.patch.object(publisher.shutil, 'copyfileobj', side_effect=OSError('disk error')):
            with self.assertRaises(OSError):
                self.enable()
        self.assertEqual(Path(first['latest']).read_bytes(), before)
        self.assertFalse(list(self.directory.rglob('*.tmp')))

    def test_feed_commit_failure_can_retry_without_replacing_release(self):
        first = self.publish()
        before = Path(first['latest']).read_bytes()
        original = publisher.os.replace
        def replace(source, target):
            if Path(target) == self.directory / 'latest.json':
                raise OSError('commit failed')
            return original(source, target)
        with mock.patch.object(publisher.os, 'replace', side_effect=replace), self.assertRaises(OSError):
            self.enable()
        self.assertEqual(Path(first['latest']).read_bytes(), before)
        result, legacy = self.enable()
        self.assertEqual(json.loads(Path(result['latest']).read_bytes()), legacy)

    def test_future_release_cannot_silently_disable_enabled_compatibility(self):
        first, legacy = self.enable()
        self.package = self.root / 'input-2.11.exe'
        self.package.write_bytes(self.data)
        with self.assertRaisesRegex(publisher.PublishError, '历史兼容'):
            self.publish(self.signed(version='2.11'))
        self.assertEqual(json.loads(Path(first['latest']).read_bytes()), legacy)

    def test_future_release_switches_directly_to_matching_legacy_feed(self):
        self.enable()
        self.package = self.root / 'input-2.11.exe'
        self.package.write_bytes(self.data)
        writes = []
        original = publisher._atomic_bytes
        def record(path, data, staging=None):
            if Path(path) == self.directory / 'latest.json':
                writes.append(json.loads(data))
            return original(path, data, staging)
        canonical = self.signed(version='2.11')
        with mock.patch.object(publisher, '_atomic_bytes', side_effect=record):
            result, legacy = self.enable(canonical)
        self.assertEqual(writes, [legacy])
        self.assertEqual(json.loads((self.directory / '2.11/latest.json').read_bytes()), canonical)
        self.assertEqual(Path(result['compatibility_package']).read_bytes(), self.data)

    def test_older_compatibility_metadata_cannot_downgrade_latest(self):
        self.package = self.root / 'input-2.11.exe'
        self.package.write_bytes(self.data)
        first, legacy = self.enable(self.signed(version='2.11'))
        self.package = self.root / 'input.exe'
        second, _ = self.enable()
        self.assertTrue(second['history_only'])
        self.assertFalse(second['latest_changed'])
        self.assertEqual(json.loads(Path(first['latest']).read_bytes()), legacy)

    def test_cli_passes_the_explicit_compatibility_option(self):
        with mock.patch.object(publisher, 'publish', return_value=dict(
                history_only=False, latest_changed=True, package='fixture.exe')) as publish:
            publisher.main(['--package', str(self.package), '--manifest', str(self.manifest),
                '--directory', str(self.directory), '--compatibility-manifest', 'compatibility.json'])
        self.assertEqual(publish.call_args.kwargs['compatibility_manifest'], 'compatibility.json')


if __name__ == '__main__':
    unittest.main()

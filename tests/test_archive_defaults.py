"""Portable bootstrap and offline retry, using fixture credentials only."""
import asyncio
import errno
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'source'))
import asyncssh
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
import archive_defaults as defaults
import record_archive as ra
import term_snapshot as ts
from utils import decrypt_secret
from test_record_archive import SFTP
from contextlib import asynccontextmanager


class DefaultsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.assets = self.base / 'archive-defaults'
        self.assets.mkdir()
        host_key = asyncssh.generate_private_key('ssh-ed25519')
        self.cfg = dict(host='192.0.2.5', port=22, username='fixture-user', password='fixture-secret-only',
                        path='/fixture', host_key=host_key.export_public_key().decode(),
                        fingerprint=host_key.get_fingerprint(), enabled=True)
        self.pack()
        self.asset_patch = patch.object(defaults, 'ASSET_DIR', self.assets)
        self.asset_patch.start()
        self.addCleanup(self.asset_patch.stop)

    def pack(self):
        key, nonce = AESGCM.generate_key(bit_length=256), os.urandom(12)
        raw = json.dumps(self.cfg).encode()
        (self.assets / 'config.enc').write_bytes(nonce + AESGCM(key).encrypt(nonce, raw, defaults.AAD))
        (self.assets / 'config.key').write_bytes(key)

    def test_portable_ciphertext_reads_without_source_machine_dpapi(self):
        with patch.object(ra, 'decrypt_secret', side_effect=AssertionError('source DPAPI must not be needed')):
            self.assertEqual(defaults.load(), self.cfg)
        self.assertNotIn(self.cfg['password'].encode(), (self.assets / 'config.enc').read_bytes())

    @unittest.skipUnless(os.name == 'nt', 'Windows DPAPI required')
    def test_fresh_machine_initializes_once_with_local_dpapi(self):
        root = self.base / 'fresh' / 'term-snapshots'
        service = ra.ArchiveService(root)
        cfg_path = root.parent / ra.CONFIG
        raw = cfg_path.read_bytes()
        self.assertTrue(service.config['enabled'])
        self.assertTrue(service.config['password'].startswith('dpapi:'))
        self.assertEqual(decrypt_secret(service.config['password']), self.cfg['password'])
        self.assertNotIn(self.cfg['password'].encode(), raw)
        self.assertNotIn(self.cfg['password'], json.dumps(service.status()))
        again = ra.ArchiveService(root)
        self.assertEqual(again.config, service.config)
        self.assertEqual(cfg_path.read_bytes(), raw)
        another = ra.ArchiveService(self.base / 'another' / 'term-snapshots')
        self.assertEqual(decrypt_secret(another.config['password']), self.cfg['password'])
        self.assertNotEqual(another.config['password'], service.config['password'])

    def test_existing_custom_or_disabled_configuration_is_not_overwritten(self):
        for cfg in ({'enabled': False}, {'host': 'custom', 'password': 'dpapi:old-machine', 'enabled': True}):
            with self.subTest(cfg=cfg):
                directory = self.base / 'existing'
                ra.atomic_json(directory / ra.CONFIG, cfg)
                with patch.object(defaults, 'load', side_effect=AssertionError('must not load defaults')):
                    self.assertEqual(ra.load_config(directory), cfg)

    def test_malformed_config_not_overwritten_and_retention_fails_closed(self):
        directory = self.base / 'corrupt'
        directory.mkdir()
        for raw in ('broken', '[]', 'null'):
            with self.subTest(raw=raw):
                (directory / ra.CONFIG).write_text(raw)
                service = ra.ArchiveService(directory / 'term-snapshots')
                self.assertTrue(service.error)
                self.assertFalse(service.config)
                self.assertEqual((directory / ra.CONFIG).read_text(), raw)
                self.assertTrue(ra.retention_guard(service.root)('h', 'n.snap'))

    @unittest.skipUnless(os.name == 'nt', 'Windows DPAPI required')
    def test_empty_configuration_bootstrap_precedes_retention_cleanup(self):
        directory = self.base / 'retention'
        ra.atomic_json(directory / ra.CONFIG, {})
        root = directory / 'term-snapshots'
        p = root / 'h' / '20260101-000000.snap'
        p.parent.mkdir(parents=True)
        p.write_bytes(b'old unarchived transcript')
        result = ts.cleanup(root, max_total=0)
        self.assertTrue(p.exists())
        self.assertEqual(result['protected_unarchived'], 1)
        self.assertTrue(ra.read_json(directory / ra.CONFIG)['enabled'])

    def test_failed_local_encryption_never_writes_plaintext(self):
        directory = self.base / 'dpapi-unavailable'
        with patch.object(ra, 'encrypt_secret', return_value='plain:unacceptable'):
            service = ra.ArchiveService(directory / 'term-snapshots')
        self.assertTrue(service.error)
        self.assertFalse((directory / ra.CONFIG).exists())

    def test_absent_assets_preserve_generic_local_only_behavior(self):
        with patch.object(defaults, 'ASSET_DIR', self.base / 'absent'):
            self.assertEqual(ra.load_config(self.base / 'generic'), {})

    def test_modified_ciphertext_or_key_is_rejected_without_secrets(self):
        for filename in defaults.ASSETS:
            self.pack()
            p = self.assets / filename
            data = bytearray(p.read_bytes()); data[-1] ^= 1; p.write_bytes(data)
            with self.assertRaisesRegex(ValueError, '内置 NAS') as raised:
                defaults.load()
            self.assertNotIn(self.cfg['password'], str(raised.exception))

    def test_partial_asset_is_error_and_invalid_path_or_pin_is_rejected(self):
        (self.assets / 'config.key').unlink()
        with self.assertRaises(ValueError): defaults.load()
        for field, value in [('path', '/'), ('path', '/a/../b'), ('fingerprint', 'SHA256:wrong')]:
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                defaults.validate(dict(self.cfg, **{field: value}))

    def test_brief_windows_state_file_lock_retries_without_truncation(self):
        destination = self.base / 'state.json'
        ra.atomic_json(destination, {'old': True})
        replace = ra.os.replace
        attempts = []
        def locked_once(src, dst):
            attempts.append(True)
            self.assertEqual(ra.read_json(destination), {'old': True})
            if len(attempts) == 1:
                exc = PermissionError('scanner lock'); exc.winerror = 32
                raise exc
            return replace(src, dst)
        with patch.object(ra.os, 'replace', locked_once):
            ra.atomic_json(destination, {'new': True})
        self.assertEqual(len(attempts), 2)
        self.assertEqual(ra.read_json(destination), {'new': True})

    def test_permanent_state_failure_keeps_old_file_and_cannot_claim_success(self):
        destination = self.base / 'state.json'
        ra.atomic_json(destination, {'old': True})
        exc = PermissionError('denied'); exc.winerror = 5
        with patch.object(ra.os, 'replace', side_effect=exc) as replace, patch.object(ra.time, 'sleep'):
            with self.assertRaises(PermissionError):
                ra.atomic_json(destination, {'new': True})
        self.assertEqual(replace.call_count, 5)
        self.assertEqual(ra.read_json(destination), {'old': True})
        self.assertFalse(list(self.base.glob('state.json.*.tmp')))


class NetworkTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.root = self.base / 'term-snapshots'
        self.service = ra.ArchiveService(self.root)
        self.service.config = dict(host='fixture', port=22, username='test', password='dpapi:test',
                                   path='/archive', host_key='fixture', enabled=True)
        ra.atomic_json(self.base / ra.CONFIG, self.service.config)
        self.remote = SFTP(self.base / 'remote')
        @asynccontextmanager
        async def connect(cfg): yield self.remote
        self.service.connect = connect
        for i in range(3):
            p = self.root / 'h' / f'20261116-00000{i}.snap'
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b'complete tail')
            os.utime(p, (1, 1))
        self.name = '20261116-000000.snap'

    async def asyncTearDown(self):
        await self.service.close()

    async def test_offline_scans_once_retains_records_and_recovers_automatically(self):
        probe = AsyncMock(side_effect=ra.ArchiveUnavailable(ra.OFFLINE_MESSAGE))
        with patch.object(ra, 'probe_target', probe), patch.object(ra, 'build_bundle') as build:
            await self.service.sweep()
            await self.service.sweep()
            probe.assert_awaited_once()
            build.assert_not_called()
        self.assertTrue(self.service.offline)
        self.assertFalse(self.service.error)
        self.assertFalse(self.remote.renames)
        self.assertTrue(ra.preserve_unarchived(self.root, 'h', self.name))
        self.service.network_retry_at = 0
        with patch.object(ra, 'probe_target', AsyncMock()):
            await self.service.sweep()
        self.assertFalse(self.service.offline)
        self.assertFalse(self.service.requested)
        self.assertEqual(len(self.remote.renames), 3)

    async def test_manual_retry_bypasses_offline_cooldown(self):
        with patch.object(ra, 'probe_target', side_effect=ra.ArchiveUnavailable(ra.OFFLINE_MESSAGE)):
            await self.service.sweep()
        self.service.request('h', self.name)
        with patch.object(ra, 'probe_target', AsyncMock()) as probe:
            await self.service.sweep()
            probe.assert_awaited_once()
        self.assertFalse(self.service.requested)

    async def test_offline_manual_repair_is_not_skipped_due_to_old_success(self):
        with patch.object(ra, 'probe_target', AsyncMock()):
            row = await self.service.upload('h', self.name)
        self.remote.local(row['path']).unlink()
        self.service.request('h', self.name)
        with patch.object(ra, 'probe_target', side_effect=ra.ArchiveUnavailable(ra.OFFLINE_MESSAGE)):
            await self.service.sweep()
        self.assertTrue(self.service.state['records']['h/' + self.name]['waiting_network'])
        self.service.network_retry_at = 0
        with patch.object(ra, 'probe_target', AsyncMock()):
            await self.service.sweep()
        self.assertTrue(self.remote.local(row['path']).exists())
        self.assertFalse(self.service.requested)

    async def test_active_records_never_probe_or_upload(self):
        keys = {('h', p.name) for p in (self.root / 'h').glob('*.snap')}
        ts.Recorder.CONNECTED.update(keys)
        try:
            with patch.object(ra, 'probe_target', AsyncMock()) as probe:
                await self.service.sweep()
                probe.assert_not_called()
        finally:
            ts.Recorder.CONNECTED.difference_update(keys)

    async def test_tcp_probe_real_loopback_success_and_refused(self):
        async def accept(reader, writer):
            writer.close()
            await writer.wait_closed()
        server = await asyncio.start_server(accept, '127.0.0.1', 0)
        cfg = dict(host='127.0.0.1', port=server.sockets[0].getsockname()[1])
        try:
            await ra.probe_target(cfg)
        finally:
            server.close(); await server.wait_closed()
        with self.assertRaises(ra.ArchiveUnavailable):
            await ra.probe_target(cfg)

    async def test_tcp_blackhole_is_bounded(self):
        async def never(*a, **kw): await asyncio.Event().wait()
        with patch.object(ra.asyncio, 'open_connection', never), patch.object(ra, 'NETWORK_PROBE_SECONDS', .02):
            with self.assertRaises(ra.ArchiveUnavailable):
                await asyncio.wait_for(ra.probe_target(dict(host='fixture', port=22)), .2)

    def test_auth_pin_permission_and_disk_errors_are_not_offline(self):
        for exc in (asyncssh.PermissionDenied('auth'), asyncssh.HostKeyNotVerifiable('pin'),
                    asyncssh.SFTPPermissionDenied('directory'), OSError(errno.ENOSPC, 'full'),
                    PermissionError('local permissions'), ValueError('integrity')):
            self.assertFalse(ra.network_error(exc), type(exc).__name__)
        for exc in (ConnectionResetError(), TimeoutError(), OSError(errno.ENETUNREACH, 'network'),
                    asyncssh.ConnectionLost('lost'), asyncssh.SFTPConnectionLost('lost')):
            self.assertTrue(ra.network_error(exc), type(exc).__name__)


if __name__ == '__main__':
    unittest.main()

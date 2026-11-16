"""Recording archive regressions: real bundles, isolated SFTP and lifecycle races."""
import asyncio
from contextlib import asynccontextmanager
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'source'))
import asyncssh
import record_archive as ra
import term_snapshot as ts


class RemoteFile:
    def __init__(self, parent, path, mode):
        self.parent, self.path, self.mode = parent, path, mode
        self.stream = parent.local(path).open(mode)
    async def __aenter__(self): return self
    async def __aexit__(self, *_): self.stream.close()
    async def write(self, data):
        if self.parent.full: raise OSError('No space left on device')
        self.stream.write(data)
        if self.parent.disconnect: raise ConnectionError('fixture disconnected')
    async def read(self, n=-1):
        data = self.stream.read(n)
        if data and self.parent.corrupt: data = b'X' + data[1:]
        if data and self.parent.on_read: self.parent.on_read()
        return data


class SFTP:
    def __init__(self, root):
        self.root = root; self.corrupt = self.disconnect = self.full = False
        self.on_read = None; self.renames = []
    def local(self, path): return self.root / path.lstrip('/')
    def open(self, path, mode): return RemoteFile(self, path, mode)
    async def makedirs(self, path, exist_ok=False): self.local(path).mkdir(parents=True, exist_ok=exist_ok)
    async def stat(self, path):
        st = self.local(path).stat()
        return SimpleNamespace(type=2 if self.local(path).is_dir() else 1, permissions=st.st_mode)
    async def posix_rename(self, a, b):
        os.replace(self.local(a), self.local(b)); self.renames.append((a,b))
    async def rename(self, a, b):
        if self.local(b).exists():
            raise asyncssh.SFTPFileAlreadyExists('exists')
        self.local(a).rename(self.local(b)); self.renames.append((a,b))
    async def remove(self, p):
        if self.disconnect: raise ConnectionError('fixture disconnected')
        try: self.local(p).unlink()
        except FileNotFoundError: raise asyncssh.SFTPNoSuchFile('not found')


class ArchiveTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name); self.root = self.base / 'term-snapshots'
        self.service = ra.ArchiveService(self.root)
        self.remote = SFTP(self.base / 'remote')
        self.cfg = {'host':'fixture', 'port':22, 'username':'archive', 'password':'dpapi:fixture',
                    'path':'/archive', 'host_key':'fixture-key', 'enabled':True}
        self.service.config = self.cfg
        ra.atomic_json(self.base / ra.CONFIG, self.cfg)
        @asynccontextmanager
        async def connect(cfg): yield self.remote
        self.service.connect = connect
        self.decrypt = patch.object(ra, 'decrypt_secret', lambda s: 'test-only-secret')
        self.decrypt.start()
        self.probe = patch.object(ra, 'probe_target', new_callable=AsyncMock)
        self.probe.start()
        self.addCleanup(self.probe.stop)
        self.host, self.name = '中文-NAS-12345678', '20261116-141234-123abcd.snap'
        self.path = self.root / self.host / self.name
        self.path.parent.mkdir(parents=True)
        self.raw = '终端记录\n\x1b[31mERROR\x1b[0m\n[SSH 连接中断]\n'.encode()
        self.path.write_bytes(self.raw)
        os.utime(self.path, (time.time()-20, time.time()-20))

    async def asyncTearDown(self):
        self.decrypt.stop()
        ts.Recorder.ACTIVE.discard((self.host,self.name))
        ts.Recorder.PINNED.discard((self.host,self.name))
        await self.service.close()
        self.tmp.cleanup()

    async def test_complete_bundle_identity_date_text_hash(self):
        row = await self.service.upload(self.host, self.name)
        self.assertIn('/2026/11/20261116-141234_中文-NAS_', row['path'])
        with zipfile.ZipFile(self.remote.local(row['path'])) as z:
            meta = json.loads(z.read('record.json'))
            stem = meta['filename_stem']
            self.assertEqual(z.read(stem+'.snap'), self.raw)
            self.assertEqual(z.read(stem+'.txt'), ts.to_text(self.raw).encode())
            self.assertEqual(meta['raw_sha256'], hashlib.sha256(self.raw).hexdigest())
            self.assertEqual(meta['record_id'], row['record_id'])
            self.assertIn('captured_at', meta)
            self.assertTrue(meta['complete_through_disconnect'])
        self.assertFalse(list(self.remote.root.rglob('*.part')))
        self.assertFalse(ra.preserve_unarchived(self.root,self.host,self.name))

    def set_sn(self, *sns):
        self.path.with_suffix('.meta.json').write_text(json.dumps({'device_sns': sns}), 'utf-8')

    async def test_sn_names_keep_text_and_raw_unchanged(self):
        self.set_sn('E60112J618107624')
        row = await self.service.upload(self.host, self.name)
        self.assertTrue(row['path'].endswith('_中文-NAS_E60112J618107624.zip'))
        with zipfile.ZipFile(self.remote.local(row['path'])) as z:
            meta = json.loads(z.read('record.json'))
            self.assertNotIn('device_sns', meta)
            self.assertNotIn('sn', meta)
            self.assertEqual(z.read(meta['filename_stem'] + '.txt'), ts.to_text(self.raw).encode())
            self.assertEqual(z.read(meta['filename_stem'] + '.snap'), self.raw)

    async def test_empty_connection_name_omits_label_and_preserves_explicit_names(self):
        for label, expected in [('', '20261116-141234_SERIAL001'),
                                ('   ', '20261116-141234_SERIAL001'),
                                ('NAS 备份', '20261116-141234_NAS_备份_SERIAL001'),
                                ('192.0.2.22', '20261116-141234_192.0.2.22_SERIAL001')]:
            with self.subTest(label=label):
                self.path.with_suffix('.meta.json').write_text(json.dumps({'label':label, 'device_sns':['SERIAL001']}), 'utf-8')
                row = await self.service.upload(self.host, self.name)
                self.assertTrue(row['path'].endswith('/' + expected + '.zip'))
                _, identity = self.service._identity(self.host, self.name, self.path, ra.signature(self.path, True))
                self.assertEqual(identity['filename_stem'] + '.txt', expected + '.txt')
                with zipfile.ZipFile(self.remote.local(row['path'])) as z:
                    self.assertEqual(z.read(expected + '.snap'), self.raw)
                segment = ts.list_all(self.root)['hosts'][0]['segs'][0]
                self.assertEqual(segment['label'], label.strip())


    async def test_late_sn_rearchives_and_retires_only_verified_previous_copy(self):
        old = dict(await self.service.upload(self.host, self.name))
        self.set_sn('SERIAL001')
        self.assertTrue(ra.preserve_unarchived(self.root, self.host, self.name))
        await self.service.sweep()
        row = self.service.state['records'][self.host + '/' + self.name]
        self.assertTrue(row['path'].endswith('_SERIAL001.zip'))
        self.assertEqual(row['record_id'], old['record_id'])
        self.assertFalse(self.remote.local(old['path']).exists())
        self.assertEqual(len(list(self.remote.root.rglob('*.zip'))), 1)
        await self.service.sweep()
        self.assertEqual(len(self.remote.renames), 2)

    async def test_late_sn_preserves_user_modified_old_archive(self):
        old = dict(await self.service.upload(self.host, self.name))
        self.remote.local(old['path']).write_bytes(b'user modified archive')
        self.set_sn('SERIAL001')
        await self.service.upload(self.host, self.name)
        self.assertEqual(self.remote.local(old['path']).read_bytes(), b'user modified archive')

    async def test_same_second_same_sn_different_records_never_overwrite(self):
        self.set_sn('SERIAL001')
        first = dict(await self.service.upload(self.host, self.name))
        other = self.path.with_name('20261116-141234-123ffff.snap')
        other.write_bytes(b'another connection')
        other.with_suffix('.meta.json').write_text(self.path.with_suffix('.meta.json').read_text())
        second = await self.service.upload(self.host, other.name)
        self.assertTrue(second['path'].endswith('_SERIAL001(2).zip'))
        self.assertNotEqual(second['record_id'], first['record_id'])
        self.assertEqual(hashlib.sha256(self.remote.local(first['path']).read_bytes()).hexdigest(), first['sha256'])
        other.write_bytes(b'another connection updated')
        again = await self.service.upload(self.host, other.name)
        self.assertEqual(again['path'], second['path'])
        self.assertEqual(len(list(self.remote.root.rglob('*.zip'))), 2)

    async def test_sn_change_during_upload_does_not_publish_stale_name(self):
        self.set_sn('SERIAL001')
        self.remote.on_read = lambda: self.set_sn('SERIAL002')
        with self.assertRaisesRegex(ValueError, '重新连接'):
            await self.service.upload(self.host, self.name)
        self.assertFalse(list(self.remote.root.rglob('*.zip')))

    async def test_unknown_and_multiple_sns_do_not_claim_one_device(self):
        self.set_sn('../unsafe', '<script>', 'unknown', '')
        row = await self.service.upload(self.host, self.name)
        self.assertTrue(row['path'].endswith('_' + row['record_id'] + '.zip'))
        self.set_sn('SN001', 'SN002')
        row = await self.service.upload(self.host, self.name)
        self.assertTrue(row['path'].endswith('_多设备_' + row['record_id'] + '.zip'))

    async def test_retry_after_publication_reuses_name(self):
        self.set_sn('SERIAL001')
        rename = self.remote.rename
        async def lose_reply(a, b):
            await rename(a, b)
            raise ConnectionError('connection lost after rename')
        self.remote.rename = lose_reply
        with self.assertRaises(ConnectionError):
            await self.service.upload(self.host, self.name)
        self.remote.rename = rename
        self.service.request(self.host, self.name)
        row = await self.service.upload(self.host, self.name)
        self.assertTrue(row['path'].endswith('_SERIAL001.zip'))
        self.assertEqual(len(list(self.remote.root.rglob('*.zip'))), 1)

    async def test_live_record_rejected(self):
        ts.Recorder.ACTIVE.add((self.host,self.name))
        with self.assertRaisesRegex(ValueError, '重新连接'):
            await self.service.upload(self.host,self.name)
        with self.assertRaisesRegex(ValueError, '正在记录'):
            self.service.request(self.host,self.name)
        await self.service.sweep()
        self.assertFalse(self.remote.renames)

    async def test_paused_checkpoint_not_session_end(self):
        ts.Recorder.PINNED.add((self.host,self.name))
        row = await self.service.upload(self.host,self.name)
        self.assertFalse(row['signature'][2])
        self.assertEqual(row['state'], '截至本次断开的完整备份')
        ts.Recorder.PINNED.discard((self.host,self.name))
        await self.service.sweep()
        self.assertEqual(len(self.remote.renames),2)

    async def test_reconnect_during_transfer_preserves_old_backup(self):
        row = await self.service.upload(self.host,self.name)
        old = self.remote.local(row['path']).read_bytes()
        self.path.write_bytes(self.raw+b'new content')
        self.remote.on_read = lambda: ts.Recorder.ACTIVE.add((self.host,self.name))
        with self.assertRaisesRegex(ValueError,'重新连接'):
            await self.service.upload(self.host,self.name)
        self.assertEqual(self.remote.local(row['path']).read_bytes(),old)
        self.assertFalse(list(self.remote.root.rglob('*.part')))

    async def test_reconnect_after_capture_before_transfer(self):
        original=ra.build_bundle
        def capture(*args):
            digest=original(*args)
            ts.Recorder.ACTIVE.add((self.host,self.name))
            return digest
        with patch.object(ra,'build_bundle',capture):
            with self.assertRaisesRegex(ValueError,'续写'):
                await self.service.upload(self.host,self.name)
        self.assertFalse(self.remote.renames)

    async def test_corrupt_upload_never_replaces_old(self):
        row=await self.service.upload(self.host,self.name)
        old=self.remote.local(row['path']).read_bytes()
        self.path.write_bytes(self.raw+b'new')
        self.remote.corrupt=True
        with self.assertRaisesRegex(ValueError,'校验不一致'):
            await self.service.upload(self.host,self.name)
        self.assertEqual(self.remote.local(row['path']).read_bytes(),old)
        self.assertTrue(ra.preserve_unarchived(self.root,self.host,self.name))

    async def test_disk_full_retains_local_and_retries(self):
        self.remote.full=True
        await self.service.sweep()
        row=self.service.state['records'][self.host+'/'+self.name]
        self.assertIn('space',row['error'])
        self.assertGreater(row['next_retry'],time.time())
        self.assertTrue(self.path.exists())
        self.remote.full=False
        self.service.request(self.host,self.name)
        await self.service.sweep()
        self.assertFalse(self.service.state['records'][self.host+'/'+self.name]['error'])

    async def test_disconnect_partial_never_published(self):
        self.remote.disconnect=True
        with self.assertRaises(ConnectionError): await self.service.upload(self.host,self.name)
        self.assertFalse(self.remote.renames)
        self.assertTrue(self.path.exists())

    async def test_duplicate_skipped_and_id_stable_across_restart(self):
        row=await self.service.upload(self.host,self.name)
        await self.service.sweep()
        self.service.request(self.host,self.name)
        await self.service.sweep()
        self.assertEqual(len(self.remote.renames),2)
        restarted=ra.ArchiveService(self.root)
        self.assertEqual(restarted.state['client_id'],self.service.state['client_id'])
        self.assertEqual(restarted.state['records'][self.host+'/'+self.name]['record_id'],row['record_id'])

    async def test_updated_same_record_replaces_same_file(self):
        a=await self.service.upload(self.host,self.name)
        self.path.write_bytes(self.raw+b'second connection\n')
        b=await self.service.upload(self.host,self.name)
        self.assertEqual(a['path'],b['path'])
        self.assertEqual(a['record_id'],b['record_id'])
        self.assertNotEqual(a['sha256'],b['sha256'])
        self.assertEqual(len(list(self.remote.root.rglob('*.zip'))),1)

    async def test_two_clients_and_two_sessions_do_not_collide(self):
        rid=ra.record_id(self.service.state['client_id'],self.host,self.name)
        self.assertNotEqual(rid,ra.record_id('other-client',self.host,self.name))
        self.assertNotEqual(rid,ra.record_id(self.service.state['client_id'],self.host+'a',self.name))

    async def test_cleanup_protects_unbacked_and_target_changes(self):
        result=ts.cleanup(self.root,keep_days=1,max_total=0)
        self.assertEqual(result['protected_unarchived'],1)
        self.assertTrue(self.path.exists())
        await self.service.upload(self.host,self.name)
        cfg=dict(self.cfg,path='/other')
        ra.atomic_json(self.base/ra.CONFIG,cfg)
        self.assertTrue(ra.preserve_unarchived(self.root,self.host,self.name))
        ra.atomic_json(self.base/ra.CONFIG,self.cfg)
        result=ts.cleanup(self.root,keep_days=1,max_total=0)
        self.assertEqual(result['removed'],1)

    async def test_cleanup_corrupt_state_fails_closed(self):
        (self.base/ra.STATE).write_text('invalid')
        self.assertTrue(ra.preserve_unarchived(self.root,self.host,self.name))

    async def test_auto_disabled_and_manual_work(self):
        self.service.config['enabled']=False
        await self.service.sweep()
        self.assertFalse(self.remote.renames)
        self.service.request(self.host,self.name)
        await self.service.sweep()
        self.assertEqual(len(self.remote.renames),1)

    async def test_debounce_then_record_closed(self):
        os.utime(self.path,None)
        await self.service.sweep()
        self.assertFalse(self.remote.renames)
        os.utime(self.path,(time.time()-10,time.time()-10))
        await self.service.sweep()
        self.assertEqual(len(self.remote.renames),1)

    async def test_date_based_on_record_start_not_last_write(self):
        _, rel, _=ra.archive_name(self.host,'20251231-235959-123abcd.snap','id',time.time())
        self.assertTrue(rel.startswith('2025/12/'))

    async def test_path_traversal_rejected(self):
        for h,n in [('../secret',self.name),(self.host,'../secret.snap'),(self.host,'..'),('',self.name)]:
            with self.assertRaises(ValueError): ra.record_path(self.root,h,n)

    async def test_configuration_validation_and_no_password_echo(self):
        for path in ['/','../secret','/archive/../secret','/archive\nwrong']:
            with self.assertRaises(ValueError): self.service._validate_config(dict(path=path))
        self.assertNotIn('password',self.service.public_config())
        self.assertNotIn('host_key',self.service.public_config())
        with patch.object(ra,'encrypt_secret',lambda p:'plain:not-safe'):
            with self.assertRaisesRegex(ValueError,'加密不可用'):
                self.service._validate_config({'password':'new'})

    async def test_host_or_account_change_requires_new_credentials(self):
        for body in [{'host':'other'},{'username':'another'},{'port':2222}]:
            with self.assertRaisesRegex(ValueError,'重新输入'):
                self.service._validate_config(body)

    async def test_concurrent_uploads_serialized(self):
        await asyncio.gather(self.service.upload(self.host,self.name),self.service.upload(self.host,self.name))
        self.assertFalse(self.service.busy)
        self.assertEqual(len(list(self.remote.root.rglob('*.zip'))),1)

    async def test_manual_failure_persists_queue_across_restart(self):
        self.service.config['enabled']=False
        ra.atomic_json(self.base/ra.CONFIG,self.service.config)
        self.remote.disconnect=True
        self.service.request(self.host,self.name)
        await self.service.sweep()
        restarted=ra.ArchiveService(self.root)
        self.assertIn((self.host,self.name),restarted.requested)
        self.assertTrue(restarted.state['records'][self.host+'/'+self.name]['waiting_network'])
        self.assertTrue(ra.preserve_unarchived(self.root,self.host,self.name))

    async def test_manual_upload_repairs_removed_remote_copy(self):
        row=await self.service.upload(self.host,self.name)
        self.remote.local(row['path']).unlink()
        self.service.request(self.host,self.name)
        await self.service.sweep()
        self.assertTrue(self.remote.local(row['path']).exists())

    async def test_retry_removes_only_its_recorded_partial(self):
        self.remote.disconnect=True
        with self.assertRaises(ConnectionError): await self.service.upload(self.host,self.name)
        partials=list(self.remote.root.rglob('*.part'))
        self.assertEqual(len(partials),1)
        unrelated=partials[0].parent/'user-owned.part';unrelated.write_bytes(b'keep')
        self.remote.disconnect=False
        self.service.request(self.host, self.name)
        await self.service.upload(self.host,self.name)
        self.assertFalse(partials[0].exists())
        self.assertEqual(unrelated.read_bytes(),b'keep')
        self.assertFalse(self.service.state['records'][self.host+'/'+self.name]['partials'])

    async def test_closed_writer_tail_is_in_archive(self):
        recording=ts.SessionRecording(self.root,'f'*32,'tail-test')
        await recording.acquire()
        rec=recording.begin('test@fixture:22')
        rec.write(b'first output\n')
        recording.begin_cleanup()
        rec.write(b'LAST_UNFLUSHED_OUTPUT\n')
        recording.finish()
        recording.release()
        self.assertNotIn(rec.key,ts.Recorder.CONNECTED)
        row=await self.service.upload(*rec.key)
        with zipfile.ZipFile(self.remote.local(row['path'])) as z:
            meta=json.loads(z.read('record.json'))
            self.assertIn(b'LAST_UNFLUSHED_OUTPUT',z.read(meta['filename_stem']+'.snap'))
            self.assertEqual(meta['session_id'],'f'*32)
            self.assertTrue(meta['session_finished'])

    async def test_crashed_record_marked_incomplete_not_finished(self):
        self.path.with_suffix('.meta.json').write_text(json.dumps({'recording_state':'active'}))
        row=await self.service.upload(self.host,self.name)
        with zipfile.ZipFile(self.remote.local(row['path'])) as z:
            meta=json.loads(z.read('record.json'))
            self.assertTrue(meta['interrupted'])
            self.assertFalse(meta['complete_through_disconnect'])
            self.assertFalse(meta['session_finished'])

    async def test_size_guard_does_not_upload_while_connected(self):
        ts.Recorder.CONNECTED.add((self.host,self.name))
        try:
            await self.service.sweep()
            self.assertFalse(self.remote.renames)
        finally:
            ts.Recorder.CONNECTED.discard((self.host,self.name))

    async def test_corrupt_config_disables_archive_without_breaking_startup(self):
        (self.base/ra.CONFIG).write_text('broken')
        service=ra.ArchiveService(self.root)
        self.assertIn('损坏',service.error)
        await service.sweep()
        self.assertFalse(service.busy)


class TestSSH(asyncssh.SSHServer):
    def begin_auth(self, username): return True
    def password_auth_supported(self): return True
    def validate_password(self, username, password): return username=='tester' and password=='fixture-only'


class RealSFTPTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_authentication_host_pin_bundle_and_replacement(self):
        with tempfile.TemporaryDirectory() as tmp:
            base=Path(tmp); remote=base/'remote'; (remote/'archive').mkdir(parents=True)
            key=asyncssh.generate_private_key('ssh-rsa')
            listener=await asyncssh.create_server(TestSSH,'127.0.0.1',0,server_host_keys=[key],
                sftp_factory=lambda chan:asyncssh.SFTPServer(chan,chroot=str(remote)))
            try:
                root=base/'local'/'term-snapshots'; p=root/'nas-12345678'/'20261116-140000.snap'
                p.parent.mkdir(parents=True); p.write_bytes(b'complete transcript\n')
                service=ra.ArchiveService(root)
                with patch.object(ra,'encrypt_secret',lambda p:'dpapi:fixture'),patch.object(ra,'decrypt_secret',lambda p:'fixture-only'):
                    cfg=await service.configure({'host':'127.0.0.1','port':listener.get_port(),'username':'tester',
                        'password':'fixture-only','path':'/archive','enabled':True})
                    self.assertEqual(cfg['fingerprint'],key.get_fingerprint())
                    row=await service.upload(p.parent.name,p.name)
                    self.assertTrue((remote/row['path'].lstrip('/')).exists())
                    p.write_bytes(b'complete transcript\nnext connection\n')
                    next_row=await service.upload(p.parent.name,p.name)
                    self.assertEqual(row['path'],next_row['path'])
                    self.assertNotEqual(row['sha256'],next_row['sha256'])
                    p.with_suffix('.meta.json').write_text(json.dumps({'device_sns':['SERIAL001']}))
                    sn_row = await service.upload(p.parent.name, p.name)
                    self.assertTrue(sn_row['path'].endswith('_SERIAL001.zip'))
                    self.assertFalse((remote/row['path'].lstrip('/')).exists())
                    other = p.with_name('20261116-140000-001abcd.snap')
                    other.write_bytes(b'other recording')
                    other.with_suffix('.meta.json').write_text(p.with_suffix('.meta.json').read_text())
                    collision = await service.upload(other.parent.name, other.name)
                    self.assertTrue(collision['path'].endswith('_SERIAL001(2).zip'))
                    service.config['host_key']=asyncssh.generate_private_key('ssh-rsa').export_public_key().decode()
                    with self.assertRaises(asyncssh.HostKeyNotVerifiable):
                        await service.upload(p.parent.name,p.name)
                    self.assertFalse(service.offline)
                    service.config['host_key'] = key.export_public_key().decode()
                    service.config['username'] = 'wrong-user'
                    with self.assertRaises(asyncssh.PermissionDenied):
                        await service.upload(p.parent.name,p.name)
                    self.assertFalse(service.offline)
                self.assertFalse(list(remote.rglob('*.part')))
                self.assertFalse(list(remote.rglob('.nssh-write-test-*')))
            finally:
                listener.close(); await listener.wait_closed()


if __name__=='__main__': unittest.main()

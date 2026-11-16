"""Private SFTP recording archive. Disconnect boundaries, persistent retry, no shell/root.

The raw file is captured only after its writer closes. A reconnect invalidates the
attempt before publication; a published paused record is explicitly a checkpoint,
never a claim that the lifetime of its session has ended.
"""
import asyncio
from contextlib import asynccontextmanager
from datetime import datetime
import errno
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import tempfile
import time
import uuid
import zipfile

import asyncssh
import archive_defaults
import term_snapshot as ts
from utils import encrypt_secret, decrypt_secret

CONFIG = 'record-archive.json'
STATE = 'record-archive-state.json'
SETTLE_SECONDS = 5
BLOCK = 256 * 1024
NETWORK_PROBE_SECONDS = 1.5
NETWORK_RETRY_SECONDS = 15
OFFLINE_MESSAGE = 'NAS 连接暂时不可用，记录已保存在本地，恢复连接后自动补传。'


class ArchiveUnavailable(ConnectionError):
    """A transport outage permits local-only exit, unlike authentication failures."""


def network_error(exc):
    return (isinstance(exc, (ConnectionError, TimeoutError, asyncssh.ConnectionLost,
                             asyncssh.SFTPConnectionLost, asyncssh.SFTPNoConnection))
            or isinstance(exc, OSError) and exc.errno in {
                errno.ENETUNREACH, errno.EHOSTUNREACH, errno.ETIMEDOUT,
                errno.ENETDOWN, errno.EHOSTDOWN, errno.EADDRNOTAVAIL})


async def probe_target(cfg):
    """Check the actual SSH port; ICMP may be blocked even inside the LAN."""
    writer = None
    try:
        async with asyncio.timeout(NETWORK_PROBE_SECONDS):
            _, writer = await asyncio.open_connection(cfg['host'], cfg['port'])
    except OSError:
        # This scope only opens a socket, never reads/writes local files.
        raise ArchiveUnavailable(OFFLINE_MESSAGE) from None
    finally:
        if writer is not None:
            writer.close()
            try:
                await asyncio.wait_for(writer.wait_closed(), .5)
            except (OSError, TimeoutError):
                pass


def atomic_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
    try:
        with tmp.open('x', encoding='utf-8') as f:
            json.dump(value, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        for attempt in range(5):
            try:
                os.replace(tmp, path)
                break
            except PermissionError as exc:
                # Windows scanners can briefly hold the destination open. Keep the
                # old complete state until replace succeeds; never truncate it.
                if getattr(exc, 'winerror', None) not in (5, 32, 33) or attempt == 4:
                    raise
                time.sleep(.02 * (attempt + 1))
    finally:
        tmp.unlink(missing_ok=True)


def read_json(path):
    try:
        value = Path(path).read_text('utf-8')
        result = json.loads(value)
        if not isinstance(result, dict):
            raise ValueError('JSON 文件必须为对象')
        return result
    except FileNotFoundError:
        return {}


def load_config(directory):
    path = Path(directory) / CONFIG
    cfg = read_json(path)
    if cfg:  # Explicit pause/custom settings always take priority, including on upgrade.
        return cfg
    cfg = archive_defaults.load()
    if cfg:
        secret = encrypt_secret(cfg['password'])
        if not secret.startswith('dpapi:') or decrypt_secret(secret) != cfg['password']:
            raise ValueError('Windows 凭据加密不可用，未保存内置归档配置')
        cfg['password'] = secret
        atomic_json(path, cfg)
    return cfg


def target_id(config):
    value = [config.get(k) for k in ('host', 'port', 'username', 'path', 'host_key')]
    return hashlib.sha256(json.dumps(value, ensure_ascii=False).encode()).hexdigest()


def signature(path, final):
    st = path.stat()
    result = [st.st_size, st.st_mtime_ns, bool(final)]
    # Keep old records' signatures compatible; a newly learned SN needs a rename.
    if sns := ts.record_sns(path):
        result.append(sns)
    return result


def record_id(client_id, host, name):
    return hashlib.sha256((client_id + '\0' + host + '\0' + name).encode()).hexdigest()[:24]


def record_path(root, host, name):
    for part in (host, name):
        if not part or part in ('.', '..') or re.search(r'[\\/\x00-\x1f]', part):
            raise ValueError('记录名称无效')
    path = root / host / name
    if path.suffix != '.snap' or path.is_symlink() or path.parent.is_symlink():
        raise ValueError('记录路径无效')
    path.resolve().relative_to(root.resolve())
    if not path.is_file():
        raise FileNotFoundError('记录不存在')
    return path


def archive_name(host, name, rid, mtime, sns=(), *, label=None):
    match = re.match(r'^(\d{8})-(\d{6})(?:-[\da-f]+)?$', Path(name).stem)
    if match:
        started = datetime.strptime(''.join(match.groups()), '%Y%m%d%H%M%S')
    else:
        started = datetime.fromtimestamp(mtime)
    if label is None:
        label = re.sub(r'-[0-9a-f]{8}$', '', host)
    label = re.sub(r'[^\w.\-\u3400-\u9fff]', '_', label.strip())[:40]
    # One card can be edited to connect to another physical device. Do not
    # mislabel such a combined recording as belonging to just one of them.
    suffix = sns[0] if len(sns) == 1 else '多设备_' + rid if sns else rid
    stem = '_'.join(part for part in (started.strftime('%Y%m%d-%H%M%S'), label, suffix) if part)
    return started, f'{started:%Y}/{started:%m}/{stem}.zip', stem


def preserve_unarchived(root, host, name):
    """Called by local retention before deletion, including immediately on startup."""
    return retention_guard(root)(host, name)


def retention_guard(root):
    try:
        cfg = load_config(root.parent)
        state = read_json(root.parent / STATE)
        manual = {tuple(k) for k in state.get('manual_queue', []) if isinstance(k, list) and len(k) == 2}
        if not cfg.get('enabled'):
            return lambda h, n: (h, n) in manual
        target = target_id(cfg)
        def keep(host, name):
            row = state.get('records', {}).get(host + '/' + name, {})
            return not (row.get('target') == target and
                        row.get('signature') == signature(root / host / name, True))
        return keep
    except Exception:
        # A corrupt/temporarily inaccessible archive state must not cause data loss.
        return lambda h, n: True


def build_bundle(path, zip_path, identity, expected):
    """Runs in a worker thread. No live file handles or network operations."""
    if signature(path, expected[2]) != expected:
        raise ValueError('记录发生变化，等待下次断开后备份')
    # MAX_SEG_BYTES bounds a recording; reject externally substituted oversized files.
    if expected[0] > ts.MAX_SEG_BYTES + BLOCK:
        raise ValueError('记录超出单条大小上限，请手动导出')
    raw = path.read_bytes()
    if len(raw) != expected[0] or signature(path, expected[2]) != expected:
        raise ValueError('记录发生变化，等待下次断开后备份')
    text = ts.to_text(raw).encode('utf-8')
    meta = dict(identity, raw_size=len(raw), text_size=len(text),
                raw_sha256=hashlib.sha256(raw).hexdigest(),
                text_sha256=hashlib.sha256(text).hexdigest())
    stem = identity['filename_stem']
    with zipfile.ZipFile(zip_path, 'w', zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        z.writestr(stem + '.snap', raw)
        z.writestr(stem + '.txt', text)
        z.writestr('record.json', json.dumps(meta, ensure_ascii=False, indent=2))
    with Path(zip_path).open('rb') as f:
        digest = hashlib.file_digest(f, 'sha256').hexdigest()
    return digest


class ArchiveService:
    def __init__(self, root):
        self.root = Path(root)
        self.directory = self.root.parent
        startup_error = ''
        try:
            self.config = load_config(self.directory)
            self.state = read_json(self.directory / STATE)
        except (OSError, ValueError):
            self.config = {}
            self.state = {}
            startup_error = '备份配置或状态文件损坏，自动备份已停止；请重新测试并保存配置。'
        if not self.state.get('client_id'):
            self.state = {'client_id': uuid.uuid4().hex, 'records': {}}
            if not startup_error:
                atomic_json(self.directory / STATE, self.state)
        self.state.setdefault('records', {})
        self.lock = asyncio.Lock()
        self.wake = asyncio.Event()
        self.task = None
        self.requested = {tuple(k) for k in self.state.get('manual_queue', [])
                          if isinstance(k, list) and len(k) == 2 and all(isinstance(v, str) for v in k)}
        self.forced = set()
        self.busy = None
        self.error = startup_error
        self.startup_error = startup_error
        self.closed = False
        self.configuring = False
        self.shutdown_mode = False
        self.offline = ''
        self.network_target = None
        self.network_retry_at = 0
        self.network_checked_at = 0

    def public_config(self):
        return {**{k: self.config.get(k, '') for k in ('host', 'username', 'path', 'fingerprint')},
                'port': self.config.get('port', 22), 'enabled': bool(self.config.get('enabled')),
                'password_saved': bool(self.config.get('password'))}

    def status(self):
        rows = sorted(self.state['records'].values(), key=lambda r: r.get('updated', 0), reverse=True)
        return {'config': self.public_config(), 'busy': self.busy, 'error': self.error,
                'offline': self.offline,
                'queued': len(self.requested), 'records': rows[:30],
                'backed_up': sum(bool(r.get('signature')) for r in rows),
                'failed': sum(bool(r.get('error')) for r in rows)}

    def _save_state(self):
        self.state['manual_queue'] = sorted(self.requested)
        atomic_json(self.directory / STATE, self.state)

    def _network_unavailable(self):
        self.offline = OFFLINE_MESSAGE
        self.network_retry_at = time.monotonic() + NETWORK_RETRY_SECONDS
        self.network_checked_at = 0

    async def _ensure_reachable(self, cfg):
        target = target_id(cfg)
        if target != self.network_target:
            self.network_target = target
            self.network_retry_at = self.network_checked_at = 0
            self.offline = ''
        now = time.monotonic()
        if self.offline and now < self.network_retry_at:
            raise ArchiveUnavailable(self.offline)
        if self.network_checked_at and now - self.network_checked_at < NETWORK_RETRY_SECONDS:
            return
        try:
            await probe_target(cfg)
        except ArchiveUnavailable:
            self._network_unavailable()
            raise
        self.offline = ''
        self.network_checked_at = time.monotonic()
        self.network_retry_at = 0

    def _validate_config(self, body):
        if not isinstance(body, dict):
            raise ValueError('配置必须是对象')
        cfg = dict(self.config)
        for key in ('host', 'username', 'path'):
            cfg[key] = str(body.get(key, cfg.get(key, ''))).strip()
        cfg['port'] = int(body.get('port', cfg.get('port', 22)))
        cfg['enabled'] = bool(body.get('enabled', cfg.get('enabled', False)))
        if (not cfg['host'] or len(cfg['host']) > 253 or re.search(r'[\s/\\\x00-\x1f]', cfg['host'])
                or not 1 <= cfg['port'] <= 65535 or not cfg['username']
                or re.search(r'[\x00-\x1f]', cfg['username'])):
            raise ValueError('请填写有效的 NAS 地址、端口和账号')
        p = cfg['path']
        if (not p.startswith('/') or p == '/' or '..' in PurePosixPath(p).parts
                or re.search(r'[\\\x00-\x1f]', p) or len(p) > 512):
            raise ValueError('请填写专用的 SFTP 绝对目录，不允许根目录或上级路径')
        cfg['path'] = str(PurePosixPath(p))
        password = body.get('password')
        changed_user = any(cfg.get(k) != self.config.get(k) for k in ('host', 'port', 'username'))
        if password:
            secret = encrypt_secret(str(password))
            if not secret.startswith('dpapi:'):
                raise ValueError('Windows 凭据加密不可用，未保存密码')
            cfg['password'] = secret
        elif changed_user:
            raise ValueError('变更 NAS 或账号后请重新输入密码')
        if not cfg.get('password') or not decrypt_secret(cfg['password']):
            raise ValueError('请填写密码；已有凭据不可解密时需要重新输入')
        if any(cfg.get(k) != self.config.get(k) for k in ('host', 'port')):
            cfg.pop('host_key', None)
            cfg.pop('fingerprint', None)
        return cfg

    @asynccontextmanager
    async def connect(self, cfg):
        key = asyncssh.import_public_key(cfg['host_key'])
        password = decrypt_secret(cfg['password'])
        if not password:
            raise ValueError('本机无法解密已保存的 NAS 密码，请在备份设置中重新输入。')
        async with asyncssh.connect(cfg['host'], port=cfg['port'], username=cfg['username'],
                password=password, client_keys=[], agent_path=None,
                known_hosts=([key], [], []), connect_timeout=3, login_timeout=8,
                keepalive_interval=3, keepalive_count_max=2) as conn:
            async with conn.start_sftp_client() as sftp:
                yield sftp

    async def configure(self, body):
        if self.lock.locked() or self.configuring:
            raise ValueError('备份或连接测试正在进行，请稍后再保存配置')
        self.configuring = True
        try:
            cfg = self._validate_config(body)
            if not cfg.get('host_key'):
                key = await asyncio.wait_for(asyncssh.get_server_host_key(cfg['host'], port=cfg['port']), 12)
                if key is None:
                    raise ValueError('未取得服务器主机密钥')
                cfg['host_key'] = key.export_public_key().decode('ascii')
                cfg['fingerprint'] = key.get_fingerprint()
            async with asyncio.timeout(40):
                async with self.connect(cfg) as sftp:
                    st = await sftp.stat(cfg['path'])
                    if not stat.S_ISDIR(st.permissions or 0) and st.type != 2:
                        raise ValueError('目标不是目录')
                    token = '.nssh-write-test-' + uuid.uuid4().hex
                    a, b = cfg['path'] + '/' + token + '.part', cfg['path'] + '/' + token
                    try:
                        async with sftp.open(a, 'xb') as f:
                            await f.write(b'NAS SSH archive write test\n')
                        async with sftp.open(b, 'xb') as f:
                            await f.write(b'old')
                        await sftp.posix_rename(a, b)
                        async with sftp.open(b, 'rb') as f:
                            if await f.read() != b'NAS SSH archive write test\n':
                                raise ValueError('目标目录读回校验失败')
                    finally:
                        for p in (a, b):
                            try:
                                await sftp.remove(p)
                            except asyncssh.SFTPNoSuchFile:
                                pass
            atomic_json(self.directory / CONFIG, cfg)
            self.config = cfg
            self.offline = ''
            self.network_retry_at = self.network_checked_at = 0
            for row in self.state['records'].values():
                row['next_retry'] = 0
            self._save_state()
            self.error = ''
            self.startup_error = ''
            self.wake.set()
            return self.public_config()
        finally:
            self.configuring = False

    async def disable(self):
        # Serialised with publication: once this returns, no upload remains in flight.
        if self.configuring:
            raise ValueError('连接测试正在进行，请稍后暂停')
        async with self.lock:
            self.config = dict(self.config, enabled=False)
            atomic_json(self.directory / CONFIG, self.config)
            self.requested.clear()
            self.forced.clear()
            self.offline = ''
            self.network_retry_at = self.network_checked_at = 0
            self._save_state()
        return self.public_config()

    def request(self, host=None, name=None):
        if not self.config.get('host_key'):
            raise ValueError('请先设置并测试 NAS 备份目录')
        if host is not None or name is not None:
            record_path(self.root, host or '', name or '')
            if (host, name) in ts.Recorder.ACTIVE | ts.Recorder.CONNECTED:
                raise ValueError('该会话正在记录，请断开连接后上传')
            self.requested.add((host, name))
        else:
            for h, n, _ in self._files():
                if (h, n) not in ts.Recorder.ACTIVE | ts.Recorder.CONNECTED:
                    self.requested.add((h, n))
        self.forced.update(self.requested)
        # A manual retry may immediately probe again after the user reconnects LAN.
        self.network_retry_at = self.network_checked_at = 0
        self._save_state()
        self.wake.set()
        return {'queued': len(self.requested)}

    def _files(self):
        if self.root.is_dir():
            for path in self.root.glob('*/*.snap'):
                if not path.is_symlink() and not path.parent.is_symlink():
                    yield path.parent.name, path.name, path

    def _identity(self, host, name, path, sig):
        rid = record_id(self.state['client_id'], host, name)
        started, relative, stem = archive_name(host, name, rid, path.stat().st_mtime, ts.record_sns(path),
                                              label=ts.record_label(path))
        try:
            session_meta = read_json(path.with_suffix('.meta.json'))
        except (OSError, ValueError):
            session_meta = {'recording_state': 'unknown'}
        capture_incomplete = bool(session_meta.get('capture_incomplete'))
        interrupted = session_meta.get('recording_state') in ('active', 'unknown')
        state = ('记录曾中断或触发保护，已保存现有内容' if capture_incomplete or interrupted else
                 '会话已结束' if sig[2] else '截至本次断开的完整备份')
        identity = {'schema': 1, 'record_id': rid, 'client_id': self.state['client_id'],
            'session_id': session_meta.get('session_id'), 'session_label': host,
            'session_id_prefix': host.rsplit('-', 1)[-1],
            'record_started_at': session_meta.get('started_at', started.isoformat()),
            'legacy_local_time': not bool(session_meta),
            'captured_at': datetime.now().astimezone().isoformat(timespec='seconds'),
            'complete_through_disconnect': not (capture_incomplete or interrupted),
            'session_finished': bool(sig[2]) and not interrupted,
            'capture_incomplete': capture_incomplete, 'interrupted': interrupted,
            'state': state,
            'filename_stem': stem}
        return relative, identity

    def _unchanged(self, host, name, path, sig):
        return ((host, name) not in ts.Recorder.ACTIVE | ts.Recorder.CONNECTED and
                signature(path, (host, name) not in ts.Recorder.PINNED) == sig)

    async def _remote_hash(self, sftp, path):
        digest, size = hashlib.sha256(), 0
        try:
            async with sftp.open(path, 'rb') as stream:
                while data := await stream.read(BLOCK):
                    size += len(data)
                    if size > 2 * ts.MAX_SEG_BYTES + 4 * BLOCK:
                        return None
                    digest.update(data)
        except (asyncssh.SFTPNoSuchFile, FileNotFoundError):
            return None
        return digest.hexdigest()

    async def _publish(self, sftp, temporary, base, digest, row, cfg, unchanged):
        """SN names may collide across sessions/clients. Claim new names exclusively."""
        target_key = target_id(cfg)
        previous = row.get('publication', {})
        candidates = [previous, row]
        for item in candidates:
            target = item.get('path', '')
            if (item.get('target') == target_key and item.get('naming_path', target) == base
                    and re.fullmatch(re.escape(base[:-4]) + r'(?:\(\d+\))?\.zip', target)
                    and item.get('sha256')
                    and await self._remote_hash(sftp, target) == item['sha256']):
                if not unchanged():
                    raise ValueError('上传期间会话重新连接，等待下次断开后上传')
                row['publication'] = dict(path=target, naming_path=base, target=target_key, sha256=digest)
                self._save_state()
                await sftp.posix_rename(temporary, target)
                return target
        for number in range(1, 1001):
            target = base if number == 1 else base[:-4] + f'({number}).zip'
            row['publication'] = dict(path=target, naming_path=base, target=target_key, sha256=digest)
            self._save_state()
            if not unchanged():
                raise ValueError('上传期间会话重新连接，等待下次断开后上传')
            try:
                # Default SFTP rename refuses an existing destination (including
                # another client winning the same name while this upload ran).
                await sftp.rename(temporary, target)
                return target
            except asyncssh.SFTPError as exc:
                try:
                    await sftp.stat(target)
                except (asyncssh.SFTPNoSuchFile, FileNotFoundError):
                    raise exc
        raise ValueError('同名记录过多，请检查 NAS 归档目录')

    async def _retire_old_names(self, sftp, row, cfg):
        for item in list(row.get('retired', [])):
            old = item.get('path', '')
            relative = old.removeprefix(cfg['path'] + '/')
            if (item.get('target') == target_id(cfg) and old != row.get('path')
                    and old.startswith(cfg['path'] + '/')
                    and re.fullmatch(r'\d{4}/\d{2}/[^/\\\x00-\x1f]+\.zip', relative)
                    and item.get('sha256')
                    and await self._remote_hash(sftp, old) == item['sha256']):
                await sftp.remove(old)
            # A user-modified old copy is preserved. Never delete by filename alone.
            row['retired'].remove(item)
            self._save_state()

    async def upload(self, host, name):
        async with self.lock:
            cfg = dict(self.config)
            path = record_path(self.root, host, name)
            key = host + '/' + name
            if (host, name) in ts.Recorder.ACTIVE | ts.Recorder.CONNECTED:
                raise ValueError('会话已重新连接，等待下次断开后上传')
            sig = signature(path, (host, name) not in ts.Recorder.PINNED)
            relative, identity = self._identity(host, name, path, sig)
            target = cfg['path'] + '/' + relative
            naming_path = target
            self.busy = {'record_id': identity['record_id'], 'name': name, 'path': target, 'phase': '生成归档'}
            ts.Recorder.ARCHIVING.add((host, name))
            row = dict(self.state['records'].get(key, {}), record_id=identity['record_id'],
                       name=name, host=host, updated=time.time())
            try:
                await self._ensure_reachable(cfg)
                spool = self.directory / 'record-archive-spool'
                spool.mkdir(parents=True, exist_ok=True)
                with tempfile.TemporaryDirectory(prefix='archive-', dir=spool) as tmp:
                    bundle = Path(tmp) / 'record.zip'
                    job = asyncio.create_task(asyncio.to_thread(build_bundle, path, bundle, identity, sig))
                    try:
                        digest = await asyncio.shield(job)
                    except asyncio.CancelledError:
                        # Do not remove a temporary directory while its writer is still active.
                        await job
                        raise
                    if not self._unchanged(host, name, path, sig):
                        raise ValueError('会话已续写，等待下次断开后上传')
                    async with asyncio.timeout(300):
                        async with self.connect(cfg) as sftp:
                            await sftp.makedirs(str(PurePosixPath(target).parent), exist_ok=True)
                            # Only remove incomplete files whose exact identity we recorded
                            # before creation. Never glob/delete files elsewhere in the share.
                            partials = row.setdefault('partials', [])
                            for item in list(partials):
                                if (item.get('target') == target_id(cfg) and
                                        str(PurePosixPath(item.get('path', '')).parent) == str(PurePosixPath(target).parent)
                                        and re.fullmatch(r'[^/\\]+\.zip\.[0-9a-f]{32}\.part', PurePosixPath(item.get('path', '')).name)):
                                    try:
                                        await asyncio.wait_for(sftp.remove(item['path']), timeout=5)
                                    except asyncssh.SFTPNoSuchFile:
                                        pass
                                    partials.remove(item)
                            remote_tmp = target + '.' + uuid.uuid4().hex + '.part'
                            pending = {'target': target_id(cfg), 'path': remote_tmp}
                            partials.append(pending)
                            self.state['records'][key] = row
                            self._save_state()
                            try:
                                self.busy['phase'] = '上传'
                                async with sftp.open(remote_tmp, 'xb') as f:
                                    with bundle.open('rb') as src:
                                        while data := src.read(BLOCK):
                                            await f.write(data)
                                self.busy['phase'] = '读回校验'
                                read_hash = hashlib.sha256()
                                async with sftp.open(remote_tmp, 'rb') as f:
                                    while data := await f.read(BLOCK):
                                        read_hash.update(data)
                                if read_hash.hexdigest() != digest:
                                    raise ValueError('NAS 读回校验不一致，未替换原备份')
                                if not self._unchanged(host, name, path, sig):
                                    raise ValueError('上传期间会话重新连接，等待下次断开后上传')
                                self.busy['phase'] = '提交完整备份'
                                target = await self._publish(sftp, remote_tmp, target, digest, row, cfg,
                                    lambda: self._unchanged(host, name, path, sig))
                                if row.get('path') and row['path'] != target and row.get('target') == target_id(cfg):
                                    row.setdefault('retired', []).append({k: row.get(k) for k in ('path', 'target', 'sha256')})
                                row.update(signature=sig, target=target_id(cfg), path=target,
                                           naming_path=naming_path, sha256=digest)
                                row.pop('publication', None)
                                self._save_state()
                                await self._retire_old_names(sftp, row, cfg)
                            finally:
                                try:
                                    await asyncio.wait_for(sftp.remove(remote_tmp), timeout=5)
                                except asyncssh.SFTPNoSuchFile:
                                    partials.remove(pending)
                                except (asyncssh.Error, OSError, asyncio.TimeoutError):
                                    pass
                                else:
                                    partials.remove(pending)
                                self._save_state()
                    row.update(signature=sig, target=target_id(cfg), path=target, sha256=digest,
                               error='', waiting_network=False, retries=0, next_retry=0,
                               state=identity['state'], updated=time.time())
                    self.state['records'][key] = row
                    self._save_state()
                    self.error = ''
                    return row
            except Exception as exc:
                if network_error(exc):
                    if not isinstance(exc, ArchiveUnavailable):
                        self._network_unavailable()
                    row.update(error='', waiting_network=True, next_retry=0, updated=time.time())
                    self.state['records'][key] = row
                    self.requested.add((host, name))
                    self._save_state()
                    self.error = ''
                    raise ArchiveUnavailable(OFFLINE_MESSAGE) from None
                # Do not put credentials or transport traceback in persisted status.
                message = str(exc).replace(decrypt_secret(cfg.get('password', '')) or '\0', '***')[:300]
                retries = row.get('retries', 0) + 1
                row.update(error=message or type(exc).__name__, waiting_network=False, retries=retries,
                           next_retry=time.time() + min(900, 15 * 2**min(retries, 6)), updated=time.time())
                self.state['records'][key] = row
                self._save_state()
                self.error = row['error']
                raise
            finally:
                self.busy = None
                ts.Recorder.ARCHIVING.discard((host, name))

    async def sweep(self):
        if self.shutdown_mode or self.configuring or not self.config.get('host_key'):
            return
        files = list(self._files())
        for host, name, path in files:
            if self.closed or self.shutdown_mode:
                return
            requested = (host, name) in self.requested
            if not self.config.get('enabled') and not requested:
                continue
            if (host, name) in ts.Recorder.ACTIVE | ts.Recorder.CONNECTED:
                continue
            try:
                sig = signature(path, (host, name) not in ts.Recorder.PINNED)
            except OSError:
                continue
            if not requested and time.time() - path.stat().st_mtime < SETTLE_SECONDS:
                continue
            row = self.state['records'].get(host + '/' + name, {})
            force = (host, name) in self.forced
            if not force and row.get('next_retry', 0) > time.time():
                continue
            if (not force and row.get('signature') == sig and row.get('target') == target_id(self.config)
                    and not row.get('error') and not row.get('retired') and not row.get('waiting_network')):
                self.requested.discard((host, name))
                self.forced.discard((host, name))
                if requested:
                    self._save_state()
                continue
            self.forced.discard((host, name))
            try:
                await self.upload(host, name)
                self.requested.discard((host, name))
                if requested:
                    self._save_state()
            except ArchiveUnavailable:
                # One bounded check per target, not one timeout for every recording.
                break
            except Exception:
                # Persistent backoff applies on the next sweep; other records can proceed.
                pass

    async def run(self):
        while not self.closed:
            self.wake.clear()
            try:
                await self.sweep()
            except Exception as exc:
                self.error = '备份扫描失败：' + type(exc).__name__
            try:
                await asyncio.wait_for(self.wake.wait(), timeout=15)
            except asyncio.TimeoutError:
                pass

    async def close(self):
        self.closed = True
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)


def install(app, root):
    from aiohttp import web
    service = ArchiveService(root)
    app['record_archive'] = service
    # Service starts after the event loop is ready; private builds may supply defaults.
    async def context(app):
        service.task = asyncio.create_task(service.run())
        yield
        await service.close()

    async def handle(request):
        service = request.app['record_archive']
        try:
            if request.method == 'GET':
                if request.path.endswith('/identity'):
                    host, name = request.query.get('host', ''), request.query.get('name', '')
                    path = record_path(service.root, host, name)
                    _, identity = service._identity(host, name, path,
                        signature(path, (host, name) not in ts.Recorder.PINNED))
                    result = dict(identity, export_name=identity['filename_stem'] + '.txt')
                else:
                    result = service.status()
            else:
                # Same-origin UI only: reject cross-site plain form requests.
                if request.content_type != 'application/json':
                    raise ValueError('需要 JSON 请求')
                origin = request.headers.get('Origin')
                if origin and origin != f'{request.scheme}://{request.host}':
                    raise ValueError('请求来源无效')
                body = await request.json()
                if request.path.endswith('/configure'):
                    result = await service.configure(body)
                elif request.path.endswith('/disable'):
                    result = await service.disable()
                else:
                    result = service.request(body.get('host'), body.get('name'))
            return web.json_response({'ok': True, 'data': result})
        except Exception as exc:
            password = decrypt_secret(service.config.get('password', ''))
            message = str(exc).replace(password or '\0', '***')[:300]
            return web.json_response({'ok': False, 'message': message or type(exc).__name__}, status=400)

    app.cleanup_ctx.append(context)
    app.router.add_get('/api/termsnap/archive', handle)
    app.router.add_get('/api/termsnap/archive/identity', handle)
    for action in ('configure', 'disable', 'upload'):
        app.router.add_post('/api/termsnap/archive/' + action, handle)
    return service

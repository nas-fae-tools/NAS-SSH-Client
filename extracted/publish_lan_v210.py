"""v2.10：仅向本地或 RFC1918/loopback SMB 产品根发布已签名更新。

先验证签名、PE、长度和哈希，再持有跨进程文件锁完成包与 latest.json 原子就位。
版本目录保留自己的签名清单，永不覆盖同版异包；较低版本仅补历史，不降级 latest。
不调用旧 deploy、不启动 EXE、不操作 NAS、不支持 VPS/HTTP/FTP 发布目标。
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import ipaddress
import os
from pathlib import Path
import secrets
import shutil
import sys

SOURCE_DIR = Path(__file__).resolve().parents[1] / 'source'
sys.path.insert(0, str(SOURCE_DIR))
import updater as u


class PublishError(ValueError):
    """发布输入或事务检查失败。"""


def _safe(value, *, exists=False, directory=False):
    if '..' in os.fspath(value).replace('\\', '/').split('/'):
        raise PublishError('拒绝含父目录跳转的文件路径')
    path = u._safe_path(value, exists=exists, directory=directory)
    if path.exists() and not directory:
        info = path.stat()
        if info.st_nlink != 1:
            raise PublishError('拒绝硬链接文件')
        if not path.is_file():
            raise PublishError('必须是普通文件')
    if os.name == 'nt' and ':' in str(path)[2:]:
        raise PublishError('拒绝 Windows ADS 文件路径')
    return path


def validate_directory(value):
    """本地路径或私有 IPv4 UNC；拒绝网络 URL、设备路径和映射网络盘。"""
    raw = os.fspath(value)
    normalized = raw.replace('\\', '/')
    if '://' in normalized or normalized.startswith(('//?/', '//./')):
        raise PublishError('发布目标只允许本地路径或局域网 SMB UNC')
    if normalized.startswith('//'):
        parts = normalized[2:].split('/')
        if len(parts) < 2 or not parts[1]:
            raise PublishError('SMB 路径缺少共享名')
        try:
            address = ipaddress.IPv4Address(parts[0])
        except ValueError as exc:
            raise PublishError('SMB 必须使用局域网 IPv4 字面地址，不接受主机名') from exc
        if not any(address in ipaddress.IPv4Network(net) for net in
                   ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16', '127.0.0.0/8')):
            raise PublishError('禁止公网/VPS SMB 发布')
        if any(p in ('.', '..') for p in parts) or os.name != 'nt':
            raise PublishError('无效 SMB 路径或非 Windows SMB 环境')
    path = _safe(value, exists=True, directory=True)
    if os.name == 'nt' and not normalized.startswith('//'):
        import ctypes
        from ctypes import wintypes
        function = ctypes.WinDLL('kernel32', use_last_error=True).GetDriveTypeW
        function.argtypes, function.restype = [wintypes.LPCWSTR], wintypes.UINT
        if function(path.anchor) == 4:
            raise PublishError('映射网络盘无法核对局域网边界，请使用私有 IPv4 UNC')
    return path


@contextmanager
def publication_lock(directory):
    """非阻塞 OS 字节锁：Windows/SMB 使用 msvcrt，其他平台使用 flock。

    锁文件永久保留，防止解锁/删除产生新 inode 的竞态；崩溃由 OS 自动释放锁。
    """
    path = _safe(Path(directory) / '.publish.lock')
    flags = os.O_RDWR | os.O_CREAT | getattr(os, 'O_NOFOLLOW', 0)
    descriptor = os.open(path, flags, 0o600)
    stream = os.fdopen(descriptor, 'r+b')
    acquired = False
    try:
        _safe(path, exists=True)
        if os.fstat(stream.fileno()).st_nlink != 1:
            raise PublishError('锁文件不允许硬链接')
        if os.name == 'nt':
            import msvcrt
            stream.seek(0)
            try:
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise PublishError('另一个发布进程持有锁') from exc
        else:
            import fcntl
            try:
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise PublishError('另一个发布进程持有锁') from exc
        acquired = True
        if os.fstat(stream.fileno()).st_size == 0:
            stream.write(b'\0')
            stream.flush()
            os.fsync(stream.fileno())
        yield
    finally:
        if acquired:
            if os.name == 'nt':
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
        stream.close()


def _manifest(path, public_key):
    path = _safe(path, exists=True)
    return u.verify_manifest(u._read_json(path, u.MAX_MANIFEST_BYTES), public_key)


def _atomic_bytes(path, data, staging=None):
    path = _safe(path)
    temporary = _safe((staging or path.parent) / ('.' + path.name + '.' + secrets.token_hex(16) + '.tmp'))
    try:
        with temporary.open('xb') as output:
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
        _safe(path)
        _safe(temporary, exists=True)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _check_same(existing, incoming):
    if u.parse_version(existing['version']) == u.parse_version(incoming['version']):
        if existing['sha256'] != incoming['sha256'] or existing['size'] != incoming['size']:
            raise PublishError('拒绝同版不同哈希或长度')


def _install_package(source, destination, signed, key, staging):
    if destination.exists():
        u.verify_package(_safe(destination, exists=True), signed, key)
        return
    temporary = _safe(staging / ('.package.' + secrets.token_hex(16) + '.tmp'))
    try:
        with source.open('rb') as input_stream, temporary.open('xb') as output:
            shutil.copyfileobj(input_stream, output, u.CHUNK_SIZE)
            output.flush()
            os.fsync(output.fileno())
        u.verify_package(_safe(temporary, exists=True), signed, key)
        _safe(destination)
        if destination.exists():
            raise PublishError('就位前同版包已出现，拒绝覆盖')
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)
    u.verify_package(_safe(destination, exists=True), signed, key)


def publish(package, manifest, directory, *, public_key=None, transaction_directory=None,
            compatibility_manifest=None):
    """返回 {package, latest, latest_changed, history_only}。

    public_key 仅供隔离测试注入；CLI 不提供公钥参数，生产固定 updater.PUBLIC_KEY。
    较低版本只补齐历史目录；已存在的同版本包一律不覆盖。
    """
    key = u.PUBLIC_KEY if public_key is None else public_key
    package = _safe(package, exists=True)
    signed = _manifest(manifest, key)
    # Historical manifests remain readable below; new publication uses only the new identity.
    if (signed['product'] != u.PRODUCT or 'ugreen' in signed['package'].casefold()
            or 'ugreen' in package.name.casefold()):
        raise PublishError('新发布只能使用 NAS-SSH-Client，禁止含 ugreen 的程序名或旧产品清单')
    u.verify_package(package, signed, key)
    compatibility = _manifest(compatibility_manifest, key) if compatibility_manifest is not None else None
    if compatibility is not None:
        if (compatibility['product'] != u.LEGACY_PRODUCT or
                any(compatibility[field] != signed[field] for field in ('version', 'size', 'sha256'))):
            raise PublishError('兼容清单必须指向相同版本、长度和哈希的正式程序')
        u.verify_package(package, compatibility, key)
    feed = compatibility or signed
    root = validate_directory(directory)
    private = validate_directory(transaction_directory) if transaction_directory is not None else root
    if transaction_directory is not None:
        if private == root or private.is_relative_to(root) or root.is_relative_to(private):
            raise PublishError('事务目录必须位于公开产品根之外且不能是其父目录')
        if private.anchor.lower() != root.anchor.lower() or private.stat().st_dev != root.stat().st_dev:
            raise PublishError('事务目录必须与产品根位于同一文件系统，以支持原子重命名')
    with publication_lock(private):
        _safe(root, exists=True, directory=True)
        latest_path = _safe(root / 'latest.json')
        latest = _manifest(latest_path, key) if latest_path.exists() else None
        if latest:
            _check_same(latest, signed)
            # 旧清单不应指向缺失、变造或非 PE 的包。
            old_package = _safe(root / latest['package'], exists=True)
            u.verify_package(old_package, latest, key)
        version = u.parse_version(signed['version'])
        history_only = latest is not None and version < u.parse_version(latest['version'])
        if latest and latest['product'] == u.LEGACY_PRODUCT and not history_only and compatibility is None:
            archived_path = _safe(root / latest['version'] / 'latest.json')
            if archived_path.exists() and _manifest(archived_path, key)['product'] == u.PRODUCT:
                raise PublishError('更新源已启用历史兼容，后续发布必须同时提供兼容清单')
        # 数字相同但文字不同（如 2.09 与 2.9）仍是同一个版本。
        for child in root.iterdir():
            try:
                other_version = u.parse_version(child.name)
            except u.UpdateError:
                continue
            _safe(child, exists=True, directory=True)
            if other_version == version and child.name != signed['version']:
                other_manifest = _manifest(child / 'latest.json', key)
                if other_manifest['version'] != child.name:
                    raise PublishError('历史目录与清单版本不一致')
                _check_same(other_manifest, signed)
                if u._hash_file(_safe(root / other_manifest['package'], exists=True)) != signed['sha256']:
                    raise PublishError('同版历史包哈希冲突')
        version_dir = _safe(root / signed['version'], directory=True)
        version_dir.mkdir(exist_ok=True)
        destination = _safe(root / signed['package'])
        version_manifest = _safe(version_dir / 'latest.json')
        if version_manifest.exists():
            archived_manifest = _manifest(version_manifest, key)
            if archived_manifest['version'] != signed['version']:
                raise PublishError('版本目录的历史清单不匹配')
            _check_same(archived_manifest, signed)
        staging = private if transaction_directory is not None else version_dir
        _install_package(package, destination, signed, key, staging)
        compatibility_package = None
        if compatibility is not None:
            compatibility_package = _safe(root / compatibility['package'])
            _install_package(destination, compatibility_package, compatibility, key, staging)
        data = u._json_bytes(signed)
        if not version_manifest.exists():
            _atomic_bytes(version_manifest, data, private if transaction_directory is not None else None)
        # 相同版本/哈希完全幂等，更新说明也不覆盖历史记录。
        changed = (latest is None or version > u.parse_version(latest['version']) or
                   (not history_only and compatibility is not None and latest['product'] == u.PRODUCT))
        if changed:
            if latest is not None:
                backup = _safe(private / ('latest.' + latest['version'] + '.' +
                                      secrets.token_hex(16) + '.bak.json'))
                _atomic_bytes(backup, latest_path.read_bytes())
            _atomic_bytes(latest_path, u._json_bytes(feed), private if transaction_directory is not None else None)
        return dict(package=str(destination), latest=str(latest_path),
                    latest_changed=changed, history_only=history_only,
                    compatibility_package=str(compatibility_package) if compatibility_package else None)


def main(argv=None):
    parser = argparse.ArgumentParser(description='仅本地/局域网 SMB 的签名更新发布')
    parser.add_argument('--package', required=True, help='已构建的 EXE')
    parser.add_argument('--manifest', required=True, help='已签名 latest.json；拒绝 unsigned')
    parser.add_argument('--directory', required=True, help='已存在的本地或私有 IPv4 SMB 产品根')
    parser.add_argument('--transaction-directory', help='同一文件系统内公开产品根之外的私有事务目录，存放锁、暂存与备份')
    parser.add_argument('--compatibility-manifest', help='明确启用历史客户端兼容；须与新清单指向相同程序字节')
    args = parser.parse_args(argv)
    try:
        result = publish(args.package, args.manifest, args.directory,
                         transaction_directory=args.transaction_directory,
                         compatibility_manifest=args.compatibility_manifest)
    except (OSError, ValueError) as exc:
        parser.exit(1, f'发布失败：{exc}\n')
    state = '仅补历史（latest 未降级）' if result['history_only'] else (
        '已原子发布' if result['latest_changed'] else '同版同哈希，幂等完成')
    print(f'{state}：{result["package"]}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

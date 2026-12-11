"""Optional private build asset; never contains production credentials in source.

The executable contains both ciphertext and its key so it can bootstrap offline.
This avoids plaintext storage, but is not protection against reverse engineering.
After bootstrap, record_archive stores the password using this user's DPAPI.
"""
import json
from pathlib import Path, PurePosixPath
import re

import asyncssh
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.exceptions import InvalidTag

ASSET_DIR = Path(__file__).with_name('archive-defaults')
AAD = b'NAS-SSH-Client/archive-defaults/v1'
LEGACY_AAD = b'UGREEN-NAS-SSH-Client/archive-defaults/v1'
ASSETS = ('config.enc', 'config.key')


def validate(config):
    """Return only supported fields, with a pinned server key and plaintext secret."""
    if not isinstance(config, dict):
        raise ValueError('invalid defaults')
    out = {k: config.get(k) for k in ('host', 'port', 'username', 'password', 'path', 'host_key', 'fingerprint')}
    if any(not isinstance(out[k], str) or not out[k] for k in out if k != 'port'):
        raise ValueError('incomplete defaults')
    if (len(out['host']) > 253 or re.search(r'[\s/\\\x00-\x1f]', out['host'])
            or type(out['port']) is not int or not 1 <= out['port'] <= 65535
            or re.search(r'[\x00-\x1f]', out['username'])):
        raise ValueError('invalid target')
    path = out['path']
    if (not path.startswith('/') or path == '/' or '..' in PurePosixPath(path).parts
            or re.search(r'[\\\x00-\x1f]', path) or len(path) > 512):
        raise ValueError('invalid directory')
    key = asyncssh.import_public_key(out['host_key'])
    if key.get_fingerprint() != out['fingerprint']:
        raise ValueError('invalid fingerprint')
    out['path'] = str(PurePosixPath(path))
    out['enabled'] = True
    return out


def load(directory=None):
    directory = Path(directory) if directory is not None else ASSET_DIR
    if not directory.exists():
        return {}
    try:
        if any((directory / name).stat().st_size > 65536 for name in ASSETS):
            raise ValueError('asset too large')
        payload = (directory / ASSETS[0]).read_bytes()
        key = (directory / ASSETS[1]).read_bytes()
        if len(key) != 32 or len(payload) < 28:
            raise ValueError('invalid asset')
        try:
            raw = AESGCM(key).decrypt(payload[:12], payload[12:], AAD)
        except InvalidTag:
            # 旧内部构建配置只做兼容读取；新生成资产统一使用新产品标识。
            raw = AESGCM(key).decrypt(payload[:12], payload[12:], LEGACY_AAD)
        return validate(json.loads(raw))
    except Exception:
        # Neither decryption errors nor malformed field values may reveal secrets.
        raise ValueError('内置 NAS 归档配置无法读取，请重新安装或手动配置。') from None

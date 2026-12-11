"""只读定位并核验发布私钥；不生成密钥、不搜索历史目录。"""
from __future__ import annotations

import argparse
import base64
import hashlib
import importlib.util
import os
from pathlib import Path
import sys


ENV_NAME = 'NAS_SSH_SIGNING_KEY'
KEY_LOCATION = Path('.workbuddy/release-keys/nas-ssh-client/update-signing.pem')
# 只读兼容已有发布环境，不复制、不移动，也不重新生成私钥。
LEGACY_ENV_NAME = 'UGREEN_SSH_SIGNING_KEY'
LEGACY_KEY_LOCATION = Path('.workbuddy/release-keys/ugreen-nas-ssh-client/update-signing.pem')
_CONFIGURATION = (
    '请将原发布私钥安全复制到 Path.home() / '
    "'.workbuddy/release-keys/nas-ssh-client/update-signing.pem'，"
    '或设置 NAS_SSH_SIGNING_KEY 为原私钥文件路径，或使用 --signing-key 显式指定。'
    '缺少原密钥必须停止发布，勿重新生成密钥或更换信任公钥。'
)


class SigningKeyError(ValueError):
    """不包含私钥内容或底层异常信息的检查错误。"""


def _load_public_key():
    try:
        path = Path(__file__).resolve().parents[1] / 'source' / 'updater.py'
        spec = importlib.util.spec_from_file_location('_release_key_updater', path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module.PUBLIC_KEY
    except Exception:
        raise SigningKeyError('无法读取 source/updater.py 的公共常量，停止发布。') from None


def _validate_key(path, public_key):
    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ec
    except ImportError:
        raise SigningKeyError('缺少 cryptography，请安装该依赖后重试。') from None
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        raise SigningKeyError('未找到发布私钥。' + _CONFIGURATION) from None
    except Exception:
        raise SigningKeyError('无法只读访问发布私钥，请检查文件路径与读取权限。') from None
    try:
        key = serialization.load_pem_private_key(data, password=None)
        if not isinstance(key, ec.EllipticCurvePrivateKey) or not isinstance(key.curve, ec.SECP256R1):
            raise SigningKeyError('发布私钥必须是 ECDSA P-256，停止发布。')
        spki = key.public_key().public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    except SigningKeyError:
        raise
    except Exception:
        raise SigningKeyError('发布私钥 PEM 无效或受密码保护，停止发布；不输出密钥或解析详情。') from None
    if base64.b64encode(spki).decode('ascii') != public_key:
        raise SigningKeyError('发布私钥与 source/updater.PUBLIC_KEY 不匹配，停止发布；勿重生成信任链。')


def resolve_signing_key(explicit=None, *, public_key=None):
    """返回已核验的绝对路径；public_key 仅供隔离测试注入 fixture 公钥。"""
    selected = explicit if explicit is not None else os.environ.get(ENV_NAME)
    if selected is None:
        selected = os.environ.get(LEGACY_ENV_NAME)
    if selected is None:
        selected = Path.home() / KEY_LOCATION
        if not selected.exists():
            legacy = Path.home() / LEGACY_KEY_LOCATION
            if legacy.exists():
                selected = legacy
    try:
        if not os.fspath(selected):
            raise ValueError
        path = Path(selected).expanduser().resolve()
    except Exception:
        raise SigningKeyError('发布私钥路径无效。' + _CONFIGURATION) from None
    _validate_key(path, _load_public_key() if public_key is None else public_key)
    return path


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        # 不回显未知参数，避免误把私钥文本作为参数时泄漏。
        self.exit(2, '参数无效：使用 --check [--signing-key 文件路径]，不支持更换公钥。\n')


def main(argv=None):
    parser = _Parser(description='只读检查原发布私钥；仅输出路径和公钥 SHA256 指纹。')
    parser.add_argument('--check', action='store_true', required=True, help='只读核验，不签名、不写入文件')
    parser.add_argument('--signing-key', metavar='PATH', help='显式指定原发布私钥文件路径')
    args = parser.parse_args(argv)
    try:
        path = resolve_signing_key(args.signing_key)
        fingerprint = hashlib.sha256(base64.b64decode(_load_public_key(), validate=True)).hexdigest()
    except SigningKeyError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except Exception:
        print('发布密钥检查失败，停止发布；不输出底层异常详情。', file=sys.stderr)
        return 1
    print(f'resolved_path={path}')
    print(f'public_key_sha256={fingerprint}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

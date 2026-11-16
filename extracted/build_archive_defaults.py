"""Build private encrypted defaults from a locally tested DPAPI configuration.

No network access. Output must stay outside the source checkout. Pass its folder
to PyInstaller using NSSH_ARCHIVE_DEFAULTS_DIR. No secrets are printed.
"""
import argparse
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'source'))
import archive_defaults as defaults
from utils import decrypt_secret
from cryptography.hazmat.primitives.ciphers.aead import AESGCM


def build(config_path, output):
    output = Path(output).resolve()
    if output.is_relative_to(ROOT) or output.exists():
        raise ValueError('输出须为源码仓库外的新目录')
    config = json.loads(Path(config_path).read_text('utf-8'))
    if not isinstance(config, dict) or not str(config.get('password', '')).startswith('dpapi:'):
        raise ValueError('必须使用本机已测试并加密保存的归档配置')
    config['password'] = decrypt_secret(config['password'])
    config = defaults.validate(config)
    key, nonce = AESGCM.generate_key(bit_length=256), os.urandom(12)
    raw = json.dumps(config, ensure_ascii=False).encode('utf-8')
    payload = nonce + AESGCM(key).encrypt(nonce, raw, defaults.AAD)
    output.mkdir(parents=True)
    (output / defaults.ASSETS[0]).write_bytes(payload)
    (output / defaults.ASSETS[1]).write_bytes(key)
    if defaults.load(output) != config:
        raise ValueError('内置配置读回验证失败')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', required=True)
    parser.add_argument('--output', required=True)
    args = parser.parse_args()
    try:
        build(args.config, args.output)
    except Exception:
        print('生成失败：请检查本机 DPAPI 凭据、主机指纹及仓库外输出路径。', file=sys.stderr)
        raise SystemExit(1)
    print('加密内置配置已生成并通过读回验证。')

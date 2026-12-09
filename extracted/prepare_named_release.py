"""Stage a new-name EXE and its legacy-compatible signed update payload; never publish."""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
from pathlib import Path
import shutil
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'source'))
import updater
from release_key import resolve_signing_key


def prepare(executable, output, notes, signing_key=None):
    executable = updater._safe_path(executable, exists=True)
    version = updater.pe_version(updater._product_info(executable)['FileVersion'])
    name = f'NAS-SSH-Client-v{version}.exe'
    if executable.name != name:
        raise ValueError('正式输入文件须使用 NAS-SSH-Client-v<版本>.exe；测试包不可作为正式发布输入')
    if not isinstance(notes, str) or len(notes.encode('utf-8')) > 8192:
        raise ValueError('发布说明须为最多 8192 字节的文本')
    output = updater._safe_path(output)
    if output.exists() or executable.is_relative_to(output):
        raise ValueError('请使用独立且尚不存在的暂存目录，禁止覆盖已有文件')
    key_path = resolve_signing_key(signing_key)
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec, utils
    key = serialization.load_pem_private_key(key_path.read_bytes(), password=None)
    # The signed wire identity must remain old while old installed clients are supported.
    legacy_name = 'ugreen-' + name
    digest = hashlib.sha256(executable.read_bytes()).hexdigest()
    manifest = dict(product=updater.LEGACY_PRODUCT, version=version,
                    package=f'{version}/{legacy_name}', size=executable.stat().st_size,
                    sha256=digest, notes=notes)
    signature = key.sign(updater._json_bytes([manifest[k] for k in updater._FIELDS]), ec.ECDSA(hashes.SHA256()))
    r, s = utils.decode_dss_signature(signature)
    manifest['sig'] = base64.b64encode(r.to_bytes(32, 'big') + s.to_bytes(32, 'big')).decode()
    updater.verify_manifest(manifest)
    updater.verify_package(executable, manifest)
    output.mkdir(parents=False)
    directory = output / version
    directory.mkdir()
    primary, compatible = directory / name, directory / legacy_name
    shutil.copyfile(executable, primary)
    shutil.copyfile(executable, compatible)
    for path in (primary, compatible):
        updater.verify_package(path, manifest)
    (output / 'latest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--exe', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--notes', required=True)
    parser.add_argument('--signing-key', type=Path)
    args = parser.parse_args()
    manifest = prepare(args.exe, args.output, args.notes, args.signing_key)
    print(json.dumps({'staged': str(args.output.resolve()), 'version': manifest['version'],
                      'sha256': manifest['sha256'], 'published': False}, ensure_ascii=False))


if __name__ == '__main__':
    main()

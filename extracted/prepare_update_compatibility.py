"""Stage signed compatibility metadata for an existing neutral release; never publish."""
from __future__ import annotations

import argparse
import base64
import json
from pathlib import Path

import prepare_named_release as release
from release_key import resolve_signing_key

u = release.updater


def prepare(executable, manifest_path, output, *, notes=None, signing_key=None):
    executable = u._safe_path(executable, exists=True)
    manifest_path = u._safe_path(manifest_path, exists=True)
    canonical_bytes = manifest_path.read_bytes()
    if len(canonical_bytes) > u.MAX_MANIFEST_BYTES:
        raise ValueError('正式清单过大')
    canonical = u.verify_manifest(u._decode_json(canonical_bytes))
    if canonical['product'] != u.PRODUCT:
        raise ValueError('兼容清单必须配对已经验签的新产品正式清单')
    u.verify_package(executable, canonical)
    output = u._safe_path(output)
    if output.exists() or executable.is_relative_to(output) or manifest_path.is_relative_to(output):
        raise ValueError('请使用独立且尚不存在的暂存目录，禁止覆盖已有文件')
    if notes is None:
        notes = canonical['notes']
    if not isinstance(notes, str) or len(notes.encode('utf-8')) > 8192:
        raise ValueError('兼容说明须为最多 8192 字节的文本')
    key_path = resolve_signing_key(signing_key)
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec, utils
    key = serialization.load_pem_private_key(key_path.read_bytes(), password=None)
    version = canonical['version']
    compatibility = dict(canonical, product=u.LEGACY_PRODUCT,
        package=f'{version}/ugreen-NAS-SSH-Client-v{version}.exe', notes=notes)
    signature = key.sign(u._json_bytes([compatibility[k] for k in u._FIELDS]), ec.ECDSA(hashes.SHA256()))
    r, s = utils.decode_dss_signature(signature)
    compatibility['sig'] = base64.b64encode(r.to_bytes(32, 'big') + s.to_bytes(32, 'big')).decode()
    u.verify_manifest(compatibility)
    u.verify_package(executable, compatibility)
    output.mkdir()
    (output / 'latest.json').write_bytes(u._json_bytes(compatibility))
    (output / 'canonical-latest.json').write_bytes(canonical_bytes)
    plan = dict(version=version, size=canonical['size'], sha256=canonical['sha256'],
        primary_package=canonical['package'], compatibility_package=compatibility['package'],
        executable_rebuilt=False, published=False,
        deployment='Copy the exact primary bytes to the required legacy path before atomically switching the feed. '
                   'Keep the primary package, version manifest and GitHub release unchanged.')
    (output / 'compatibility-plan.json').write_text(json.dumps(plan, ensure_ascii=False, indent=2), 'utf-8')
    return compatibility


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--exe', type=Path, required=True)
    parser.add_argument('--manifest', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--notes')
    parser.add_argument('--signing-key', type=Path)
    args = parser.parse_args()
    value = prepare(args.exe, args.manifest, args.output, notes=args.notes, signing_key=args.signing_key)
    print(json.dumps(dict(version=value['version'], sha256=value['sha256'], published=False)))


if __name__ == '__main__':
    main()

"""Pinned, offline btdu assets and an SSH-stdin transfer (no SFTP subsystem)."""
import base64
import hashlib
from pathlib import Path
import shlex
import uuid

ASSETS = {
    "x86_64": (62, 2219832, "7539b8ef29f3411769069ea8795e4274b04072884ac1cf0a364950f59fcec015"),
    "aarch64": (183, 2120776, "73f22b8f2036bc87c9ad7d63d2a8a4354bd151ba244edf7699ba704c445fbb20"),
}
ROOT = Path(__file__).resolve().parent / "resources" / "btdu"


def asset(architecture):
    architecture = {"amd64": "x86_64", "arm64": "aarch64"}.get(architecture, architecture)
    if architecture not in ASSETS:
        raise ValueError("暂不支持此架构：" + architecture)
    machine, size, digest = ASSETS[architecture]
    name = "btdu-static-" + architecture
    data = (ROOT / name).read_bytes()
    if (len(data) != size or hashlib.sha256(data).hexdigest() != digest
            or data[:6] != b"\x7fELF\x02\x01" or int.from_bytes(data[18:20], "little") != machine):
        raise ValueError("内置 btdu 文件校验失败，请重新安装客户端")
    return {"architecture": architecture, "filename": name, "path": "/root/" + name,
            "size": size, "sha256": digest, "version": "0.7.2"}, data


def transfer(info, data):
    """Reserve stdin's first line for sudo; a marker also handles cached/root sudo.

    The receiver consumes at most two header lines, checks exact length/hash,
    and replaces the destination only after a successful upload. Passwords do
    not enter a command, a temporary file, or a shell argument.
    """
    marker = "NAS_BTDU_" + uuid.uuid4().hex
    target = shlex.quote(info["path"])
    script = "\n".join([
        "set -eu", "cd /root", "umask 077",
        "IFS= read -r header",
        f'if [ "$header" != {marker} ]; then IFS= read -r header; fi',
        f'[ "$header" = {marker} ] || exit 91',
        f"test ! -L {target}",
        f"test ! -e {target} || test -f {target}",
        "tmp=$(mktemp /root/.nas-btdu-upload.XXXXXXXX)",
        "trap 'rm -f -- \"$tmp\"' EXIT HUP INT TERM",
        'base64 -d > "$tmp"',
        f'[ "$(wc -c < "$tmp")" -eq {info["size"]} ]',
        'digest=$(sha256sum -- "$tmp"); digest=${digest%% *}',
        f'[ "$digest" = {info["sha256"]} ]',
        'chmod 755 -- "$tmp"',
        f'mv -fT -- "$tmp" {target}',
        f"printf '%s\\n' {info['sha256']}",
    ])
    return script, marker + "\n" + base64.b64encode(data).decode("ascii") + "\n"

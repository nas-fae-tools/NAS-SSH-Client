"""仅提升已验证 v2.10 的 PE 版本标识；原始 CArchive 字节全部保留。

不编译业务源码、不重新打包、不发布、不执行 EXE。私钥只从参数读取，
必须匹配生产更新器公钥；输出前验证基底签名、固定哈希、产品及真实 PE。
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile

from rebuild_v210 import (
    RebuildError, _require, _pe_snapshot, _version_resource,
    _update_pe_resources, _join_carchive, _sign, _load_updater,
)

# 维护者2026-10-13明确授权测试双版同步启动弹窗；旧基底完整保留在发布备份。
BASE_SHA256 = '918f95f966d488b78a47b2cb0f47dd195b99544176e57834a0933bef2f004e13'
VERSION = '2.11'
PACKAGE_NAME = 'ugreen-NAS-SSH-Client-v2.11.exe'
NOTES = '2026-10-14授权双版测试：与同步v2.10功能完全相同，局域网优先，LAN失败回落SSH专用匿名分享并动态发现cn节点。无需NAS登录，保持强签名、同包hash回落和取消保护；包含启动弹窗、下载高亮、成功清bak及失败回滚，仅提升版本标识用于测试在线升级，无VPS。'
NUMERIC = (2, 11, 2026, 1014)


def _check_versions(resources, expected, short):
    from PyInstaller.utils.win32 import versioninfo
    found = False
    for key, raw in resources.items():
        if key[0] != 16:
            continue
        info = versioninfo.VSVersionInfo()
        info.fromRaw(raw)
        _require(info.ffi.sig == 0xFEEF04BD, 'VERSIONINFO 固定结构签名异常')
        major_minor = (short[0] << 16) | short[1]
        _require(info.ffi.fileVersionMS == info.ffi.productVersionMS == major_minor,
                 '固定数值产品/文件版本不匹配')
        tables = [table for child in info.kids if isinstance(child, versioninfo.StringFileInfo)
                  for table in child.kids]
        _require(tables, 'VERSIONINFO 缺字符串表')
        for table in tables:
            for field in ('FileVersion', 'ProductVersion'):
                values = [item.val for item in table.kids if item.name == field]
                _require(values == [expected], 'PE 多语言产品/文件字符串版本不一致')
        found = True
    _require(found, '基底缺 VERSIONINFO')


def verify_base(base, manifest, updater=None):
    """只接受生产签名绑定的、固定哈希的真实 v2.10 产品。"""
    from PyInstaller.archive.readers import CArchiveReader
    updater = updater or _load_updater()
    base = updater._safe_path(base, exists=True)
    manifest = updater._safe_path(manifest, exists=True)
    signed = updater.verify_manifest(updater._read_json(manifest, updater.MAX_MANIFEST_BYTES))
    _require(signed['version'] == '2.10', '基底清单必须为 v2.10，拒绝旧版或同版')
    _require(signed['sha256'] == BASE_SHA256, '基底清单不匹配已验证 v2.10 SHA256')
    updater.verify_package(base, signed)
    whole = base.read_bytes()
    _require(hashlib.sha256(whole).hexdigest() == BASE_SHA256, '正式 v2.10 基底 SHA256 不匹配')
    info = updater._product_info(base)
    old = info['FileVersion']
    _require(re.fullmatch(r'2\.10\.2026\.\d{3,4}-\d{4}', old), '基底不是正式 v2.10 PE 字符串版本')
    archive = CArchiveReader(str(base))
    _require(0 < archive._start_offset < len(whole), '基底 CArchive 起点异常')
    resources, _, _ = _pe_snapshot(whole[:archive._start_offset])
    _check_versions(resources, old, (2, 10))
    return base, whole, archive, old


def _version_patch(bootloader, old_version, now=None):
    _require(os.name == 'nt', 'PE 资源更新必须在 Windows 上执行')
    _require(re.fullmatch(r'2\.10\.2026\.\d{3,4}-\d{4}', old_version),
             '仅允许 v2.10 升级，拒绝旧版或同版')
    now = now or datetime.datetime.now()
    _require(now.date() == datetime.date(2026, 10, 14), '当前日期超出授权数值版本日期')
    new_version = f'2.11.{now.year}.{now.month}{now.day:02d}-{now:%H%M}'
    resources, protected, end = _pe_snapshot(bootloader)
    _check_versions(resources, old_version, (2, 10))
    replacements = {key: _version_resource(raw, new_version, NUMERIC, old_version)
                    for key, raw in resources.items() if key[0] == 16}
    # Windows 只接收分离的 PE；PE 后的附加对齐字节亦原样保存。
    prefix_overlay = bootloader[end:]
    with tempfile.TemporaryDirectory(prefix='v211-version-') as directory:
        path = Path(directory) / 'bootloader.exe'
        path.write_bytes(bootloader[:end])
        _update_pe_resources(path, replacements)
        updated = path.read_bytes()
    after_resources, after_protected, after_end = _pe_snapshot(updated)
    _require(after_resources == resources | replacements, '版本更新改变了其它资源')
    _require(after_protected == protected, '版本更新改变了受保护 PE 内容')
    _require(after_end == len(updated), '资源更新产生了意外 PE overlay')
    _check_versions(after_resources, new_version, (2, 11))
    return updated + prefix_overlay, new_version


def rebuild(base, manifest, output_dir, signing_key, *, now=None):
    import PyInstaller
    _require(__debug__, '不能使用 python -O')
    _require(PyInstaller.__version__ == '6.11.1', '必须经 PYTHONPATH 使用旧 build611 site-packages')
    updater = _load_updater()
    base, whole, original, old_version = verify_base(base, manifest, updater)
    output_dir = updater._safe_path(output_dir, directory=True)
    _require(output_dir.is_dir(), '输出父目录必须先核实并创建')
    _require(not base.is_relative_to(output_dir), '输出目录不得包含只读基底')
    key = updater._safe_path(signing_key, exists=True)
    root = Path(__file__).resolve().parents[1]
    _require(not key.is_relative_to(root) and not key.is_relative_to(output_dir), '私钥必须位于库外且不能进入输出')
    destination = updater._safe_path(output_dir / PACKAGE_NAME)
    manifest_path = updater._safe_path(output_dir / 'latest.json')
    _require(not destination.exists() and not manifest_path.exists(), '禁止覆盖基底或既有输出')
    bootloader, version = _version_patch(whole[:original._start_offset], old_version, now)
    overlay = whole[original._start_offset:]
    with tempfile.TemporaryDirectory(prefix='.rebuild-v211-', dir=output_dir) as directory:
        candidate = Path(directory) / PACKAGE_NAME
        updated = _join_carchive(candidate, bootloader, overlay)
        candidate_bytes = candidate.read_bytes()
        _require(updated.toc == original.toc and updated.options == original.options,
                 'CArchive 条目或运行选项改变')
        _require(candidate_bytes[:updated._start_offset] == bootloader and
                 candidate_bytes[updated._start_offset:] == overlay, '回拼改变 PE 或原始 CArchive 字节')
        info = updater._product_info(candidate)
        _require(info['FileVersion'] == version, '真实 PE 版本与目标不符')
        signed = _sign(dict(product=updater.PRODUCT, version=VERSION,
                            package=f'{VERSION}/{PACKAGE_NAME}', size=len(candidate_bytes),
                            sha256=hashlib.sha256(candidate_bytes).hexdigest(), notes=NOTES), key, updater)
        updater.verify_manifest(signed)
        updater.verify_package(candidate, signed)
        data = json.dumps(signed, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode('utf-8')
        # 结束前再检查只读基底；exclusive 创建不覆盖验证期间出现的文件。
        _require(base.read_bytes() == whole, '构建期间基底发生变化')
        _require(not destination.exists() and not manifest_path.exists(), '输出在验证期间已出现')
        with destination.open('xb') as output:
            output.write(candidate_bytes)
        with manifest_path.open('xb') as output:
            output.write(data)
    print(f'[版本] {old_version} -> {version}；固定数值 {NUMERIC}')
    print(f'[完成] {destination.name}；{signed["size"]} 字节；SHA256 {signed["sha256"]}')
    print('[验证] 原始 CArchive 字节完全相同；生产清单签名与真实 PE 校验通过；尚未发布')
    return destination, manifest_path


def main(argv=None):
    parser = argparse.ArgumentParser(description='v2.11 仅提升 PE 版本标识，不重新打包、不发布')
    parser.add_argument('--base', required=True, help='已验证的正式 v2.10 EXE')
    parser.add_argument('--manifest', required=True, help='基底生产签名 latest.json')
    parser.add_argument('--output-dir', required=True, help='预先核实并创建的独立输出目录')
    parser.add_argument('--signing-key', required=True, help='库外生产 PEM 私钥路径，不打印或保存密钥')
    args = parser.parse_args(argv)
    try:
        rebuild(args.base, args.manifest, args.output_dir, args.signing_key)
    except (OSError, ValueError, AssertionError, ImportError) as exc:
        message = str(exc).replace(args.signing_key, '[私钥路径已隐藏]')
        message = message.replace(str(Path(args.signing_key).absolute()), '[私钥路径已隐藏]')
        parser.exit(1, f'版本提升失败：{message}\n')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

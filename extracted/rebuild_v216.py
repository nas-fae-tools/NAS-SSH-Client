"""v2.16 字体优化：以正式 v2.15.1 为基底，仅替换 CSS 和版本资源。

恢复主界面 12–13px 字号层级；连接名与设备数值减轻字重，UPS 说明使用
12px 常规字重与独立行高。保留终端设置、全部业务代码及更新信任链。
可使用原发布密钥生成签名清单；构建记录来源提交，不部署、不执行 EXE。
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import importlib.util
import json
from pathlib import Path
import struct
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
BASE_SHA256 = '54f1dfaa934e9c62eea900c67cd27ff2f514785fa120bdacfbd2a6785a5d7fb0'
VERSION = '2.16'
PACKAGE_NAME = f'ugreen-NAS-SSH-Client-v{VERSION}.exe'
CSS_ENTRY = r'public\css\style.css'
DEFAULT_NOTES = ('ugreen-NAS-SSH-Client 更新日志 v2.16\n\n'
                 '1、恢复主界面 12–13px 字号层级，缩小连接名称、设备信息和工具栏文字。\n'
                 '2、减轻连接名称与设备数值字重，优化 UPS 说明换行、存储信息和窄窗口布局。\n'
                 '3、保留终端独立字号设置，并包含 v2.15.1 的启动更新提醒修复。')


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def build(base, output, *, now=None, signing_key=None):
    from PyInstaller.archive.readers import CArchiveReader
    from PyInstaller.utils.win32 import versioninfo

    previous = _load('_v216_archive_helpers', ROOT / 'extracted/rebuild_v2151.py')
    previous._environment()
    helper, require = previous._helpers(), previous.require
    updater = helper._load_updater()
    signer_path = None
    if signing_key is not None:
        signer_path = _load('_v216_release_key', ROOT / 'extracted/release_key.py').resolve_signing_key(signing_key)
    commit = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip()
    dirty = bool(subprocess.check_output(['git', 'status', '--porcelain', '--untracked-files=no'], cwd=ROOT, text=True).strip())
    require(signer_path is None or not dirty, '签名构建必须使用已提交的干净源码')
    base, output = base.resolve(), output.resolve()
    require(base.is_file() and not base.is_symlink(), '基底必须为普通文件')
    require(output.name == PACKAGE_NAME and not output.exists(), '输出必须为新建的标准版本文件名')
    require(output.parent.is_dir() and not output.parent.is_symlink(), '输出父目录必须已存在且不是符号链接')
    report_path = output.with_suffix('.build.json')
    require(not report_path.exists(), '禁止覆盖既有构建报告')
    manifest_path = output.parent / 'latest.json'
    require(signer_path is None or not manifest_path.exists(), '禁止覆盖既有签名清单')
    raw = base.read_bytes()
    require(hashlib.sha256(raw).hexdigest() == BASE_SHA256, '正式 v2.15.1 基底 SHA256 不匹配')
    archive = CArchiveReader(str(base))
    require(len(archive.toc) == 326 and CSS_ENTRY in archive.toc, '基底归档条目不符')
    magic, length, _, _, python_version, _ = struct.unpack(helper.COOKIE, raw[-88:])
    require(magic == helper.MAGIC and python_version == 313 and
            length == len(raw) - archive._start_offset, '基底归档边界或 Python 版本不符')

    css = (ROOT / 'source/public/css/style.css').read_bytes()
    require(css != archive.extract(CSS_ENTRY), 'CSS 未发生变化')
    bootloader = raw[:archive._start_offset]
    resources, protected, pe_end = helper._pe_snapshot(bootloader)
    versions = set()
    for key, value in resources.items():
        if key[0] == 16:
            info = versioninfo.VSVersionInfo()
            info.fromRaw(value)
            versions.update(s.val for child in info.kids if isinstance(child, versioninfo.StringFileInfo)
                            for table in child.kids for s in table.kids if s.name == 'FileVersion')
    require(len(versions) == 1 and next(iter(versions)).startswith('2.15.1.'), '基底 PE 版本不符')
    now = now or datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8)))
    version = f'{VERSION}.{now.year}.{now.month}{now.day:02d}-{now:%H%M}'
    numeric = (2, 16, now.year, now.month * 100 + now.day)
    replacements = {key: helper._version_resource(value, version, numeric, next(iter(versions)))
                    for key, value in resources.items() if key[0] == 16}
    require(replacements, '缺少 PE 版本资源')
    with tempfile.TemporaryDirectory(prefix='ugreen-v216-pe-') as directory:
        temporary_pe = Path(directory) / 'ugreen-bootloader.exe'
        temporary_pe.write_bytes(bootloader[:pe_end])
        helper._update_pe_resources(temporary_pe, replacements)
        updated_pe = temporary_pe.read_bytes()
    new_resources, new_protected, new_end = helper._pe_snapshot(updated_pe)
    require(new_resources == resources | replacements and new_protected == protected and
            new_end == len(updated_pe), 'PE 更新改变非版本资源或启动字段')

    overlay = previous._archive_overlay(raw, archive, {CSS_ENTRY: css}, helper)
    updated_archive = helper._join_carchive(output, updated_pe + bootloader[pe_end:], overlay)
    candidate = output.read_bytes()
    untouched = previous._verify_archive(raw, archive, candidate, updated_archive, {CSS_ENTRY: css})
    require(untouched == 325 and updated_archive.extract('PYZ-00.pyz') == archive.extract('PYZ-00.pyz'),
            '非 CSS 条目或 PYZ 内核发生变化')
    manifest = dict(product=updater.PRODUCT, version=VERSION, package=f'{VERSION}/{PACKAGE_NAME}',
                    size=len(candidate), sha256=hashlib.sha256(candidate).hexdigest(), notes=DEFAULT_NOTES)
    if signer_path is not None:
        manifest = helper._sign(manifest, signer_path, updater)
        updater.verify_package(output, manifest)
        with manifest_path.open('xb') as stream:
            stream.write(updater._json_bytes(manifest))
    report = dict(version=version, numeric_version=numeric,
                  distribution='signed-release-candidate' if signer_path else 'local-manual-review',
                  source_commit=commit, source_dirty=dirty, signed_manifest=bool(signer_path),
                  base_version='2.15.1', base_sha256=BASE_SHA256,
                  sha256=hashlib.sha256(candidate).hexdigest(), size=len(candidate),
                  entries=len(updated_archive.toc), replaced=[CSS_ENTRY],
                  untouched_compressed_entries=untouched, pyz_byte_identical=True,
                  pe_protected_fields_unchanged=True,
                  css_sha256=hashlib.sha256(css).hexdigest())
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return output


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--signing-key', type=Path, help='原发布私钥；须与生产公钥匹配，源码必须干净')
    args = parser.parse_args()
    build(args.base, args.output, signing_key=args.signing_key)

"""v2.19：圆角连体页签与紧凑会话操作按钮，适配全部八种皮肤。

只替换已核验 v2.16 的 main、五个前端文件及图标/版本资源；保留全部
326 个归档条目、其余 320 项原始压缩字节、PYZ、PE 布局、导入与启动字段。
签名使用原发布私钥且要求干净源码；本脚本不运行 EXE、不部署或发布。
"""
from __future__ import annotations

import argparse
import ast
import datetime
import hashlib
import importlib.util
import json
import marshal
import os
from pathlib import Path
import struct
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
BASE_SHA256 = '84a454d4521ea35d46367cb7b66fb3807dd77430f1585990decb2482156cc773'
BASE_FILE_VERSION = '2.16.2026.1029-1651'
BASE_ENTRIES = 326
VERSION = '2.19'
PACKAGE_NAME = f'ugreen-NAS-SSH-Client-v{VERSION}.exe'
PUBLIC_FILES = frozenset(('public/index.html', 'public/css/style.css', 'public/js/app.js',
                          'public/js/status.js', 'public/js/device.js'))
PYZ_SOURCES = frozenset(('share_source', 'ssh_core', 'update_runtime', 'updater', 'utils'))
ICON_SIZES = (16, 24, 32, 48, 64, 128, 256)
DEFAULT_NOTES = ('ugreen-NAS-SSH-Client 更新日志 v2.19\n\n'
                 '1、文件、设备、工具采用圆角连体页签，滑动选中背景，颜色跟随全部八种皮肤。\n'
                 '2、移除详情区重复的设备名与 IP；切换保留面板状态，并支持减少动态效果设置。\n'
                 '3、停止、重连、删除采用独立按钮：28px 点击区域、15px 图标，保留 13px 分隔区。\n'
                 '4、窄侧栏自动换行，保留已有连接、终端、文件传输、设备工具和签名更新。')


class RebuildError(ValueError):
    """拒绝超出已验证构建范围的输入。"""


def require(condition, message):
    if not condition:
        raise RebuildError(message)


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _git_state():
    commit = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip()
    status = subprocess.check_output(
        ['git', 'status', '--porcelain', '--untracked-files=all'], cwd=ROOT, text=True).splitlines()
    require(len(commit) == 40 and all(ch in '0123456789abcdef' for ch in commit), 'Git 提交标识无效')
    return commit, status


def _read_file(path, updater):
    path = updater._safe_path(path, exists=True)
    require(path.is_file() and path.stat().st_nlink == 1, '构建输入必须为非硬链接普通文件')
    return path.read_bytes()


def _sources(archive, updater):
    public = updater._safe_path(ROOT / 'source/public', exists=True, directory=True)
    archive_public = {name.replace('\\', '/'): name for name in archive.toc
                      if name.replace('\\', '/').startswith('public/')}
    files = {}
    for path in public.rglob('*'):
        updater._safe_path(path, exists=True, directory=path.is_dir())
        if path.is_file():
            files['public/' + path.relative_to(public).as_posix()] = path
    require(set(files) == set(archive_public), '前端资源集合改变，禁止新增或删除归档资源')
    snapshot, replacements, normalized = {}, {}, []
    for name, path in files.items():
        data = _read_file(path, updater)
        snapshot[path] = data
        old = archive.extract(archive_public[name])
        if name in PUBLIC_FILES:
            require(data != old, f'预期前端资源未改变：{name}')
            replacements[archive_public[name]] = data
        elif data != old:
            require(path.suffix.lower() in ('.js', '.css', '.html') and
                    data.decode('utf-8-sig').replace('\r\n', '\n') ==
                    old.decode('utf-8-sig').replace('\r\n', '\n'),
                    f'未打包的前端业务资源发生改变：{name}')
            normalized.append(name)
    source_paths = {path.stem: path for path in (ROOT / 'source').glob('*.py')}
    require(set(source_paths) == PYZ_SOURCES | {'main'}, 'Python 源模块集合改变，禁止隐式遗漏新模块')
    codes = {}
    for name, path in source_paths.items():
        raw = _read_file(path, updater)
        snapshot[path] = raw
        codes[name] = compile(raw.decode('utf-8-sig'), name + '.py', 'exec')
    tree = ast.parse(snapshot[source_paths['main']].decode('utf-8-sig'))
    writes = [node for node in ast.walk(tree) if isinstance(node, ast.Name)
              and isinstance(node.ctx, ast.Store) and node.id == 'UI_PREVIEW']
    assignments = [node for node in tree.body if isinstance(node, ast.Assign) and
                   any(isinstance(t, ast.Name) and t.id == 'UI_PREVIEW' for t in node.targets)]
    require(len(writes) == len(assignments) == 1 and isinstance(assignments[0].value, ast.Constant)
            and assignments[0].value.value is False, '正式构建要求唯一 UI_PREVIEW = False')
    replacements['main'] = marshal.dumps(codes['main'])
    require(replacements['main'] != archive.extract('main') and len(replacements) == 1 + len(PUBLIC_FILES),
            '必须且只能替换 main 和五个前端文件')
    icon = ROOT / 'source/assets/app-icon.ico'
    snapshot[icon] = _read_file(icon, updater)
    return snapshot, codes, replacements, snapshot[icon], normalized


def _icon_resources(raw, resources):
    require(len(raw) >= 6 and struct.unpack_from('<HHH', raw) == (0, 1, 7), 'ICO 必须包含七个图标帧')
    directory_end = 6 + 16 * 7
    require(len(raw) >= directory_end, 'ICO 目录截断')
    group, replacements, frames, ranges = bytearray(raw[:6]), {}, [], []
    for index, expected in enumerate(ICON_SIZES):
        width, height, colors, reserved, planes, bpp, size, offset = struct.unpack_from(
            '<BBBBHHII', raw, 6 + index * 16)
        require((width or 256, height or 256) == (expected, expected), 'ICO 尺寸或顺序不符')
        require(reserved == 0 and size > 0 and directory_end <= offset < offset + size <= len(raw),
                'ICO 数据长度或偏移越界')
        require(all(offset + size <= start or offset >= end for start, end in ranges), 'ICO 数据范围重叠')
        ranges.append((offset, offset + size))
        identifier = index + 1
        frame = raw[offset:offset + size]
        replacements[(3, identifier, 0)] = frame
        group.extend(struct.pack('<BBBBHHIH', width, height, colors, reserved, planes, bpp, size, identifier))
        frames.append(dict(resource_id=identifier, width=expected, height=expected, size=size, sha256=digest(frame)))
    replacements[(14, 1, 0)] = bytes(group)
    require(set(replacements) == {key for key in resources if key[0] in (3, 14)}, 'ICO 资源 ID 或语言改变')
    require(all(resources[key] != value for key, value in replacements.items()), '终端图标仍含旧图标资源')
    return replacements, frames


def _version_resources(resources, helper, now):
    from PyInstaller.utils.win32 import versioninfo

    versions = set()
    for key, value in resources.items():
        if key[0] == 16:
            info = versioninfo.VSVersionInfo()
            info.fromRaw(value)
            versions.update(string.val for child in info.kids if isinstance(child, versioninfo.StringFileInfo)
                            for table in child.kids for string in table.kids if string.name == 'FileVersion')
    require(versions == {BASE_FILE_VERSION}, '基底 VERSIONINFO 不是已核验的正式 v2.16')
    version = f'{VERSION}.{now.year}.{now.month}{now.day:02d}-{now:%H%M}'
    numeric = (2, 19, now.year, now.month * 100 + now.day)
    replacements = {key: helper._version_resource(value, version, numeric, BASE_FILE_VERSION)
                    for key, value in resources.items() if key[0] == 16}
    require(replacements, 'PE 缺版本资源')
    return replacements, version, numeric


def _patch_resources(bootloader, helper, replacements):
    """原位替换较小资源，禁止 UpdateResource 收缩 .rsrc 后移动 .reloc RVA。"""
    import pefile

    resources, protected, pe_end = helper._pe_snapshot(bootloader)
    require(replacements and all(key[0] in (3, 14, 16) for key in replacements), '禁止修改图标/版本之外的资源')
    patched, seen, spans = bytearray(bootloader), set(), []
    with pefile.PE(data=bootloader) as pe:
        section = pe.get_section_by_rva(pe.OPTIONAL_HEADER.DATA_DIRECTORY[2].VirtualAddress)
        low, high = section.PointerToRawData, section.PointerToRawData + section.SizeOfRawData

        def visit(directory, parents=()):
            for entry in directory.entries:
                key = parents + (str(entry.name) if entry.name is not None else entry.id,)
                if hasattr(entry, 'directory'):
                    visit(entry.directory, key)
                    continue
                if key not in replacements:
                    continue
                require(key not in seen, 'PE 资源标识重复')
                seen.add(key)
                record = entry.data.struct
                start = pe.get_offset_from_rva(record.OffsetToData)
                end, size_field = start + record.Size, record.get_file_offset() + 4
                replacement = replacements[key]
                require(0 < len(replacement) <= record.Size, '新资源超过原槽容量，禁止改变 PE 布局')
                require(low <= start < end <= high and low <= size_field < size_field + 4 <= high,
                        '资源数据或长度字段不在资源节内')
                for begin, stop in ((start, end), (size_field, size_field + 4)):
                    require(all(stop <= old_begin or begin >= old_stop for old_begin, old_stop in spans),
                            '资源数据或长度字段重叠')
                    spans.append((begin, stop))
                require(bootloader[start:end] == resources[key], 'PE 资源映射与快照不符')
                patched[start:end] = replacement + bytes(record.Size - len(replacement))
                struct.pack_into('<I', patched, size_field, len(replacement))

        visit(pe.DIRECTORY_ENTRY_RESOURCE)
    require(seen == set(replacements), '存在未找到的替换资源')
    cursor = 0
    for start, end in sorted(spans):
        require(patched[cursor:start] == bootloader[cursor:start], '资源槽之外的字节发生改变')
        cursor = end
    require(patched[cursor:] == bootloader[cursor:] and len(patched) == len(bootloader), 'PE 布局发生改变')
    patched = bytes(patched)
    resources2, protected2, pe_end2 = helper._pe_snapshot(patched)
    require(resources2 == resources | replacements, '非替换 PE 资源发生改变')
    require(protected2 == protected and pe_end2 == pe_end, 'PE 代码、导入、非资源节或启动字段发生改变')
    return patched


def _write_outputs(payloads):
    created = []
    try:
        for path, value in payloads:
            with path.open('xb') as stream:
                info = os.fstat(stream.fileno())
                created.append((path, info.st_dev, info.st_ino))
                stream.write(value)
    except BaseException:
        for path, device, inode in reversed(created):
            if path.exists():
                info = path.lstat()
                if (info.st_dev, info.st_ino) == (device, inode):
                    path.unlink()
        raise


def build(base, output, *, now=None, signing_key=None, notes=DEFAULT_NOTES):
    from PyInstaller.archive.readers import CArchiveReader, ZlibArchiveReader

    previous = _load('_v219_archive_helpers', ROOT / 'extracted/rebuild_v2151.py')
    previous._environment()
    helper = previous._helpers()
    updater = helper._load_updater()
    commit, status = _git_state()
    require(signing_key is None or not status, '签名构建必须使用已提交的干净源码（含未跟踪文件）')
    require(isinstance(notes, str) and 0 < len(notes.encode('utf-8')) <= 8192, '版本说明无效或过长')
    base = updater._safe_path(base, exists=True)
    output = updater._safe_path(output)
    require(output.name == PACKAGE_NAME and output != base and not output.exists(), '输出必须为新建的标准版本文件名')
    updater._safe_path(output.parent, exists=True, directory=True)
    report_path, manifest_path = output.with_suffix('.build.json'), output.parent / 'latest.json'
    require(not report_path.exists() and not manifest_path.exists(), '禁止覆盖已有构建报告或清单')
    raw = _read_file(base, updater)
    require(digest(raw) == BASE_SHA256, '正式 v2.16 基底 SHA256 不匹配')
    archive = CArchiveReader(str(base))
    require(len(archive.toc) == BASE_ENTRIES, '基底 CArchive 必须为 326 项')
    magic, length, toc_offset, toc_length, pyversion, pylib = struct.unpack(helper.COOKIE, raw[-88:])
    require(magic == helper.MAGIC and pyversion == 313 and pylib.rstrip(b'\0') == b'python313.dll'
            and length == len(raw) - archive._start_offset and toc_offset + toc_length + 88 == length,
            '基底 CArchive 边界、cookie 或 Python 版本不符')
    require(archive.toc['main'][3:] == (1, 's') and archive.toc['PYZ-00.pyz'][3:] == (0, 'z'),
            '基底归档条目类型不符')
    snapshot, codes, replacements, icon_raw, normalized = _sources(archive, updater)
    pyz_raw = archive.extract('PYZ-00.pyz')
    require(pyz_raw[:8] == b'PYZ\0' + importlib.util.MAGIC_NUMBER, 'PYZ 字节码版本与宿主不符')
    bootloader = raw[:archive._start_offset]
    resources, protected, pe_end = helper._pe_snapshot(bootloader)
    require(pe_end == len(bootloader), '基底 PE 存在未预期 overlay')
    icon_replacements, frames = _icon_resources(icon_raw, resources)
    now = now or datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8)))
    version_replacements, version, numeric = _version_resources(resources, helper, now)
    pe_replacements = icon_replacements | version_replacements
    updated_pe = _patch_resources(bootloader, helper, pe_replacements)
    require(updater.pe_version(version) == VERSION, 'PE 发布版本不符')

    with tempfile.TemporaryDirectory(prefix='ugreen-v219-') as folder:
        work = Path(folder)
        pyz_path = work / 'base.pyz'
        pyz_path.write_bytes(pyz_raw)
        pyz = ZlibArchiveReader(str(pyz_path))
        for name in PYZ_SOURCES:
            require(name in pyz.toc and pyz.extract(name) == codes[name], f'未打包的 Python 模块改变：{name}')
        embedded = previous._updater(pyz.extract('updater'), '_v219_embedded_updater')
        require((embedded.PRODUCT, embedded.PUBLIC_KEY, embedded.PE_PRODUCT) ==
                (updater.PRODUCT, updater.PUBLIC_KEY, updater.PE_PRODUCT), '更新产品或信任公钥发生改变')
        require(not helper._dependencies(archive, pyz, {'main': codes['main']}), '新 main 缺依赖，禁止新增模块或 DLL')
        overlay = previous._archive_overlay(raw, archive, replacements, helper)
        candidate_path = work / PACKAGE_NAME
        updated = helper._join_carchive(candidate_path, updated_pe, overlay)
        candidate = candidate_path.read_bytes()
        require(candidate[:updated._start_offset] == updated_pe, '归档回拼改变已验证 PE')
        final_resources, final_protected, final_end = helper._pe_snapshot(candidate[:updated._start_offset])
        require(final_resources == resources | pe_replacements and final_protected == protected
                and final_end == updated._start_offset == archive._start_offset, '最终 PE 完整性校验失败')
        untouched = previous._verify_archive(raw, archive, candidate, updated, replacements)
        require(untouched == BASE_ENTRIES - 1 - len(PUBLIC_FILES) and len(updated.toc) == BASE_ENTRIES and updated.extract('PYZ-00.pyz') == pyz_raw,
                '非替换归档条目或 PYZ 发生改变')
        require(marshal.loads(updated.extract('main')) == codes['main'], 'main 回读与源码不一致')
        info = updater._product_info(candidate_path)
        require(info['FileVersion'] == version, '最终 PE 版本回读失败')
        manifest = dict(product=updater.PRODUCT, version=VERSION, package=f'{VERSION}/{PACKAGE_NAME}',
                        size=len(candidate), sha256=digest(candidate), notes=notes)
        require(_git_state() == (commit, status) and _read_file(base, updater) == raw and
                all(_read_file(path, updater) == value for path, value in snapshot.items()),
                '构建期间 Git、基底或源文件改变')
        if signing_key is not None:
            signer = _load('_v219_release_key', ROOT / 'extracted/release_key.py')
            signer_path = signer.resolve_signing_key(signing_key)
            manifest = helper._sign(manifest, signer_path, updater)
            updater.verify_package(candidate_path, manifest)
        require(_git_state() == (commit, status) and
                all(_read_file(path, updater) == value for path, value in snapshot.items()),
                '签名期间 Git 或源文件改变')
        archive_checks = []
        for name, metadata in archive.toc.items():
            pos, size = metadata[:2]
            pos2, size2 = updated.toc[name][:2]
            before = raw[archive._start_offset + pos:archive._start_offset + pos + size]
            after = candidate[updated._start_offset + pos2:updated._start_offset + pos2 + size2]
            archive_checks.append(dict(name=name, replaced=name in replacements,
                                       compressed_bytes_identical=before == after,
                                       base_sha256=digest(before), sha256=digest(after)))
        report = dict(version=version, release_version=VERSION, numeric_version=numeric,
                      distribution='signed-release-candidate' if signing_key is not None else 'local-manual-review',
                      source_commit=commit, source_dirty=bool(status), source_status=status,
                      signed_manifest=signing_key is not None, base_version='2.16', base_sha256=BASE_SHA256,
                      sha256=digest(candidate), size=len(candidate), entries=BASE_ENTRIES,
                      replaced=sorted(replacements), untouched_compressed_entries=untouched,
                      source_hashes={path.relative_to(ROOT).as_posix(): digest(value) for path, value in snapshot.items()},
                      source_normalized_only=sorted(normalized), main_sha256=digest(replacements['main']),
                      pyz_byte_identical=True, pyz_sha256=digest(pyz_raw),
                      target_dependencies_verified=True, product_public_key_unchanged=True,
                      pe_protected_fields_unchanged=True, pe_layout_unchanged=True,
                      pe_other_resources_unchanged=True, authenticode_present=False,
                      pe_resource_replacements=[list(key) for key in sorted(pe_replacements)], icon_frames=frames,
                      archive_entry_checks=archive_checks,
                      pe_resource_checks=[dict(key=list(key), replaced=key in pe_replacements,
                                               bytes_identical=resources[key] == final_resources[key],
                                               base_sha256=digest(resources[key]), sha256=digest(final_resources[key]))
                                          for key in sorted(resources)],
                      UI_PREVIEW=False, exe_executed=False, published=False, server_written=False)
        payloads = [(output, candidate), (report_path, json.dumps(report, ensure_ascii=False, indent=2).encode('utf-8'))]
        if signing_key is not None:
            payloads.append((manifest_path, updater._json_bytes(manifest)))
        _write_outputs(payloads)
    print(json.dumps({key: value for key, value in report.items()
                      if key not in ('archive_entry_checks', 'pe_resource_checks')}, ensure_ascii=False, indent=2))
    return output


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--signing-key', type=Path, help='原发布私钥；须与生产公钥匹配且源码干净')
    parser.add_argument('--notes-file', type=Path, help='UTF-8 版本说明；默认使用 v2.19 更新日志')
    args = parser.parse_args(argv)
    notes = args.notes_file.read_text(encoding='utf-8-sig') if args.notes_file else DEFAULT_NOTES
    build(args.base, args.output, signing_key=args.signing_key, notes=notes)


if __name__ == '__main__':
    main()

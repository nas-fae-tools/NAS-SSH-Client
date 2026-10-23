"""正式 2.15.1 最小手术重建；仅生成手动升级产物，不部署、不执行 EXE。"""
from __future__ import annotations

import argparse
import ast
import datetime
import hashlib
import importlib.util
import json
import marshal
from pathlib import Path
import struct
import sys
import tempfile
import types
import zlib

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / 'source'
BASE_SHA256 = '558ef0495f052aeb79013691d429d7085027c51915ea63a00be74aeb7b5fae74'
BASE_ENTRIES = 326
VERSION = '2.15.1'
PACKAGE_NAME = f'ugreen-NAS-SSH-Client-v{VERSION}.exe'
APP_ENTRY = r'public\js\app.js'
PYZ_MODULES = ('updater', 'update_runtime')
DEFAULT_NOTES = ('v2.15.1（仅手动升级）\n'
                 '修复启动更新检查状态跟随与更新提示；支持补丁版本识别、校验及安全交接。\n'
                 '旧版公共 latest 保持 2.15；后续正式版本使用 2.16/2.17。')


class RebuildError(ValueError):
    """基底、环境或静态验证不符合授权约束。"""


def require(condition, message):
    if not condition:
        raise RebuildError(message)


def _load_file(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _helpers():
    return _load_file('_v2151_helpers', ROOT / 'extracted/rebuild_v210.py')


def _updater(code, name):
    # 仅执行已核验 updater 的标准库定义，不执行 main、GUI、助手或网络入口。
    module = types.ModuleType(name)
    module.__file__ = 'updater.py'
    exec(code, module.__dict__)
    return module


def _environment():
    import PyInstaller
    require(__debug__, '禁止使用 python -O')
    require(sys.platform == 'win32', '正式 PE 构建必须使用 Windows')
    require(sys.version_info[:2] == (3, 13), '必须使用 Python 3.13')
    require(PyInstaller.__version__ == '6.11.1', '必须使用 PyInstaller 6.11.1')


def _paths(base, output_dir):
    from_updater = _load_file('_v2151_path_checks', SOURCE / 'updater.py')
    base = from_updater._safe_path(base, exists=True)
    output_dir = from_updater._safe_path(output_dir, directory=True)
    require(not output_dir.exists(), '输出目录必须不存在，禁止覆盖或复用')
    require(output_dir.parent.is_dir(), '输出父目录必须已存在')
    require(not base.is_relative_to(output_dir), '输出目录不得包含只读基底')
    return base, output_dir


def _sources():
    paths = {name: SOURCE / f'{name}.py' for name in ('main', *PYZ_MODULES)}
    texts = {name: path.read_text(encoding='utf-8-sig') for name, path in paths.items()}
    tree = ast.parse(texts['main'])
    preview_writes = [node for node in ast.walk(tree) if isinstance(node, ast.Name)
                      and isinstance(node.ctx, ast.Store) and node.id == 'UI_PREVIEW']
    preview = [node for node in tree.body if isinstance(node, ast.Assign)
               and any(isinstance(t, ast.Name) and t.id == 'UI_PREVIEW' for t in node.targets)]
    require(len(preview_writes) == len(preview) == 1 and
            isinstance(preview[0].value, ast.Constant) and preview[0].value.value is False,
            '只允许 UI_PREVIEW = False 的真实正式模式')
    codes = {name: compile(text, name + '.py', 'exec') for name, text in texts.items()}
    app_path = SOURCE / 'public/js/app.js'
    app = app_path.read_bytes()
    app_text = app.decode('utf-8')
    require(all(anchor in app_text for anchor in (
        'shouldFollowUpdateStatus', 'updateStartupDeadline', 'startup_check', 'showUpdateNotice')),
        'app.js 缺最新启动跟随逻辑')
    helper = _helpers()
    require({'pe_version', 'UpdateRuntime', 'write_health', 'run_helper'} <= helper._facts(codes['main'])[0],
            'main 缺补丁版本显示或更新入口')
    require({'pe_version', '_startup_check'} <= helper._facts(codes['update_runtime'])[0],
            'update_runtime 缺补丁版本或启动检查状态')
    paths['public/js/app.js'] = app_path
    hashes = {name: hashlib.sha256(path.read_bytes()).hexdigest() for name, path in paths.items()}
    return codes, app, hashes


def _legacy_compatibility(old, new):
    require((old.PRODUCT, old.PUBLIC_KEY, old.PE_PRODUCT) ==
            (new.PRODUCT, new.PUBLIC_KEY, new.PE_PRODUCT), '禁止改变产品或既有信任公钥')
    require(old.parse_version('2.15') == (2, 15), '基底更新器不是预期正式协议')
    try:
        old.parse_version(VERSION)
    except old.UpdateError:
        pass
    else:
        raise RebuildError('基底更新器未严格拒绝三段版本，需重新审查兼容保护')
    require(new.parse_version(VERSION) == (2, 15, 1), '新更新器不支持补丁版本')
    require(new.parse_version('2.15') < new.parse_version(VERSION) <
            new.parse_version('2.16') < new.parse_version('2.17'), '未来两段版本排序不正确')
    return dict(base_embedded_updater_rejects_patch=True, old_2_15_online_compatible=False,
                manual_only=True, public_latest_unchanged=True, server_written=False)


def _version_patch(boot, helper, now=None):
    from PyInstaller.utils.win32 import versioninfo
    now = now or datetime.datetime.now()
    version = f'{VERSION}.{now:%Y%m%d-%H%M}'
    numeric = (2, 15, 1, now.month * 100 + now.day)
    resources, protected, end = helper._pe_snapshot(boot)
    versions = set()
    for key, raw in resources.items():
        if key[0] == 16:
            info = versioninfo.VSVersionInfo()
            info.fromRaw(raw)
            versions.update(s.val for child in info.kids if isinstance(child, versioninfo.StringFileInfo)
                            for table in child.kids for s in table.kids if s.name == 'FileVersion')
    require(versions == {'2.15.2026.1023-1242'}, 'PE 基底不是已授权的正式 2.15')
    replacements = {key: helper._version_resource(raw, version, numeric, next(iter(versions)))
                    for key, raw in resources.items() if key[0] == 16}
    require(replacements, 'PE 缺版本资源')
    with tempfile.TemporaryDirectory(prefix='v2151-pe-') as directory:
        path = Path(directory) / 'bootloader.exe'
        path.write_bytes(boot[:end])
        helper._update_pe_resources(path, replacements)
        updated = path.read_bytes()
    resources2, protected2, end2 = helper._pe_snapshot(updated)
    require(resources2 == resources | replacements and protected2 == protected and end2 == len(updated),
            'PE 更新改变非版本资源、导入、启动字段或非资源节')
    return updated + boot[end:], version, numeric


def _archive_overlay(raw, archive, replacements, helper):
    magic, length, toc_offset, toc_length, pyversion, pylib = struct.unpack(helper.COOKIE, raw[-88:])
    require(magic == helper.MAGIC and length == len(raw) - archive._start_offset and
            toc_offset + toc_length + 88 == length, '基底 cookie/TOC 边界异常')
    require(pyversion == 313 and pylib.rstrip(b'\0') == b'python313.dll', '目标必须为 Python 3.13')
    toc = raw[archive._start_offset + toc_offset:archive._start_offset + toc_offset + toc_length]
    parts, entries, cursor, offset = [], [], 0, 0
    seen = set()
    while cursor < len(toc):
        require(cursor + 18 <= len(toc), 'TOC 头截断')
        size, pos, compressed, uncompressed, flag, kind = struct.unpack('!IIIIBc', toc[cursor:cursor + 18])
        require(size >= 18 and cursor + size <= len(toc) and pos + compressed <= toc_offset,
                'TOC 条目越界')
        name = toc[cursor + 18:cursor + size].rstrip(b'\0').decode('utf-8')
        require(name not in seen, 'TOC 重复条目')
        seen.add(name)
        blob = raw[archive._start_offset + pos:archive._start_offset + pos + compressed]
        if name in replacements:
            value = replacements[name]
            blob = zlib.compress(value, 9) if flag else value
            uncompressed = len(value)
        parts.append(blob)
        entries.append(struct.pack('!IIIIBc', size, offset, len(blob), uncompressed, flag, kind) +
                       toc[cursor + 18:cursor + size])
        offset += len(blob)
        cursor += size
    require(set(replacements) <= seen, '禁止新增 CArchive 条目')
    toc2 = b''.join(entries)
    return b''.join(parts) + toc2 + struct.pack(helper.COOKIE, magic, offset + len(toc2) + 88,
                                               offset, len(toc2), pyversion, pylib)


def _verify_archive(raw, ar, candidate, ar2, replacements):
    require(list(ar2.toc) == list(ar.toc) and ar2.options == ar.options, '归档条目顺序或运行选项改变')
    untouched = 0
    for name, metadata in ar.toc.items():
        require(ar2.toc[name][3:] == metadata[3:], f'归档压缩标记/类型改变：{name}')
        if name in replacements:
            require(ar2.extract(name) == replacements[name], f'替换条目回读失败：{name}')
        else:
            pos, size = metadata[:2]
            pos2, size2 = ar2.toc[name][:2]
            require(metadata[1:] == ar2.toc[name][1:] and
                    raw[ar._start_offset + pos:ar._start_offset + pos + size] ==
                    candidate[ar2._start_offset + pos2:ar2._start_offset + pos2 + size2],
                    f'非替换条目原始压缩字节改变：{name}')
            untouched += 1
    return untouched


def _verify_pyz(raw, old, updated, new, codes):
    require(list(old.toc) == list(new.toc), 'PYZ 模块集合或顺序改变')
    untouched = 0
    for name, (kind, pos, size) in old.toc.items():
        kind2, pos2, size2 = new.toc[name]
        require(kind2 == kind, f'PYZ 类型改变：{name}')
        if name in PYZ_MODULES:
            require(new.extract(name) == codes[name],
                    f'PYZ 替换模块回读失败：{name}')
        else:
            require(raw[pos:pos + size] == updated[pos2:pos2 + size2], f'PYZ 原始压缩字节改变：{name}')
            untouched += 1
    return untouched


def rebuild(base, output_dir, signing_key=None, *, notes=DEFAULT_NOTES, now=None):
    from PyInstaller.archive.readers import CArchiveReader, ZlibArchiveReader
    _environment()
    base, output_dir = _paths(base, output_dir)
    require(isinstance(notes, str) and len(notes.encode('utf-8')) <= 8192, '版本说明无效或过长')
    helper = _helpers()
    raw = base.read_bytes()
    require(hashlib.sha256(raw).hexdigest() == BASE_SHA256, '正式 2.15 基底 SHA256 不匹配；禁止使用 2.14')
    report_path = base.with_suffix('.build.json')
    base_report_raw = report_path.read_bytes()
    base_report = json.loads(base_report_raw)
    require(base_report['sha256'] == BASE_SHA256 and base_report['entries'] == BASE_ENTRIES and
            base_report['size'] == len(raw) and base_report['preview'] is False,
            '基底 build report 与正式基底不一致')
    latest_path = base.parent / 'latest.json'
    latest_raw = latest_path.read_bytes()
    base_manifest = json.loads(latest_raw)
    ar = CArchiveReader(str(base))
    require(len(ar.toc) == BASE_ENTRIES, '正式 2.15 基底应为 326 条目')
    require(ar.toc['main'][3:] == (1, 's') and ar.toc['PYZ-00.pyz'][3:] == (0, 'z') and
            APP_ENTRY in ar.toc, '基底关键条目或压缩标记异常')
    codes, app, hashes = _sources()
    new_updater = _updater(codes['updater'], '_v2151_current_updater')
    raw_pyz = ar.extract('PYZ-00.pyz')
    require(raw_pyz[:8] == b'PYZ\0' + importlib.util.MAGIC_NUMBER, '基底 PYZ magic 与 Python 不符')
    # 成功校验全部中间产物后才以独占方式创建最终输出目录。
    with tempfile.TemporaryDirectory(prefix='v2151-build-') as directory:
        work = Path(directory)
        old_path = work / 'base.pyz'
        old_path.write_bytes(raw_pyz)
        pyz = ZlibArchiveReader(str(old_path))
        require(set(PYZ_MODULES) <= set(pyz.toc), '基底缺更新器模块，禁止扩大手术范围')
        old_updater = _updater(pyz.extract('updater'), '_v2151_base_updater')
        compatibility = _legacy_compatibility(old_updater, new_updater)
        require(base_manifest['version'] == '2.15', '旧公共清单必须保持 2.15')
        old_updater.verify_package(base, base_manifest)
        additions = helper._dependencies(ar, pyz, codes)
        require(not additions, '目标缺依赖；禁止补入模块或宿主 DLL')
        replacement_codes = {name: codes[name] for name in PYZ_MODULES}
        updated_pyz = helper._rebuild_pyz(raw_pyz, pyz, replacement_codes, {})
        boot, version, numeric = _version_patch(raw[:ar._start_offset], helper, now)
        require(new_updater.pe_version(version) == VERSION, 'PE 版本不符合 patch 约定')
        replacements = {'main': marshal.dumps(codes['main']), APP_ENTRY: app, 'PYZ-00.pyz': updated_pyz}
        overlay = _archive_overlay(raw, ar, replacements, helper)
        candidate = work / PACKAGE_NAME
        ar2 = helper._join_carchive(candidate, boot, overlay)
        candidate_raw = candidate.read_bytes()
        require(candidate_raw[:ar2._start_offset] == boot, '回拼改变已验证 PE')
        untouched = _verify_archive(raw, ar, candidate_raw, ar2, replacements)
        new_path = work / 'verified.pyz'
        new_path.write_bytes(ar2.extract('PYZ-00.pyz'))
        pyz2 = ZlibArchiveReader(str(new_path))
        pyz_untouched = _verify_pyz(raw_pyz, pyz, updated_pyz, pyz2, codes)
        embedded = _updater(pyz2.extract('updater'), '_v2151_verified_updater')
        require((embedded.PRODUCT, embedded.PUBLIC_KEY) == (old_updater.PRODUCT, old_updater.PUBLIC_KEY),
                '最终包信任链改变')
        manifest = dict(product=embedded.PRODUCT, version=VERSION, package=f'{VERSION}/{PACKAGE_NAME}',
                        size=len(candidate_raw), sha256=hashlib.sha256(candidate_raw).hexdigest(), notes=notes)
        key_module = _load_file('_v2151_release_key', ROOT / 'extracted/release_key.py')
        key_path = key_module.resolve_signing_key(signing_key, public_key=embedded.PUBLIC_KEY)
        manifest = helper._sign(manifest, key_path, embedded)
        embedded.verify_manifest(manifest)
        embedded.verify_package(candidate, manifest)
        info = embedded._product_info(candidate)
        require(info['FileVersion'] == version, '最终 PE FileVersion 回读不一致')
        require(not helper._dependencies(ar2, pyz2, codes), '最终包缺目标依赖')
        require(base.read_bytes() == raw and latest_path.read_bytes() == latest_raw and
                report_path.read_bytes() == base_report_raw, '只读基底或旧公共清单发生变化')
        require(_sources()[2] == hashes, '构建期间源码改变，拒绝输出不一致产物')
        report = dict(version=version, release_version=VERSION, numeric_version=numeric,
                      preview=False, UI_PREVIEW=False, base_sha256=BASE_SHA256,
                      sha256=manifest['sha256'], size=manifest['size'], entries=len(ar2.toc),
                      replaced=list(replacements), pyz_replaced=list(PYZ_MODULES),
                      untouched_compressed_entries=untouched, untouched_pyz_compressed_modules=pyz_untouched,
                      source_hashes=hashes, python_version=sys.version, pyinstaller_version='6.11.1',
                      replacement_readback_verified=True, target_dependencies_verified=True,
                      pe_protected_fields_unchanged=True, pe_nonversion_resources_unchanged=True,
                      authenticode_present=False, signed_manifest_verified=True, verify_package_passed=True,
                      base_signed_package_verified=True, product_public_key_unchanged=True,
                      old_public_latest_sha256=hashlib.sha256(latest_raw).hexdigest(),
                      **compatibility)
        output_dir.mkdir(exist_ok=False)
        for name, value in ((PACKAGE_NAME, candidate_raw),
                            ('latest.json', json.dumps(manifest, ensure_ascii=False, separators=(',', ':')).encode('utf-8')),
                            (Path(PACKAGE_NAME).with_suffix('.build.json').name,
                             json.dumps(report, ensure_ascii=False, indent=2).encode('utf-8'))):
            with (output_dir / name).open('xb') as stream:
                stream.write(value)
    return output_dir / PACKAGE_NAME, output_dir / 'latest.json', report


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, '参数无效；使用 --base、--output-dir、可选 --signing-key 和 --notes-file。\n')


def main(argv=None):
    parser = _Parser(description=__doc__)
    parser.add_argument('--base', required=True, type=Path)
    parser.add_argument('--output-dir', required=True, type=Path)
    parser.add_argument('--signing-key', type=Path, help='只读原发布私钥；默认使用 release_key 安全定位')
    parser.add_argument('--notes-file', type=Path, help='UTF-8 版本说明文件')
    args = parser.parse_args(argv)
    try:
        notes = args.notes_file.read_text(encoding='utf-8-sig') if args.notes_file else DEFAULT_NOTES
        _, _, report = rebuild(args.base, args.output_dir, args.signing_key, notes=notes)
    except (OSError, ValueError, ImportError, AssertionError) as exc:
        parser.exit(1, f'重建失败：{exc}\n')
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

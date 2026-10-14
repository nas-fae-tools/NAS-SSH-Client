"""v2.10：继承正式 v2.09 EXE 的局域网签名在线更新手术重建。

只编译 main、ssh_core、updater 及确实缺失的纯 Python 标准库；继承全部 DLL、
bootloader、未替换 CArchive 条目与 PYZ 模块的原始压缩字节。前端更新集成 app.js，
替换归档内所有存在对应源码的 public 文件。保留 v2.09 的全部历史增量断言。
PYZ 外层 flag=0，main 为 zlib(marshal)。先分离 PE 与 CArchive，再重建 VERSIONINFO
字符串及固定数值版本；验证其它资源、导入表和非资源节不变，最后回拼归档原字节。
签名密钥可选，必须匹配 updater.PUBLIC_KEY；缺私钥只能输出 latest.unsigned.json。
本脚本不重新打包、不部署、不启动 GUI、不连接 NAS/VPS，不合入 main。
运行环境：Python 3.13 与 PyInstaller 6.11.1，隔离 site-packages 由 PYTHONPATH 提供。
"""
from __future__ import annotations

import argparse
import ast
import base64
import datetime
import dis
import hashlib
import importlib.util
import io
import json
import marshal
import os
from pathlib import Path
import re
import struct
import sys
import sysconfig
import tempfile
import types
import zipfile
import zlib

ROOT = Path(__file__).resolve().parents[1]
SOURCE_DIR = ROOT / 'source'
BASE_SHA256 = 'f0bade0e13c0de062e8d4076586e8ad65cb04f452091147b115b3ca0110dd6d8'
VERSION = '2.10'
PACKAGE_NAME = 'ugreen-NAS-SSH-Client-v2.10.exe'
DEFAULT_NOTES = '新增仅局域网的签名在线更新、下载校验与安全交接；保留历史功能，优化退出生命周期。'
COOKIE = '!8sIIII64s'
MAGIC = b'MEI\x0c\x0b\n\x0b\x0e'
FIELDS = ('product', 'version', 'package', 'size', 'sha256', 'notes')


class RebuildError(ValueError):
    """重建约束或静态验证失败。"""


def _require(condition, message):
    if not condition:
        raise RebuildError(message)


def _load_updater():
    # 不导入 main，不触发 webview、端口或配置写入。
    spec = importlib.util.spec_from_file_location('_v210_updater', SOURCE_DIR / 'updater.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _walk(code):
    yield code
    for value in code.co_consts:
        if isinstance(value, types.CodeType):
            yield from _walk(value)


def _facts(code):
    names, strings = set(), set()
    for item in _walk(code):
        names.add(item.co_name)
        names.update(item.co_names)
        names.update(item.co_varnames)
        for constant in item.co_consts:
            if isinstance(constant, str):
                strings.add(constant)
    return names, strings


def _imports(code):
    result = set()
    for item in _walk(code):
        instructions = list(dis.get_instructions(item))
        for index, instruction in enumerate(instructions):
            if instruction.opname != 'IMPORT_NAME' or not instruction.argval:
                continue
            parent = instruction.argval
            result.add(parent)
            for following in instructions[index + 1:]:
                if following.opname == 'IMPORT_FROM':
                    result.add(parent + '.' + following.argval)
                elif following.opname not in ('STORE_NAME', 'STORE_FAST', 'STORE_GLOBAL'):
                    break
    return result


def _standard_modules(archive):
    library = zipfile.ZipFile(io.BytesIO(archive.extract('base_library.zip')))
    modules = set()
    for filename in library.namelist():
        if filename.endswith('.pyc'):
            name = filename[:-4].replace('/', '.').replace('\\', '.')
            modules.add(name.removesuffix('.__init__'))
    return modules


def _dependencies(archive, pyz, replacements):
    """校验实际导入闭包；只补纯标准库，绝不混入宿主签名库/DLL。"""
    present = set(pyz.toc) | _standard_modules(archive) | set(sys.builtin_module_names)
    # 冻结 stdlib 是目标 CPython 的一部分；其它缺失模块必须显式补齐或失败。
    binary_names = set()
    for name, metadata in archive.toc.items():
        if metadata[4] == 'b' and name.lower().endswith('.pyd'):
            normalized = name.replace('\\', '/').split('.')[0].replace('/', '.')
            binary_names.add(normalized)
    present |= binary_names
    stdlib = Path(sysconfig.get_path('stdlib')).resolve()
    queue = list(set().union(*(_imports(code) for code in replacements.values())))
    # serialization.ssh 的 bcrypt 是有 ImportError 守卫的可选加密 SSH 私钥功能，
    # 与本协议 DER SPKI / ECDSA 验签无关；不把它误报为签名必需依赖。
    optional = set()
    ssh_serialization = pyz.extract('cryptography.hazmat.primitives.serialization.ssh')
    optional_names, optional_strings = _facts(ssh_serialization)
    if {'ImportError', '_bcrypt_supported', '_bcrypt_kdf'} <= optional_names and 'Need bcrypt module' in optional_strings:
        optional.update(('bcrypt', 'bcrypt.kdf'))
    checked = set()
    added = {}
    while queue:
        name = queue.pop()
        if name in checked or name in optional:
            continue
        parent = name.rpartition('.')[0]
        if parent and parent.split('.')[0] in sys.stdlib_module_names:
            import importlib
            try:
                parent_module = importlib.import_module(parent)
            except ImportError:
                parent_module = None
            if parent_module is not None and hasattr(parent_module, name.rpartition('.')[2]):
                if not isinstance(getattr(parent_module, name.rpartition('.')[2]), types.ModuleType):
                    continue
        if parent and parent not in present and parent not in replacements and parent not in checked:
            queue.extend((name, parent))
            continue
        checked.add(name)
        # from module import attribute 不一定表示子模块，只在父包场景要求子模块存在。
        if name in present or name in replacements or name in added:
            if name.startswith('cryptography') and name in pyz.toc:
                queue.extend(_imports(pyz.extract(name)))
            continue
        parent = name.rpartition('.')[0]
        if parent and parent in replacements:
            if name.rpartition('.')[2] in _facts(replacements[parent])[0]:
                continue
            raise RebuildError(f'新增模块未提供导入属性：{name}')
        if parent and parent in present:
            try:
                parent_code = pyz.extract(parent) if parent in pyz.toc else None
                parent_type = pyz.toc[parent][0] if parent in pyz.toc else (
                    added[parent][0] if parent in added else
                    int((stdlib.joinpath(*parent.split('.')) / '__init__.py').is_file()))
            except KeyError:
                parent_code, parent_type = None, 0
            if parent_type != 1:
                continue
            if parent_code and name.rpartition('.')[2] in _facts(parent_code)[0]:
                continue
            if parent.split('.')[0] in sys.stdlib_module_names:
                import importlib
                if hasattr(importlib.import_module(parent), name.rpartition('.')[2]):
                    continue
        # 标准库定位不执行第三方包初始化；从文件系统找源码。
        relative = Path(*name.split('.'))
        source = stdlib / relative.with_suffix('.py')
        is_package = False
        if not source.is_file():
            source = stdlib / relative / '__init__.py'
            is_package = True
        if source.is_file() and source.resolve().is_relative_to(stdlib) and not name.startswith('cryptography'):
            code = compile(source.read_text(encoding='utf-8-sig'), str(relative) + '.py', 'exec')
            added[name] = (1 if is_package else 0, code)
            present.add(name)
            queue.extend(_imports(code))
            if parent and parent not in present:
                queue.append(parent)
            continue
        spec = importlib.util.find_spec(name) if name.split('.')[0] in sys.stdlib_module_names else None
        if spec is not None and spec.origin == 'frozen':
            # stat/os 等冻结库通常已经在 base_library.zip；无需宿主字节码。
            present.add(name)
            continue
        raise RebuildError(f'基底缺依赖 {name}；不能从宿主混入扩展/DLL，请先核对目标环境')
    for name in ('secrets', 'ipaddress', 'stat', 'shutil', 'subprocess', 'threading',
                 'cryptography.exceptions', 'cryptography.hazmat.primitives.hashes',
                 'cryptography.hazmat.primitives.serialization',
                 'cryptography.hazmat.primitives.asymmetric.ec',
                 'cryptography.hazmat.primitives.asymmetric.utils'):
        _require(name in present, f'更新依赖缺失：{name}')
    _require('cryptography.hazmat.bindings._rust' in binary_names, '签名库 _rust.pyd 缺失')
    print(f'[依赖] 已核对更新器导入及签名库；补充标准库：{sorted(added)}')
    return added


def _rebuild_pyz(raw, pyz, replacements, additions):
    # 不经 ZlibArchiveWriter 重编所有模块，未修改模块连压缩字节也保持原样。
    result = bytearray(raw[:17])
    toc = []
    for name, (kind, offset, length) in pyz.toc.items():
        blob = zlib.compress(marshal.dumps(replacements[name]), 6) if name in replacements else raw[offset:offset + length]
        _require(len(blob) > 0, f'空 PYZ 条目：{name}')
        toc.append((name, (kind, len(result), len(blob))))
        result.extend(blob)
    for name, (kind, code) in additions.items():
        _require(name not in pyz.toc, f'重复 PYZ 新条目：{name}')
        blob = zlib.compress(marshal.dumps(code), 6)
        toc.append((name, (kind, len(result), len(blob))))
        result.extend(blob)
    toc_offset = len(result)
    result.extend(marshal.dumps(toc))
    struct.pack_into('!i', result, 8, toc_offset)
    return bytes(result)


def _historical_checks(ar2, pyz2, main_src, ssh_src):
    """只执行上一代验证块，绝不执行其硬编码构建/部署/版本 patch。

    原断言逐项继承；唯一剔除固定 325 条目的断言，改用本代实际条目集合校验。
    临时 PYZ 写入逻辑以已打开的隔离 pyz2 替代，历史脚本本身不修改。
    """
    history = (Path(__file__).with_name('rebuild_v209.py')).read_text(encoding='utf-8')
    block = history.split('# ---- 4. 验证 ----', 1)[1].split('\nmismatch = 0', 1)[0]
    tree = ast.parse(block)
    retained = []
    skipped = 0
    for node in tree.body:
        text = ast.get_source_segment(block, node)
        if isinstance(node, ast.Assert) and 'len(ar2.toc) == 325' in text:
            skipped += 1
            continue
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id in
                                               ('ar2', 'PYZ_VERIFY', 'pyz2') for t in node.targets):
            continue
        if isinstance(node, ast.Expr) and 'open(PYZ_VERIFY' in text:
            continue
        retained.append(node)
    _require(skipped == 1, '历史验证块结构变更，需审查条目断言')
    count = sum(isinstance(node, ast.Assert) for node in ast.walk(ast.Module(body=retained, type_ignores=[])))
    _require(count >= 392, '历史增量断言意外减少')
    context = dict(ar2=ar2, pyz2=pyz2, main_src=main_src, ssh_src=ssh_src,
                   SOURCE_DIR=str(SOURCE_DIR), os=os, marshal=marshal, types=types, re=re)
    exec(compile(ast.Module(body=retained, type_ignores=[]), 'v209_historical_checks', 'exec'), context)
    print(f'[历史验证] 保留 {count} 条增量断言')


def _pe_snapshot(raw):
    """按资源标识与 RVA 校验，允许资源更新导致磁盘布局改变。"""
    import pefile
    with pefile.PE(data=raw) as pe:
        _require(pe.OPTIONAL_HEADER.DATA_DIRECTORY[4].Size == 0, '拒绝修改带 Authenticode 签名的 PE')
        resources = {}

        def visit(directory, parents=()):
            for entry in directory.entries:
                key = parents + (str(entry.name) if entry.name is not None else entry.id,)
                if hasattr(entry, 'directory'):
                    visit(entry.directory, key)
                else:
                    data = entry.data.struct
                    offset = pe.get_offset_from_rva(data.OffsetToData)
                    blob = raw[offset:offset + data.Size]
                    _require(len(key) == 3 and len(blob) == data.Size, 'PE 资源结构或长度异常')
                    _require(key not in resources, 'PE 资源标识重复')
                    resources[key] = blob

        _require(hasattr(pe, 'DIRECTORY_ENTRY_RESOURCE'), 'PE 缺资源目录')
        visit(pe.DIRECTORY_ENTRY_RESOURCE)
        resource_rva = pe.OPTIONAL_HEADER.DATA_DIRECTORY[2].VirtualAddress
        resource_section = pe.get_section_by_rva(resource_rva)
        _require(resource_section is not None, '资源目录不在有效节内')
        sections = []
        for section in pe.sections:
            _require(section.PointerToRawData + section.SizeOfRawData <= len(raw), 'PE 节数据截断')
            if section is not resource_section:
                sections.append((section.Name, section.VirtualAddress, section.Misc_VirtualSize,
                                 section.Characteristics, section.get_data()))
        imports = tuple((item.dll, tuple((symbol.name, symbol.ordinal, symbol.address)
                        for symbol in item.imports)) for item in getattr(pe, 'DIRECTORY_ENTRY_IMPORT', []))
        delay_imports = tuple((item.dll, tuple((symbol.name, symbol.ordinal, symbol.address)
                              for symbol in item.imports))
                              for item in getattr(pe, 'DIRECTORY_ENTRY_DELAY_IMPORT', []))
        header_fields = ('Magic', 'AddressOfEntryPoint', 'ImageBase', 'SectionAlignment', 'FileAlignment',
                         'Subsystem', 'DllCharacteristics', 'SizeOfCode', 'SizeOfUninitializedData',
                         'SizeOfStackReserve', 'SizeOfStackCommit', 'SizeOfHeapReserve', 'SizeOfHeapCommit')
        protected = (pe.FILE_HEADER.Machine, pe.FILE_HEADER.Characteristics,
                     tuple(getattr(pe.OPTIONAL_HEADER, name) for name in header_fields),
                     tuple((d.VirtualAddress, d.Size) for i, d in enumerate(pe.OPTIONAL_HEADER.DATA_DIRECTORY)
                           if i != 2), tuple(sections), imports, delay_imports)
        end = pe.get_overlay_data_start_offset() or len(raw)
        return resources, protected, end


def _version_resource(raw, new_version, numeric, old_version=None):
    from PyInstaller.utils.win32 import versioninfo
    info = versioninfo.VSVersionInfo()
    info.fromRaw(raw)
    _require(info.ffi.sig == 0xFEEF04BD, 'VS_FIXEDFILEINFO 签名异常')
    found = set()
    for child in info.kids:
        if isinstance(child, versioninfo.StringFileInfo):
            for table in child.kids:
                keys = set()
                for string in table.kids:
                    if string.name in ('FileVersion', 'ProductVersion'):
                        if old_version is not None and string.name == 'FileVersion':
                            _require(string.val == old_version, '不同语言的 FileVersion 与基底不一致')
                        string.val = new_version
                        keys.add(string.name)
                _require(keys == {'FileVersion', 'ProductVersion'}, '版本 StringTable 缺版本字段')
                found.update(keys)
    _require(found == {'FileVersion', 'ProductVersion'}, 'VERSIONINFO 缺字符串版本')
    _require(len(numeric) == 4 and all(0 <= value <= 65535 for value in numeric), '固定数值版本超出 WORD 范围')
    info.ffi.fileVersionMS = info.ffi.productVersionMS = (numeric[0] << 16) | numeric[1]
    info.ffi.fileVersionLS = info.ffi.productVersionLS = (numeric[2] << 16) | numeric[3]
    rebuilt = info.toRaw()
    verified = versioninfo.VSVersionInfo()
    verified.fromRaw(rebuilt)
    _require(verified.ffi.fileVersionMS == verified.ffi.productVersionMS == (numeric[0] << 16) | numeric[1] and
             verified.ffi.fileVersionLS == verified.ffi.productVersionLS == (numeric[2] << 16) | numeric[3],
             '重建 VERSIONINFO 固定数值版本不一致')
    _require(all(string.val == new_version for child in verified.kids
                 if isinstance(child, versioninfo.StringFileInfo) for table in child.kids
                 for string in table.kids if string.name in ('FileVersion', 'ProductVersion')),
             '重建 VERSIONINFO 字符串版本不一致')
    return rebuilt


def _update_pe_resources(path, replacements):
    # delete=False 保留其它资源；仅对分离后的临时 PE 调用，归档绝不交给 Windows。
    from PyInstaller.utils.win32.versioninfo import win32api
    handle = win32api.BeginUpdateResource(str(path), False)
    try:
        for (kind, name, language), raw in replacements.items():
            win32api.UpdateResource(handle, kind, name, raw, language)
    except BaseException:
        win32api.EndUpdateResource(handle, True)
        raise
    else:
        win32api.EndUpdateResource(handle, False)


def _version_patch(bootloader, old_version, now=None):
    """只更新分离的 PE，返回可变长度 bootloader 和完整日期版本。"""
    _require(os.name == 'nt', 'PE 资源更新必须在 Windows 上执行')
    _require(re.fullmatch(r'2\.09\.2026\.\d{3,4}-\d{4}', old_version), '基底不是正式 2.09 字符串版本')
    now = now or datetime.datetime.now()
    _require(now.year == 2026, '当前年份与用户授权版本格式不同，需重新确认')
    new_version = f'2.10.{now.year}.{now.month}{now.day:02d}-{now:%H%M}'
    numeric = (2, 10, now.year, now.month * 100 + now.day)
    resources, protected, pe_end = _pe_snapshot(bootloader)
    replacements = {key: _version_resource(raw, new_version, numeric, old_version)
                    for key, raw in resources.items() if key[0] == 16}
    _require(replacements, '基底缺 VERSIONINFO')
    # PE 与 CArchive 间的对齐/附加字节也备份，不能让 UpdateResource 截掉。
    prefix_overlay = bootloader[pe_end:]
    with tempfile.TemporaryDirectory(prefix='v210-version-') as directory:
        path = Path(directory) / 'bootloader.exe'
        path.write_bytes(bootloader[:pe_end])
        _update_pe_resources(path, replacements)
        updated = path.read_bytes()
    updated_resources, updated_protected, updated_end = _pe_snapshot(updated)
    _require(updated_resources == (resources | replacements), 'VERSIONINFO 更新改变了其它 PE 资源')
    _require(updated_protected == protected, 'VERSIONINFO 更新改变了 PE 导入/非资源节/启动字段')
    _require(updated_end == len(updated), '资源更新产生了意外 PE overlay')
    patched = updated + prefix_overlay
    print(f'[版本] {old_version} -> {new_version}；固定数值 {numeric}；PE {len(bootloader)} -> {len(patched)} 字节')
    return patched, new_version


def _join_carchive(destination, bootloader, overlay):
    """cookie 的长度/TOC 偏移相对归档起点，不随 PE 长度变化而改写。"""
    from PyInstaller.archive.readers import CArchiveReader
    _require(len(overlay) >= struct.calcsize(COOKIE), 'CArchive overlay 截断')
    magic, length, toc_offset, toc_length, _, _ = struct.unpack(COOKIE, overlay[-88:])
    _require(magic == MAGIC and length == len(overlay) and toc_offset + toc_length + 88 == length,
             'CArchive cookie/TOC 边界异常')
    destination.write_bytes(bootloader + overlay)
    reader = CArchiveReader(str(destination))
    _require(reader._start_offset == len(bootloader), '新 PE 长度与 CArchiveReader 起点不一致')
    _require(destination.read_bytes()[reader._start_offset:] == overlay, '回拼损坏原 CArchive overlay')
    return reader


def update_version_resource(base, destination, now=None):
    """供主代理静态调用：只升级 PE 版本，完整保留原 CArchive/PYZ，不执行 EXE。

    base 只读；destination 必须不存在。无需 main/前端已接入更新器。
    """
    from PyInstaller.archive.readers import CArchiveReader
    base, destination = Path(base).resolve(), Path(destination).resolve()
    _require(base != destination and not destination.exists(), '禁止覆盖基底或既有输出')
    _require(destination.parent.is_dir(), '输出父目录必须已存在')
    whole = base.read_bytes()
    original = CArchiveReader(str(base))
    _require(0 < original._start_offset < len(whole), '基底归档起点异常')
    resources, _, _ = _pe_snapshot(whole[:original._start_offset])
    from PyInstaller.utils.win32 import versioninfo
    versions = set()
    for key, raw in resources.items():
        if key[0] != 16:
            continue
        info = versioninfo.VSVersionInfo()
        info.fromRaw(raw)
        versions.update(string.val for child in info.kids if isinstance(child, versioninfo.StringFileInfo)
                        for table in child.kids for string in table.kids if string.name == 'FileVersion')
    _require(len(versions) == 1, '基底 FileVersion 缺失或多语言不一致')
    bootloader, version = _version_patch(whole[:original._start_offset], versions.pop(), now)
    overlay = whole[original._start_offset:]
    with tempfile.TemporaryDirectory(prefix='.v210-version-', dir=destination.parent) as directory:
        candidate = Path(directory) / destination.name
        updated = _join_carchive(candidate, bootloader, overlay)
        _require(updated.toc == original.toc and updated.options == original.options, '原 CArchive 条目/选项改变')
        # exclusive 创建避免覆盖验证期间出现的输出。
        with destination.open('xb') as output:
            output.write(candidate.read_bytes())
    return destination, version


def _verify_new(main_code, updater_code, pyz, ar):
    names, strings = _facts(main_code)
    _require({'--update-helper', '--after-update'} <= strings, 'main 编译产物缺少助手/健康参数')
    _require({'run_helper', 'write_health', 'UpdateRuntime'} <= names,
             'main 未完整接入助手、更新运行层和健康确认')
    _require('update_runtime' in pyz.toc, '新增更新运行层未写入 PYZ')
    runtime_code = compile((SOURCE_DIR / 'update_runtime.py').read_text(encoding='utf-8'), 'update_runtime.py', 'exec')
    _require(pyz.extract('update_runtime') == runtime_code, '归档更新运行层与源码不一致')
    share_code = compile((SOURCE_DIR / 'share_source.py').read_text(encoding='utf-8'), 'share_source.py', 'exec')
    _require('share_source' in pyz.toc and pyz.extract('share_source') == share_code,
             '匿名分享传输层未完整写入 PYZ 或与源码不一致')
    _require({'prepare_handoff', 'commit_handoff', 'wait_ready'} <= _facts(runtime_code)[0],
             '更新运行层缺少安全交接步骤')
    _require('updater' in pyz.toc, '新增 updater 未写入 PYZ entries')
    _require(pyz.extract('updater') == updater_code, '归档 updater 与源编译不一致')
    _require(ar.toc['PYZ-00.pyz'][3] == 0 and ar.toc['main'][3] == 1,
             'PYZ 外层不能压缩，main 必须 zlib(marshal)')
    tree = ast.parse((SOURCE_DIR / 'main.py').read_text(encoding='utf-8-sig'))
    third_party = next((n.lineno for n in tree.body if isinstance(n, (ast.Import, ast.ImportFrom)) and
                        any(a.name == 'webview' for a in getattr(n, 'names', ()))), None)
    helper = next((n.lineno for n in tree.body if isinstance(n, ast.If) and
                   '--update-helper' in ast.get_source_segment((SOURCE_DIR / 'main.py').read_text(encoding='utf-8-sig'), n)), None)
    _require(third_party is not None and helper is not None and helper < third_party,
             '助手分支必须在 webview 等第三方导入之前')
    app_js = ar.extract(r'public\js\app.js').decode('utf-8')
    _require('/api/update/' in app_js, '更新前端须集成 app.js，不允许遗漏新增 update.js')
    _require('function showUpdateNotice' in app_js and 'updateStartupPollingUntil' in app_js,
             '正式包必须包含启动主动更新弹窗及启动快速状态刷新')
    _require('update-notice-modal' in ar.extract(r'public\index.html').decode('utf-8'),
             '正式归档缺少启动更新弹窗结构')


def _sign(manifest, key_path, updater):
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec, utils
    key_path = updater._safe_path(key_path, exists=True)
    key = serialization.load_pem_private_key(key_path.read_bytes(), password=None)
    _require(isinstance(key, ec.EllipticCurvePrivateKey) and isinstance(key.curve, ec.SECP256R1),
             '签名私钥必须是 PEM ECDSA P-256')
    encoded = base64.b64encode(key.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)).decode('ascii')
    _require(encoded == updater.PUBLIC_KEY, '签名私钥不匹配 updater.PUBLIC_KEY')
    canonical = json.dumps([manifest[k] for k in FIELDS], ensure_ascii=False,
                           separators=(',', ':'), allow_nan=False).encode('utf-8')
    r, s = utils.decode_dss_signature(key.sign(canonical, ec.ECDSA(hashes.SHA256())))
    return dict(manifest, sig=base64.b64encode(r.to_bytes(32, 'big') + s.to_bytes(32, 'big')).decode('ascii'))


def rebuild(base, output_dir, signing_key=None, notes=DEFAULT_NOTES):
    import PyInstaller
    from PyInstaller.archive.readers import CArchiveReader, ZlibArchiveReader
    _require(__debug__, '不能使用 python -O；历史断言必须执行')
    _require(PyInstaller.__version__ == '6.11.1', '必须使用 PyInstaller 6.11.1，请经 PYTHONPATH 指定隔离环境')
    updater = _load_updater()
    base = updater._safe_path(base, exists=True)
    output_dir = updater._safe_path(output_dir, directory=True)
    _require(not base.is_relative_to(output_dir), '输出目录不得包含只读基底')
    _require(isinstance(notes, str) and len(notes.encode('utf-8')) <= 8192, '版本说明过长')
    whole = base.read_bytes()
    _require(hashlib.sha256(whole).hexdigest() == BASE_SHA256, '正式 v2.09 基底 SHA256 不匹配')
    ar = CArchiveReader(str(base))
    _require(len(ar.toc) == 325, '正式基底应有 325 个条目，不是产出条目数硬编码')
    magic, old_length, old_toc_offset, old_toc_length, pyvers, pylib = struct.unpack(COOKIE, whole[-88:])
    _require(magic == MAGIC and old_length == len(whole) - ar._start_offset, 'cookie 或归档边界异常')
    _require(pyvers == sys.version_info.major * 100 + sys.version_info.minor, '宿主 Python marshal 主次版本与基底不匹配')
    pyz_raw = ar.extract('PYZ-00.pyz')
    _require(pyz_raw[:8] == b'PYZ\0' + importlib.util.MAGIC_NUMBER, 'PYZ 字节码 magic 与宿主不一致')
    _require(ar.toc['PYZ-00.pyz'][3:] == (0, 'z') and ar.toc['main'][3:] == (1, 's'), '基底压缩标记异常')
    sources = {name: (SOURCE_DIR / (name + '.py')).read_text(encoding='utf-8-sig')
               for name in ('main', 'ssh_core', 'updater', 'update_runtime', 'share_source')}
    codes = {name: compile(text, name + '.py', 'exec') for name, text in sources.items()}
    old_info = updater._product_info(base)
    bootloader, new_version = _version_patch(whole[:ar._start_offset], old_info['FileVersion'])
    destination = updater._safe_path(output_dir / PACKAGE_NAME)
    manifest_path = updater._safe_path(output_dir / ('latest.json' if signing_key else 'latest.unsigned.json'))
    _require(not destination.exists() and not manifest_path.exists(), '输出已存在，请指定独立目录，禁止覆盖')
    output_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.rebuild-v210-', dir=output_dir) as temporary_dir:
        work = Path(temporary_dir)
        pyz_path = work / 'original.pyz'
        pyz_path.write_bytes(pyz_raw)
        pyz = ZlibArchiveReader(str(pyz_path))
        _require('ssh_core' in pyz.toc, '基底 PYZ 缺 ssh_core')
        additions = _dependencies(ar, pyz, codes)
        for module in ('updater', 'update_runtime', 'share_source'):
            if module not in pyz.toc:
                additions[module] = (0, codes[module])
        replacements = {module: codes[module] for module in ('ssh_core', 'updater', 'update_runtime', 'share_source')}
        new_pyz = _rebuild_pyz(pyz_raw, pyz, replacements, additions)
        replace = {'main': marshal.dumps(codes['main']), 'PYZ-00.pyz': new_pyz}
        for name, metadata in ar.toc.items():
            relative = name.replace('\\', '/')
            if relative.startswith('public/'):
                path = SOURCE_DIR.joinpath(*relative.split('/'))
                _require(path.resolve().is_relative_to(SOURCE_DIR.resolve()), 'public 路径越界')
                if path.is_file():
                    # Git Windows checkout 可为 CRLF；历史编译验收按通用换行读源码。
                    replace[name] = (path.read_text(encoding='utf-8').encode('utf-8')
                                     if path.suffix in ('.js', '.css', '.html') else path.read_bytes())
        _require(not (SOURCE_DIR / 'public/js/update.js').exists() or
                 r'public\js\update.js' in ar.toc, '新增 update.js 不在归档，请将功能集成 app.js')
        # 保留原始 TOC 的 options 与条目顺序，不遗漏 Reader 单独保存的运行选项。
        original_toc = whole[ar._start_offset + old_toc_offset:ar._start_offset + old_toc_offset + old_toc_length]
        parts, toc_parts, cursor, data_offset = [], [], 0, 0
        while cursor < len(original_toc):
            length, offset, compressed, uncompressed, flag, kind = struct.unpack('!IIIIBc', original_toc[cursor:cursor + 18])
            name = original_toc[cursor + 18:cursor + length].rstrip(b'\0').decode('utf-8')
            blob = whole[ar._start_offset + offset:ar._start_offset + offset + compressed]
            _require(len(blob) == compressed, f'CArchive 条目截断：{name}')
            if name in replace:
                raw = replace[name]
                blob = zlib.compress(raw, 9) if flag else raw
                uncompressed = len(raw)
            parts.append(blob)
            toc_parts.append(struct.pack('!IIIIBc', length, data_offset, len(blob), uncompressed, flag, kind) +
                             original_toc[cursor + 18:cursor + length])
            data_offset += len(blob)
            cursor += length
        _require(cursor == len(original_toc), '原 TOC 边界异常')
        toc_blob = b''.join(toc_parts)
        candidate = work / PACKAGE_NAME
        overlay = b''.join(parts) + toc_blob + struct.pack(
            COOKIE, MAGIC, data_offset + len(toc_blob) + 88, data_offset, len(toc_blob), pyvers, pylib)
        ar2 = _join_carchive(candidate, bootloader, overlay)
        _require(set(ar2.toc) == set(ar.toc) and ar2.options == ar.options, 'CArchive 条目/运行选项改变')
        candidate_bytes = candidate.read_bytes()
        _require(candidate_bytes[:ar2._start_offset] == bootloader, '回拼后的 bootloader 与已验证 PE 不一致')
        for name, metadata in ar.toc.items():
            _require(ar2.toc[name][3:] == metadata[3:], f'压缩标记/类型改变：{name}')
            if name not in replace:
                offset, length = metadata[:2]
                new_offset, new_length = ar2.toc[name][:2]
                _require(whole[ar._start_offset + offset:ar._start_offset + offset + length] ==
                         candidate_bytes[ar2._start_offset + new_offset:ar2._start_offset + new_offset + new_length],
                         f'未替换条目的原字节变化：{name}')
            else:
                _require(ar2.extract(name) == replace[name], f'替换条目与源数据不一致：{name}')
        verify_path = work / 'verified.pyz'
        verify_path.write_bytes(ar2.extract('PYZ-00.pyz'))
        pyz2 = ZlibArchiveReader(str(verify_path))
        _require(set(pyz2.toc) == set(pyz.toc) | set(additions), 'PYZ 新模块缺失或旧模块丢失')
        for name, (kind, offset, length) in pyz.toc.items():
            pyz2.extract(name)
            if name not in replacements:
                new_kind, new_offset, new_length = pyz2.toc[name]
                _require(kind == new_kind and pyz_raw[offset:offset + length] ==
                         new_pyz[new_offset:new_offset + new_length], f'旧 PYZ 模块字节变化：{name}')
        _verify_new(marshal.loads(ar2.extract('main')), codes['updater'], pyz2, ar2)
        _historical_checks(ar2, pyz2, sources['main'], sources['ssh_core'])
        info = updater._product_info(candidate)
        _require(info['FileVersion'] == new_version and updater._pe_short(info['FileVersion']) == (2, 10),
                 '实际 PE 字符串资源前两段未升级到 2.10')
        manifest = dict(product=updater.PRODUCT, version=VERSION, package=f'{VERSION}/{PACKAGE_NAME}',
                        size=len(candidate_bytes), sha256=hashlib.sha256(candidate_bytes).hexdigest(), notes=notes)
        if signing_key:
            manifest = _sign(manifest, signing_key, updater)
            updater.verify_manifest(manifest)
            updater.verify_package(candidate, manifest)
        manifest_temporary = work / manifest_path.name
        manifest_temporary.write_bytes(json.dumps(manifest, ensure_ascii=False, separators=(',', ':'),
                                                  allow_nan=False).encode('utf-8'))
        # 在所有静态校验通过后才输出；不把临时中间产物伪装为已发布。
        _require(not destination.exists() and not manifest_path.exists(), '输出在验证期间已出现，拒绝覆盖')
        os.replace(candidate, destination)
        os.replace(manifest_temporary, manifest_path)
    print(f'[完成] {destination}')
    print(f'[清单] {manifest_path}；' + ('已签名并经更新器验证，尚未发布' if signing_key else 'UNSIGNED，禁止发布'))
    return destination, manifest_path


def main(argv=None):
    parser = argparse.ArgumentParser(description='v2.10 正式 EXE 手术重建（不重新打包、不部署）')
    parser.add_argument('--base', required=True, help='授权的正式 v2.09 EXE 基底')
    parser.add_argument('--output-dir', required=True, help='独立产物目录')
    parser.add_argument('--signing-key', help='可选 PEM 私钥；必须匹配 updater.PUBLIC_KEY，不保存私钥')
    parser.add_argument('--notes', default=DEFAULT_NOTES, help='中文版本说明')
    args = parser.parse_args(argv)
    try:
        rebuild(args.base, args.output_dir, args.signing_key, args.notes)
    except (OSError, ValueError, AssertionError, ImportError) as exc:
        parser.exit(1, f'重建失败：{exc}\n')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

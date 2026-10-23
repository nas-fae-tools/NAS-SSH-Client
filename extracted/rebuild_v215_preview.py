"""v2.15：从已核验正式 v2.14 最小手术重建，默认体验模式，不自动发布。

--production 构建正式运行模式，保留正式配置和既有签名更新机制；
正式包仍需使用既有生产密钥签署清单并按PR发布流程上线。

只替换 main（主题与体验隔离）、四个前端文件，新增主题许可页。
全部 PYZ/DLL/SSH 内核及其它压缩条目逐字节继承；仅 VERSIONINFO 资源更新。
不读测试机凭据，不覆盖基底，不写正式配置，不连接 NAS 或更新源。
"""
from __future__ import annotations
import argparse
import datetime
import hashlib
import importlib.util
import json
import marshal
from pathlib import Path
import struct
import sys
import tempfile
import zlib

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "source"
BASE_SHA256 = "854db3ffdbdfe8977ea0fcdf29927ca672f225410295befaf68cdd00033bcc0b"
THEMES = {"light", "dark", "carbonfox", "kanagawa", "rosepine", "edge", "obsidian", "porcelain"}
FILES = ["index.html", "css/style.css", "js/app.js", "js/terminal.js", "theme-credits.html"]


def require(condition, message):
    if not condition:
        raise ValueError(message)


def build(base, output, *, preview=True):
    import PyInstaller
    from PyInstaller.archive.readers import CArchiveReader
    from PyInstaller.utils.win32 import versioninfo
    require(sys.version_info[:2] == (3, 13), "需要目标兼容 Python 3.13")
    require(PyInstaller.__version__ == "6.11.1", "需要 PyInstaller 6.11.1")
    base, output = base.resolve(), output.resolve()
    require(base != output and not output.exists(), "禁止覆盖基底或既有输出")
    require(output.parent.is_dir() and output.name.startswith("ugreen"), "输出父目录须存在，名称须以ugreen开头")
    raw = base.read_bytes()
    require(hashlib.sha256(raw).hexdigest() == BASE_SHA256, "正式v2.14基底哈希不一致")
    ar = CArchiveReader(str(base))
    require(len(ar.toc) == 325, "正式基底条目数不符")
    magic, length, _, _, pyversion, pylib = struct.unpack("!8sIIII64s", raw[-88:])
    require(magic == b"MEI\x0c\x0b\n\x0b\x0e" and pyversion == 313, "归档Python版本不符")
    require(length == len(raw) - ar._start_offset, "归档边界异常")
    require(ar.toc["PYZ-00.pyz"][3] == 0 and ar.toc["main"][3] == 1, "冻结归档flag异常")
    spec = importlib.util.spec_from_file_location("_v210_resource_helpers", ROOT / "extracted/rebuild_v210.py")
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    boot = raw[:ar._start_offset]
    resources, protected, pe_end = helper._pe_snapshot(boot)
    old_versions = set()
    for key, value in resources.items():
        if key[0] == 16:
            info = versioninfo.VSVersionInfo(); info.fromRaw(value)
            old_versions.update(s.val for child in info.kids if isinstance(child, versioninfo.StringFileInfo)
                                for table in child.kids for s in table.kids if s.name == "FileVersion")
    require(len(old_versions) == 1 and next(iter(old_versions)).startswith("2.14."), "PE基底版本不是v2.14")
    now = datetime.datetime.now()
    version = f"2.15.{now.year}.{now.month}{now.day:02d}-{now:%H%M}"
    numeric = (2, 15, now.month * 100 + now.day, now.hour * 100 + now.minute)
    replaced_resources = {key: helper._version_resource(value, version, numeric, next(iter(old_versions)))
                          for key, value in resources.items() if key[0] == 16}
    with tempfile.TemporaryDirectory(prefix="ugreen-v215-pe-") as directory:
        pefile = Path(directory) / "ugreen-bootloader.exe"
        pefile.write_bytes(boot[:pe_end]); helper._update_pe_resources(pefile, replaced_resources)
        new_pe = pefile.read_bytes()
    r2, p2, end2 = helper._pe_snapshot(new_pe)
    require(r2 == resources | replaced_resources and p2 == protected and end2 == len(new_pe),
            "PE更新改变非版本资源/启动字段")
    boot2 = new_pe + boot[pe_end:]
    main_source = (SOURCE / "main.py").read_text(encoding="utf-8")
    require(main_source.count("UI_PREVIEW = False") == 1, "体验开关锚点不唯一")
    if preview:
        main_source = main_source.replace("UI_PREVIEW = False", "UI_PREVIEW = True", 1)
    else:
        require(output.name == "ugreen-NAS-SSH-Client-v2.15.exe", "正式包文件名必须精确匹配2.15")
    main_code = compile(main_source, "main.py", "exec")
    replacement = {"main": marshal.dumps(main_code)}
    names = {name.replace("\\", "/"): name for name in ar.toc}
    for relative in FILES:
        name = names.get("public/" + relative, "public\\" + relative.replace("/", "\\"))
        replacement[name] = (SOURCE / "public" / relative).read_bytes()
    parts, toc, offset = [], [], 0
    for name in list(ar.toc) + [name for name in replacement if name not in ar.toc]:
        if name in ar.toc:
            pos, compressed, uncompressed, flag, kind = ar.toc[name]
            blob = raw[ar._start_offset + pos:ar._start_offset + pos + compressed]
        else:
            uncompressed, flag, kind = 0, 1, "x"
        if name in replacement:
            value = replacement[name]; blob = zlib.compress(value, 9) if flag else value
            uncompressed = len(value)
        name_raw = name.encode("utf-8") + b"\0"
        entry_length = (18 + len(name_raw) + 15) // 16 * 16
        toc.append(struct.pack("!IIIIBc", entry_length, offset, len(blob), uncompressed, flag, kind.encode())
                   + name_raw + b"\0" * (entry_length - 18 - len(name_raw)))
        parts.append(blob); offset += len(blob)
    toc_raw = b"".join(toc)
    overlay = b"".join(parts) + toc_raw + struct.pack("!8sIIII64s", magic, offset + len(toc_raw) + 88,
                                                   offset, len(toc_raw), pyversion, pylib)
    ar2 = helper._join_carchive(output, boot2, overlay)
    candidate = output.read_bytes()
    require(set(ar2.toc) == set(ar.toc) | set(replacement), "条目集合异常")
    untouched = 0
    for name, metadata in ar.toc.items():
        if name in replacement:
            require(ar2.extract(name) == replacement[name], "替换条目回读失败：" + name)
        else:
            pos, size = metadata[:2]; pos2, size2 = ar2.toc[name][:2]
            require(raw[ar._start_offset + pos:ar._start_offset + pos + size] ==
                    candidate[ar2._start_offset + pos2:ar2._start_offset + pos2 + size2], "非替换条目变化：" + name)
            require(metadata[1:] == ar2.toc[name][1:], "非替换条目metadata改变：" + name)
            untouched += 1
    require(ar2.extract("PYZ-00.pyz") == ar.extract("PYZ-00.pyz"), "PYZ内核被改动")
    for name, value in replacement.items():
        require(ar2.extract(name) == value, "前端/许可页回读不一致：" + name)
    import ast
    tree = ast.parse(main_source)
    themes = next(ast.literal_eval(n.value) for n in tree.body if isinstance(n, ast.Assign)
                  and any(isinstance(t, ast.Name) and t.id == "_THEME_NAMES" for t in n.targets))
    require(themes == THEMES, "后端主题集合不一致")
    report = {"version": version, "numeric_version": numeric, "preview": preview,
              "base_sha256": BASE_SHA256, "sha256": hashlib.sha256(candidate).hexdigest(),
              "size": len(candidate), "entries": len(ar2.toc), "replaced": list(replacement),
              "untouched_compressed_entries": untouched, "pyz_byte_identical": True,
              "pe_protected_fields_unchanged": True, "themes": sorted(THEMES),
              "source_hashes": {str(p.relative_to(SOURCE)): hashlib.sha256(p.read_bytes()).hexdigest()
                                for p in [SOURCE / "main.py"] + [SOURCE / "public" / f for f in FILES]}}
    output.with_suffix(".build.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return output


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--production", action="store_true", help="构建正式运行模式；不自动签名或发布")
    args = parser.parse_args()
    build(args.base, args.output, preview=not args.production)

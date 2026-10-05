"""
扩展版 CArchive 重建脚本：在字节级复用原 1407 exe 的基础上，
替换前端文件 + 替换 Python 代码（main entry 与 PYZ-00.pyz 内的指定模块）。

关键点：
- main entry（类型 's'）= compile(main.py) -> marshal.dumps -> zlib 压缩
- PYZ-00.pyz 是 ZlibArchive，内部存 803 个 module 的 marshalled code object；
  用 ZlibArchiveReader 读出、替换指定模块后、用 ZlibArchiveWriter 重建
- 其余 entry 原样切片复制，确保 100% 兼容
"""
import os
import sys
import struct
import zlib
import marshal
import tempfile
import shutil

from PyInstaller.archive.readers import CArchiveReader, ZlibArchiveReader
from PyInstaller.archive.writers import ZlibArchiveWriter
from PyInstaller.building.utils import strip_paths_in_code
from PyInstaller.loader.pyimod01_archive import PYZ_ITEM_MODULE, PYZ_ITEM_NSPKG, PYZ_ITEM_PKG
from PyInstaller.compat import BYTECODE_MAGIC

SRC_EXE = r"C:\Users\2721\Desktop\ugreen-NAS-SSH-Client.exe"
DST_EXE = r"C:\Users\2721\Desktop\workbuddy\ugreen-NAS-SSH-Client-1407fix-20260823-1909.exe"

# 前端文件替换映射（CArchive entry name -> 本地源文件路径）
REPLACE_FILES = {
    r"public\css\style.css": r"C:\Users\2721\WorkBuddy\2026-08-21-15-23-39\source\public\css\style.css",
    r"public\index.html": r"C:\Users\2721\WorkBuddy\2026-08-21-15-23-39\source\public\index.html",
    r"public\js\sftp.js": r"C:\Users\2721\WorkBuddy\2026-08-21-15-23-39\source\public\js\sftp.js",
}

# PYZ 内要替换的 Python 模块（module name -> 本地源文件路径）
REPLACE_PYZ_MODULES = {
    "ssh_core": r"C:\Users\2721\WorkBuddy\2026-08-21-15-23-39\source\ssh_core.py",
}

# CArchive 中独立 's' entry 要替换的脚本（entry name -> 本地源文件路径）
REPLACE_SCRIPT = {
    "main": r"C:\Users\2721\WorkBuddy\2026-08-21-15-23-39\source\main.py",
}

COMPRESS_LEVEL = 9
TOC_ENTRY_HEADER_LEN = 18  # !IIIIBc


def compile_script(src_path: str, display_name: str) -> bytes:
    """把 .py 源码编译成 PyInstaller 's' entry 需要的 marshalled code object bytes。"""
    with open(src_path, "rb") as f:
        source = f.read()
    # 用 utf-8 解码以支持中文注释/字符串；compile 需要 str
    try:
        source_text = source.decode("utf-8")
    except UnicodeDecodeError:
        source_text = source.decode("utf-8", errors="replace")
    code = compile(source_text, display_name, "exec")
    code = strip_paths_in_code(code)
    return marshal.dumps(code)


def rebuild_pyz(original_pyz_path: str, replace_modules: dict[str, str], temp_dir: str) -> str:
    """重建 PYZ-00.pyz，替换指定模块；返回新 PYZ 文件路径。"""
    print(f"[PYZ] 开始重建，原文件={original_pyz_path}")
    zar = ZlibArchiveReader(original_pyz_path)
    print(f"[PYZ] 原 entry 数量={len(zar.toc)}")

    # 读取所有 code object 到 dict
    code_dict = {}
    entries = []
    replaced = set()

    # 创建 dummy .py 文件路径，用于让 ZlibArchiveWriter 判断 typecode
    dummy_py = os.path.join(temp_dir, "dummy.py")
    with open(dummy_py, "w", encoding="utf-8") as f:
        f.write("# dummy\n")
    init_py = os.path.join(temp_dir, "__init__.py")
    with open(init_py, "w", encoding="utf-8") as f:
        f.write("# dummy init\n")

    for name in zar.toc:
        typecode, offset, length = zar.toc[name]

        # 读取并解压原数据
        with open(original_pyz_path, "rb") as f:
            f.seek(offset)
            compressed = f.read(length)
        raw = zlib.decompress(compressed)

        if name in replace_modules:
            # 用新源码编译
            print(f"[PYZ] 替换模块: {name}")
            code = compile_script(replace_modules[name], f"{name}.py")
            # 直接反序列化确认有效
            try:
                _ = marshal.loads(code)
            except Exception as e:
                raise RuntimeError(f"模块 {name} 编译后的 marshalled code 无效: {e}")
            code_dict[name] = marshal.loads(code)
            src_path = replace_modules[name]
            replaced.add(name)
        else:
            code_dict[name] = marshal.loads(raw)
            # 构造一个能让 writer 正确判断 typecode 的 src_path
            if typecode == PYZ_ITEM_NSPKG:
                src_path = "-"
            elif typecode == PYZ_ITEM_PKG:
                src_path = init_py
            else:
                src_path = dummy_py

        entries.append((name, src_path, "PYMODULE"))

    missing = set(replace_modules.keys()) - replaced
    if missing:
        raise RuntimeError(f"以下模块在原 PYZ 中未找到: {missing}")

    new_pyz_path = os.path.join(temp_dir, "PYZ-00.pyz")
    ZlibArchiveWriter(new_pyz_path, entries, code_dict=code_dict)
    print(f"[PYZ] 重建完成: {new_pyz_path} ({os.path.getsize(new_pyz_path)} bytes)")

    # 自验证：读回新 PYZ，确认所有 code object 可加载
    zar2 = ZlibArchiveReader(new_pyz_path)
    print(f"[PYZ] 新 entry 数量={len(zar2.toc)}")
    bad = 0
    for name in zar.toc:
        try:
            c1 = zar.extract(name)
            c2 = zar2.extract(name)
            # 对替换模块允许不同；其余比较 co_code 字节（更稳定）
            if name not in replace_modules:
                if c1.co_code != c2.co_code:
                    bad += 1
                    if bad <= 3:
                        print(f"  [PYZ VERIFY FAIL] {name}: co_code 不一致")
        except Exception as e:
            bad += 1
            if bad <= 3:
                print(f"  [PYZ VERIFY FAIL] {name}: {e}")
    print(f"[PYZ] 自验证: 非替换模块 co_code 不一致数 = {bad}")
    if bad:
        raise RuntimeError("PYZ 重建自验证失败")
    return new_pyz_path


def align16(n: int) -> int:
    return n + (16 - n % 16) if n % 16 else n


def main():
    # 1. 读原 exe
    with open(SRC_EXE, "rb") as f:
        whole = f.read()
    ar = CArchiveReader(SRC_EXE)
    bootloader_size = ar._start_offset
    print(f"[INFO] bootloader_size = 0x{bootloader_size:x} = {bootloader_size}")
    print(f"[INFO] archive entries = {len(ar.toc)}")

    # 读 cookie
    with open(SRC_EXE, "rb") as f:
        f.seek(-88, os.SEEK_END)
        cookie = f.read(88)
    magic, archive_length, toc_offset_abs, toc_length, pyvers, pylib_name = struct.unpack("!8sIIII64s", cookie)
    print(f"[INFO] pyvers={pyvers} pylib_name={pylib_name.rstrip(b'\x00')!r}")

    temp_dir = tempfile.mkdtemp(prefix="rebuild_")
    print(f"[INFO] temp_dir={temp_dir}")

    try:
        # 2. 准备 PYZ 替换
        original_pyz_path = os.path.join(temp_dir, "orig_PYZ-00.pyz")
        with open(original_pyz_path, "wb") as f:
            f.write(ar.extract("PYZ-00.pyz"))
        new_pyz_path = rebuild_pyz(original_pyz_path, REPLACE_PYZ_MODULES, temp_dir)

        # 3. 准备替换数据字典
        replace_data = {}

        # 前端文件
        for name, src_path in REPLACE_FILES.items():
            with open(src_path, "rb") as f:
                raw = f.read()
            replace_data[name] = zlib.compress(raw, level=COMPRESS_LEVEL)
            print(f"[REPLACE] {name}: {len(raw)} -> {len(replace_data[name])} bytes")

        # main entry
        main_blob = compile_script(REPLACE_SCRIPT["main"], "main.py")
        replace_data["main"] = zlib.compress(main_blob, level=COMPRESS_LEVEL)
        print(f"[REPLACE] main: marshalled {len(main_blob)} -> compressed {len(replace_data['main'])}")

        # PYZ entry
        with open(new_pyz_path, "rb") as f:
            replace_data["PYZ-00.pyz"] = f.read()
        print(f"[REPLACE] PYZ-00.pyz: {len(replace_data['PYZ-00.pyz'])} bytes")

        # 4. 写入新 CArchive
        temp_pkg = os.path.join(temp_dir, "pkg.bin")
        toc_entries = []
        with open(temp_pkg, "wb") as fp:
            for name, t in ar.toc.items():
                off, clen, ulen, flag, tc = t
                abs_off = bootloader_size + off

                if name in replace_data:
                    new_blob = replace_data[name]
                    new_off = fp.tell()
                    fp.write(new_blob)
                    # 注意：前端文件用 zlib 压缩，flag=1；main 也压缩，flag=1；PYZ 内部已压缩，保持原 flag（0）
                    if name == "PYZ-00.pyz":
                        new_flag = int(flag)  # 0
                        new_ulen = len(new_blob)
                    else:
                        new_flag = 1
                        new_ulen = ulen if name == "main" else len(new_blob)  # main 的 ulen 是 marshalled 大小
                    # 修正：main 的 ulen 应该是未压缩的 marshalled blob 大小
                    if name == "main":
                        new_ulen = len(main_blob)
                    elif name in REPLACE_FILES:
                        new_ulen = len(open(REPLACE_FILES[name], "rb").read())
                    new_clen = len(new_blob)
                else:
                    chunk = whole[abs_off: abs_off + clen]
                    if len(chunk) != clen:
                        raise RuntimeError(f"切片长度不匹配 {name!r}: 期望 {clen} 实际 {len(chunk)}")
                    new_off = fp.tell()
                    fp.write(chunk)
                    new_clen, new_ulen, new_flag = clen, ulen, int(flag)

                toc_entries.append((new_off, new_clen, new_ulen, new_flag, tc, name))

            # 写 TOC
            toc_offset = fp.tell()
            for new_off, new_clen, new_ulen, new_flag, tc, name in toc_entries:
                name_bytes = name.encode("utf-8") + b"\x00"
                name_length = len(name_bytes)
                entry_length = TOC_ENTRY_HEADER_LEN + name_length
                if entry_length % 16 != 0:
                    pad = 16 - (entry_length % 16)
                    name_length += pad
                    name_bytes += b"\x00" * pad
                fp.write(struct.pack(
                    f"!IIIIBc{name_length}s",
                    TOC_ENTRY_HEADER_LEN + name_length,
                    new_off,
                    new_clen,
                    new_ulen,
                    new_flag,
                    tc.encode("ascii"),
                    name_bytes,
                ))
            toc_length = fp.tell() - toc_offset

            # 写 cookie
            archive_length = fp.tell() + 88
            fp.write(struct.pack(
                "!8sIIII64s",
                b"MEI\x0c\x0b\x0a\x0b\x0e",
                archive_length,
                toc_offset,
                toc_length,
                pyvers,
                pylib_name,
            ))

        # 5. 拼接 bootloader + 新 CArchive
        with open(SRC_EXE, "rb") as f:
            bootloader = f.read(bootloader_size)
        with open(temp_pkg, "rb") as f:
            new_archive = f.read()
        with open(DST_EXE, "wb") as f:
            f.write(bootloader)
            f.write(new_archive)
        print(f"[OK] 拼接完成, dst size = {os.path.getsize(DST_EXE)}")

        # 6. 验证
        ar2 = CArchiveReader(DST_EXE)
        print(f"[VERIFY] dst entries = {len(ar2.toc)}")

        # 验证前端文件
        for name, src_path in REPLACE_FILES.items():
            extracted = ar2.extract(name)
            with open(src_path, "rb") as f:
                expected = f.read()
            if extracted != expected:
                raise RuntimeError(f"{name} 内容不一致")
            print(f"[VERIFY] {name}: OK ({len(expected)} bytes)")

        # 验证 main
        main_extracted = ar2.extract("main")
        if main_extracted != main_blob:
            raise RuntimeError("main entry 内容不一致")
        print(f"[VERIFY] main: OK (marshalled {len(main_blob)} bytes)")

        # 验证 PYZ
        new_pyz_extracted = ar2.extract("PYZ-00.pyz")
        if new_pyz_extracted != replace_data["PYZ-00.pyz"]:
            raise RuntimeError("PYZ-00.pyz 内容不一致")
        print(f"[VERIFY] PYZ-00.pyz: OK ({len(new_pyz_extracted)} bytes)")

        # 验证其余 entry 内容一致
        mismatch = 0
        for name in ar.toc:
            if name in replace_data:
                continue
            o = ar.extract(name)
            f2 = ar2.extract(name)
            if o != f2:
                mismatch += 1
                if mismatch <= 5:
                    print(f"  [MISMATCH] {name}: orig={len(o)} fix={len(f2)}")
        print(f"[VERIFY] 非替换 entry 不一致数 = {mismatch}")
        if mismatch:
            raise RuntimeError("存在非预期的不一致 entry")

    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)

    print(f"\n[DONE] {DST_EXE}")


if __name__ == "__main__":
    main()

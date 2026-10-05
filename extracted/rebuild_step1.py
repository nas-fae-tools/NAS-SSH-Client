"""
从 1407 exe 提取所有 CArchive entries 到临时目录，并读取 bootloader 部分。
然后用 CArchiveWriter 重建一个新 exe，style.css 用修改后的版本。
"""
import os, sys, zlib, shutil
from PyInstaller.archive.readers import CArchiveReader
from PyInstaller.archive.writers import CArchiveWriter

SRC_EXE = r"C:\Users\2721\Desktop\ugreen-NAS-SSH-Client.exe"
DST_EXE = r"C:\Users\2721\Desktop\workbuddy\ugreen-NAS-SSH-Client-1407fix-20260823-1748.exe"
TEMP_DIR = r"C:\Users\2721\WorkBuddy\2026-08-21-15-23-39\extracted\rebuild_1407"
NEW_CSS = r"C:\Users\2721\WorkBuddy\2026-08-21-15-23-39\source\public\css\style.css"  # 1407 原版

# 清空临时目录
if os.path.isdir(TEMP_DIR):
    shutil.rmtree(TEMP_DIR)
os.makedirs(TEMP_DIR, exist_ok=True)

# 1. 读原 exe 的 CArchive
ar = CArchiveReader(SRC_EXE)
print(f"原 exe 共有 {len(ar.toc)} 个 CArchive entries")

# 2. 提取每个 entry 到临时目录（按 typecode 子目录分类）
extracted = 0
for name, t in ar.toc.items():
    entry_offset, data_length, uncompressed_length, compression_flag, typecode = t
    # 提取（自动 zlib 解压）
    try:
        data = ar.extract(name)
    except Exception as e:
        print(f"  EXTRACT FAIL: {name!r}: {e}")
        continue
    # 写到临时目录
    safe_name = name.replace('\\', '/')
    out_path = os.path.join(TEMP_DIR, typecode, safe_name)
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, 'wb') as f:
        f.write(data)
    extracted += 1

print(f"已提取 {extracted} 个 entry 到 {TEMP_DIR}")

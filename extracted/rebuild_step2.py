"""
手写 CArchive 重建 1407 exe（字节级复用，最安全）：
- 复制 bootloader 0x61200 字节（与原 exe 完全一致）
- 复制原 exe CArchive 的数据区字节，仅替换指定的前端文件（style.css / index.html / sftp.js 等）
- 重写 TOC：除被替换的 entry 外，所有 entry 的 (offset, comp_len, uncomp_len, flag, typecode) 保持原值；
  被替换的 entry 用新压缩数据 + 正确 uncomp_len

这样除被替换文件以外的所有字节流和原版 100% 相同，绝不会损坏其它 entry。
"""
import os, sys, struct, zlib
from PyInstaller.archive.readers import CArchiveReader

SRC_EXE = r"C:\Users\2721\Desktop\ugreen-NAS-SSH-Client.exe"
DST_EXE = r"C:\Users\2721\Desktop\workbuddy\ugreen-NAS-SSH-Client.exe"
SOURCE_DIR = r"C:\Users\2721\WorkBuddy\2026-08-21-15-23-39\source\public"

# 需要替换的 CArchive entry 名 -> 磁盘上的源文件（相对 SOURCE_DIR）
REPLACE_MAP = {
    'public\\css\\style.css':      os.path.join(SOURCE_DIR, 'css', 'style.css'),
    'public\\index.html':          os.path.join(SOURCE_DIR, 'index.html'),
    'public\\js\\sftp.js':         os.path.join(SOURCE_DIR, 'js', 'sftp.js'),
    'public\\js\\device.js':       os.path.join(SOURCE_DIR, 'js', 'device.js'),
}

COMPRESS_LEVEL = 9
TOC_ENTRY_HEADER_LEN = 18  # !IIIIBc = 18 字节（name 之前）

# 1. 读原 exe 全部字节 + CArchive 元数据
with open(SRC_EXE, 'rb') as f:
    whole = f.read()
ar = CArchiveReader(SRC_EXE)
bootloader_size = ar._start_offset
archive_start = bootloader_size  # CArchive 在原 exe 中的起点
print(f"[INFO] bootloader_size = 0x{bootloader_size:x} = {bootloader_size}")
print(f"[INFO] archive entries = {len(ar.toc)}")

# 读 cookie 取 toc_offset / toc_length / pylib 等
with open(SRC_EXE, 'rb') as f:
    f.seek(-88, os.SEEK_END)
    cookie = f.read(88)
    magic, archive_length, toc_offset_abs, toc_length, pyvers, pylib_name = struct.unpack('!8sIIII64s', cookie)
# toc_offset_abs 是相对文件开头的绝对偏移；相对 CArchive 起点的偏移：
toc_offset_rel = toc_offset_abs - archive_start
print(f"[INFO] toc_offset_abs=0x{toc_offset_abs:x} toc_length={toc_length} pyvers={pyvers}")

# 预读所有替换文件：原始字节 + 压缩后字节 + 解压长度
print(f"[INFO] 准备替换 {len(REPLACE_MAP)} 个前端文件:")
replace_data = {}  # name -> (compressed_bytes, uncomp_len)
for name, path in REPLACE_MAP.items():
    if not os.path.isfile(path):
        print(f"  [FATAL] 源文件缺失: {path}")
        sys.exit(1)
    with open(path, 'rb') as f:
        raw = f.read()
    comp = zlib.compress(raw, level=COMPRESS_LEVEL)
    replace_data[name] = (comp, len(raw))
    print(f"  {name}: 原始 {len(raw)} -> 压缩 {len(comp)}")

# 2. 收集所有 entry 的 TOC 信息，确定被替换文件是否在 TOC 中
toc_items = list(ar.toc.items())  # [(name, (off, clen, ulen, flag, typecode)), ...]

# 校验 REPLACE_MAP 里的 name 都能在 TOC 中找到
for name in REPLACE_MAP:
    if name not in ar.toc:
        print(f"[FATAL] TOC 中找不到要替换的 entry: {name!r}")
        sys.exit(1)
print(f"[INFO] 所有替换目标均存在于 TOC 中")

# 3. 计算新布局：逐 entry 写出数据区，被替换的用新压缩数据，其余原样切片
new_data_parts = []
new_toc_meta = []  # (data_offset, comp_len, uncomp_len, flag, typecode, name)

for name, t in toc_items:
    off, clen, ulen, flag, tc = t
    if name in replace_data:
        # 用新压缩数据 + 新解压长度
        comp, uncomp = replace_data[name]
        data_offset = sum(len(p) for p in new_data_parts)
        new_data_parts.append(comp)
        new_toc_meta.append((data_offset, len(comp), uncomp, int(flag), tc, name))
    else:
        abs_off = archive_start + off
        chunk = whole[abs_off: abs_off + clen]
        if len(chunk) != clen:
            print(f"[FATAL] 切片长度不匹配 {name!r}: 期望 {clen} 实际 {len(chunk)}")
            sys.exit(1)
        data_offset = sum(len(p) for p in new_data_parts)
        new_data_parts.append(chunk)
        new_toc_meta.append((data_offset, clen, ulen, int(flag), tc, name))

new_data_blob = b''.join(new_data_parts)
print(f"[INFO] 新数据区长度 = {len(new_data_blob)}")

# 4. 序列化 TOC（与原格式一致：!IIIIBc + name(16字节对齐)）
serialized_parts = []
for data_offset, clen, ulen, flag, tc, name in new_toc_meta:
    name_bytes = name.encode('utf-8')
    name_length = len(name_bytes) + 1  # +1 null
    entry_length = TOC_ENTRY_HEADER_LEN + name_length
    if entry_length % 16 != 0:
        padding = 16 - (entry_length % 16)
        name_length += padding
    entry_length_actual = TOC_ENTRY_HEADER_LEN + name_length
    assert entry_length_actual % 16 == 0
    part = struct.pack(
        f'!IIIIBc{name_length}s',
        entry_length_actual,
        data_offset,
        clen,
        ulen,
        flag,
        tc.encode('ascii'),
        name_bytes,
    )
    serialized_parts.append(part)

toc_data = b''.join(serialized_parts)
toc_offset_new = len(new_data_blob)
archive_length_new = toc_offset_new + len(toc_data) + 88

# 5. 写新 CArchive 临时文件
TEMP_PKG = DST_EXE + '.pkg.tmp'
if os.path.isfile(TEMP_PKG):
    os.remove(TEMP_PKG)
with open(TEMP_PKG, 'wb') as fp:
    fp.write(new_data_blob)
    fp.write(toc_data)
    cookie_new = struct.pack(
        '!8sIIII64s',
        b'MEI\x0c\x0b\n\x0b\x0e',
        archive_length_new,
        toc_offset_new,
        len(toc_data),
        pyvers,
        pylib_name.rstrip(b'\0').ljust(64, b'\0'),
    )
    fp.write(cookie_new)
print(f"[INFO] 新 CArchive 大小 = {os.path.getsize(TEMP_PKG)}")

# 6. 拼接 bootloader + 新 CArchive
with open(SRC_EXE, 'rb') as src:
    bootloader = src.read(bootloader_size)
with open(DST_EXE, 'wb') as out:
    out.write(bootloader)
    with open(TEMP_PKG, 'rb') as pkg:
        while True:
            chunk = pkg.read(64 * 1024)
            if not chunk:
                break
            out.write(chunk)
print(f"[OK] 拼接完成, dst size = {os.path.getsize(DST_EXE)}")

# 7. 验证
ar2 = CArchiveReader(DST_EXE)
print(f"[VERIFY] dst entries = {len(ar2.toc)}")

# 校验每个被替换文件都已正确打进 exe（与原源文件逐字节相同）
print("\n[VERIFY] 替换文件内容校验:")
for name, path in REPLACE_MAP.items():
    with open(path, 'rb') as f:
        src_raw = f.read()
    try:
        got = ar2.extract(name)
        ok = got == src_raw
        tag = "OK" if ok else "MISMATCH!!!"
        print(f"  [{tag}] {name}: exe内解压长度={len(got)} 源文件长度={len(src_raw)}")
    except Exception as e:
        print(f"  [FAIL] {name} 读失败: {e}")

# 8. 逐 entry 对比内容（除被替换文件外的所有 entry 应与原版逐字节相同）
replace_names = set(REPLACE_MAP.keys())
print(f"\n[VERIFY] 逐 entry 内容一致性检查（除 {len(replace_names)} 个替换文件）:")
mismatch = 0
for name in ar.toc:
    if name in replace_names:
        continue
    o = ar.extract(name)
    f2 = ar2.extract(name)
    if o != f2:
        mismatch += 1
        if mismatch <= 10:
            print(f"  MISMATCH {name!r}: orig={len(o)} fix={len(f2)}")
print(f"  不一致 entry 数 = {mismatch} / {len(ar.toc)-len(replace_names)}")

os.remove(TEMP_PKG)
print(f"\n[DONE] {DST_EXE}")

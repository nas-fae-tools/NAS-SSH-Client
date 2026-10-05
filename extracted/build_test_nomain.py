# 实验：重建一个"不替换 main 模块"的版本（main = 1407 原始），验证拖动是否恢复
import os, struct, zlib
from PyInstaller.archive.readers import CArchiveReader

SRC_EXE = r"C:\Users\2721\Desktop\ugreen-NAS-SSH-Client.exe"   # 当前是 v1.7（main=1407, 前端=v1.7）
DST_EXE = r"C:\Users\2721\Desktop\workbuddy\ugreen-NAS-SSH-Client-test-nomain.exe"
SOURCE_PUBLIC = r"C:\Users\2721\WorkBuddy\2026-08-21-15-23-39\source\public"

# 只替换前端 4 文件，不碰 main
REPLACE_MAP = {
    'public\\css\\style.css': os.path.join(SOURCE_PUBLIC, 'css', 'style.css'),
    'public\\index.html':     os.path.join(SOURCE_PUBLIC, 'index.html'),
    'public\\js\\sftp.js':    os.path.join(SOURCE_PUBLIC, 'js', 'sftp.js'),
    'public\\js\\device.js':  os.path.join(SOURCE_PUBLIC, 'js', 'device.js'),
}
COMPRESS_LEVEL = 9
TOC_ENTRY_HEADER_LEN = 18

with open(SRC_EXE, 'rb') as f:
    whole = f.read()
ar = CArchiveReader(SRC_EXE)
bootloader_size = ar._start_offset
archive_start = bootloader_size
with open(SRC_EXE, 'rb') as f:
    f.seek(-88, os.SEEK_END)
    cookie = f.read(88)
    magic, archive_length, toc_offset_abs, toc_length, pyvers, pylib_name = struct.unpack('!8sIIII64s', cookie)

replace_data = {}
for name, path in REPLACE_MAP.items():
    with open(path, 'rb') as f:
        raw = f.read()
    replace_data[name] = (zlib.compress(raw, 9), len(raw))

toc_items = list(ar.toc.items())
for name in REPLACE_MAP:
    assert name in ar.toc

new_data_parts = []
new_toc_meta = []
for name, t in toc_items:
    off, clen, ulen, flag, tc = t
    if name in replace_data:
        comp, uncomp = replace_data[name]
        data_offset = sum(len(p) for p in new_data_parts)
        new_data_parts.append(comp)
        new_toc_meta.append((data_offset, len(comp), uncomp, int(flag), tc, name))
    else:
        abs_off = archive_start + off
        chunk = whole[abs_off: abs_off + clen]
        data_offset = sum(len(p) for p in new_data_parts)
        new_data_parts.append(chunk)
        new_toc_meta.append((data_offset, clen, ulen, int(flag), tc, name))
new_data_blob = b''.join(new_data_parts)
serialized_parts = []
for data_offset, clen, ulen, flag, tc, name in new_toc_meta:
    name_bytes = name.encode('utf-8')
    name_length = len(name_bytes) + 1
    entry_length = TOC_ENTRY_HEADER_LEN + name_length
    if entry_length % 16 != 0:
        name_length += 16 - (entry_length % 16)
    entry_length_actual = TOC_ENTRY_HEADER_LEN + name_length
    part = struct.pack(
        f'!IIIIBc{name_length}s',
        entry_length_actual, data_offset, clen, ulen, flag,
        tc.encode('ascii'), name_bytes)
    serialized_parts.append(part)
toc_data = b''.join(serialized_parts)
toc_offset_new = len(new_data_blob)
archive_length_new = toc_offset_new + len(toc_data) + 88
TEMP = DST_EXE + '.pkg.tmp'
if os.path.isfile(TEMP):
    os.remove(TEMP)
with open(TEMP, 'wb') as fp:
    fp.write(new_data_blob)
    fp.write(toc_data)
    fp.write(struct.pack('!8sIIII64s', b'MEI\x0c\x0b\n\x0b\x0e',
                         archive_length_new, toc_offset_new, len(toc_data),
                         pyvers, pylib_name.rstrip(b'\0').ljust(64, b'\0')))
with open(SRC_EXE, 'rb') as src:
    bootloader = src.read(bootloader_size)
with open(DST_EXE, 'wb') as out:
    out.write(bootloader)
    with open(TEMP, 'rb') as pkg:
        while True:
            c = pkg.read(64 * 1024)
            if not c:
                break
            out.write(c)
os.remove(TEMP)
print("built test exe (main=1407 original, frontend=v1.8):", DST_EXE, os.path.getsize(DST_EXE))

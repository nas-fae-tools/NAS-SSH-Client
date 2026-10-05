"""
v1.20 弹窗标题栏支持拖动窗口：以 v1.19 手术版为基底（保留 1407 原始 main +
最大化修复 + SSH 连接修复 + 前端），仅替换前端文件，给 .modal-head 添加
-webkit-app-region: drag，关闭按钮保持 no-drag。
"""
import os, struct, zlib
from PyInstaller.archive.readers import CArchiveReader

SRC_EXE = r"C:\Users\2721\Desktop\workbuddy\backup\ugreen-NAS-SSH-Client-v1.19-20260825.exe"
DST_EXE = r"C:\Users\2721\Desktop\workbuddy\ugreen-NAS-SSH-Client.exe"
SOURCE_PUBLIC = r"C:\Users\2721\WorkBuddy\2026-08-21-15-23-39\source\public"

COMPRESS_LEVEL = 9
TOC_ENTRY_HEADER_LEN = 18

REPLACE_FRONTEND = {
    "public\\index.html": os.path.join(SOURCE_PUBLIC, "index.html"),
    "public\\css\\style.css": os.path.join(SOURCE_PUBLIC, "css", "style.css"),
    "public\\js\\app.js": os.path.join(SOURCE_PUBLIC, "js", "app.js"),
    "public\\js\\sftp.js": os.path.join(SOURCE_PUBLIC, "js", "sftp.js"),
    "public\\js\\device.js": os.path.join(SOURCE_PUBLIC, "js", "device.js"),
    "public\\js\\tool.js": os.path.join(SOURCE_PUBLIC, "js", "tool.js"),
}

# ---- 1. 读取并压缩前端源文件 ----
ALL_REPLACE = {}
for entry_name, src_path in REPLACE_FRONTEND.items():
    raw = open(src_path, "rb").read()
    comp = zlib.compress(raw, COMPRESS_LEVEL)
    ALL_REPLACE[entry_name] = (comp, len(raw))
    print(f"[INFO] {entry_name}: src={len(raw)} -> comp={len(comp)}")

# ---- 2. 重建 CArchive：仅替换前端文件，其余原样 ----
ar = CArchiveReader(SRC_EXE)
with open(SRC_EXE, "rb") as f:
    whole = f.read()

bootloader_size = ar._start_offset
archive_start = bootloader_size
with open(SRC_EXE, "rb") as f:
    f.seek(-88, os.SEEK_END)
    cookie = f.read(88)
    magic, archive_length, toc_offset_abs, toc_length, pyvers, pylib_name = struct.unpack("!8sIIII64s", cookie)

for name in ALL_REPLACE:
    assert name in ar.toc, f"TOC 缺 {name}"

toc_items = list(ar.toc.items())
new_data_parts = []
new_toc_meta = []
for name, t in toc_items:
    off, clen, ulen, flag, tc = t
    if name in ALL_REPLACE:
        comp, uncomp = ALL_REPLACE[name]
        data_offset = sum(len(p) for p in new_data_parts)
        new_data_parts.append(comp)
        new_toc_meta.append((data_offset, len(comp), uncomp, int(flag), tc, name))
    else:
        abs_off = archive_start + off
        chunk = whole[abs_off: abs_off + clen]
        if len(chunk) != clen:
            raise SystemExit(f"[FATAL] 切片长度不匹配 {name}: {len(chunk)}!={clen}")
        data_offset = sum(len(p) for p in new_data_parts)
        new_data_parts.append(chunk)
        new_toc_meta.append((data_offset, clen, ulen, int(flag), tc, name))

new_data_blob = b"".join(new_data_parts)
print(f"[INFO] 新数据区长度 = {len(new_data_blob)}")

serialized_parts = []
for data_offset, clen, ulen, flag, tc, name in new_toc_meta:
    name_bytes = name.encode("utf-8")
    name_length = len(name_bytes) + 1
    entry_length = TOC_ENTRY_HEADER_LEN + name_length
    if entry_length % 16 != 0:
        name_length += 16 - (entry_length % 16)
    entry_length_actual = TOC_ENTRY_HEADER_LEN + name_length
    part = struct.pack(
        f"!IIIIBc{name_length}s",
        entry_length_actual, data_offset, clen, ulen, flag,
        tc.encode("ascii"), name_bytes)
    serialized_parts.append(part)
toc_data = b"".join(serialized_parts)
toc_offset_new = len(new_data_blob)
archive_length_new = toc_offset_new + len(toc_data) + 88

TEMP = DST_EXE + f".pkg.{os.getpid()}.tmp"
with open(TEMP, "wb") as fp:
    fp.write(new_data_blob)
    fp.write(toc_data)
    fp.write(struct.pack("!8sIIII64s", b"MEI\x0c\x0b\n\x0b\x0e",
                         archive_length_new, toc_offset_new, len(toc_data),
                         pyvers, pylib_name.rstrip(b"\0").ljust(64, b"\0")))
with open(SRC_EXE, "rb") as src:
    bootloader = src.read(bootloader_size)
with open(DST_EXE, "wb") as out:
    out.write(bootloader)
    with open(TEMP, "rb") as pkg:
        while True:
            c = pkg.read(64 * 1024)
            if not c:
                break
            out.write(c)
# 不删除 TEMP（safe-delete 可能拦截），改用重命名归档
if os.path.isfile(TEMP):
    try:
        os.rename(TEMP, TEMP + ".old")
    except Exception:
        pass
print(f"[OK] 拼接完成, dst size = {os.path.getsize(DST_EXE)}")

# ---- 3. 验证 ----
ar2 = CArchiveReader(DST_EXE)
print(f"[VERIFY] dst entries = {len(ar2.toc)}")
mismatch = 0
for name in ar.toc:
    if name in ALL_REPLACE:
        continue
    o = ar.extract(name)
    f2 = ar2.extract(name)
    if o != f2:
        mismatch += 1
        if mismatch <= 10:
            print(f"  MISMATCH {name}: {len(o)} vs {len(f2)}")
print(f"[VERIFY] 非替换 entry 不一致数 = {mismatch} / {len(ar.toc)-len(ALL_REPLACE)}")

# 确认 style.css 已包含 modal-head drag 标记（flag=1，extract 已解压）
new_css = ar2.extract("public\\css\\style.css").decode("utf-8")
assert "-webkit-app-region: drag" in new_css and ".modal-head" in new_css, "style.css 改动未写入"
print("[VERIFY] style.css 含 .modal-head 的 drag 区域")
print(f"[DONE] {DST_EXE}")

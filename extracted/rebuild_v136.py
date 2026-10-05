"""
v1.36：弹窗头部拖动窗口（重做 v1.20~v1.21 放弃的功能）。

背景：v1.21 的 initModalDrag 调用的 window.start_drag() / api.window_start_drag
在 pywebview 6.2.1 与后端 WindowApi 中均不存在，是静默空操作——当年"放弃"的真正原因。

修复（纯前端三文件，不动 PYZ）：
1) index.html：全部 6 个 .modal-head（新建连接/保存/重命名/删除确认/设置/服务监控）
   加 pywebview-drag-region 类，复用 pywebview 原生拖动机制（与标题栏 #titlebar 同一套，
   久经验证：mousedown 后 mousemove → pywebviewMoveWindow → window.move()）。
2) style.css：.modal-head 加 user-select: none（与标题栏一致，防拖动误选标题文字）。
3) app.js：删除 initModalDrag 死代码及其调用，留注释说明机制。

以 v1.35 正式 exe 为基底手术替换前端三文件，等长版本号 patch 1.35 -> 1.36。
构建到临时名，校验通过后覆盖正式名。
"""
import os, struct, zlib, re, datetime

SRC_EXE = r"C:\Users\2721\Desktop\workbuddy\ugreen-NAS-SSH-Client.exe"   # v1.35 基底（只读）
DST_EXE = r"C:\Users\2721\Desktop\workbuddy\ugreen-NAS-SSH-Client.v1.36.new.exe"
SOURCE_DIR = r"C:\Users\2721\Desktop\workbuddy\NAS-SSH-Client-dev-kit\source"

import sys
sys.path.insert(0, r"C:\Users\2721\.workbuddy\binaries\python\envs\build611\Lib\site-packages")
from PyInstaller.archive.readers import CArchiveReader

COMPRESS_LEVEL = 9
TOC_ENTRY_HEADER_LEN = 18

# ---- 1. 准备前端替换 ----
REPLACE_FRONTEND = {
    r"public\index.html": os.path.join(SOURCE_DIR, "public", "index.html"),
    r"public\css\style.css": os.path.join(SOURCE_DIR, "public", "css", "style.css"),
    r"public\js\app.js": os.path.join(SOURCE_DIR, "public", "js", "app.js"),
}
ALL_REPLACE = {}
for entry_name, src_path in REPLACE_FRONTEND.items():
    raw = open(src_path, "rb").read()
    comp = zlib.compress(raw, COMPRESS_LEVEL)
    ALL_REPLACE[entry_name] = (comp, len(raw))
    print(f"[INFO] {entry_name}: src={len(raw)} -> comp={len(comp)}")

# ---- 2. 重建 CArchive ----
ar = CArchiveReader(SRC_EXE)
whole = open(SRC_EXE, "rb").read()
bootloader_size = ar._start_offset

with open(SRC_EXE, "rb") as f:
    f.seek(-88, os.SEEK_END)
    cookie = f.read(88)
    _magic, _al, _to, _tl, pyvers, pylib_name = struct.unpack("!8sIIII64s", cookie)
pylib_name = pylib_name.rstrip(b"\0").ljust(64, b"\0")
print(f"[INFO] 基底 cookie: pyvers={pyvers} pylib={pylib_name.rstrip(b'\\0').decode()}")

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
        abs_off = bootloader_size + off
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

with open(SRC_EXE, "rb") as src:
    bootloader = src.read(bootloader_size)
with open(DST_EXE, "wb") as out:
    out.write(bootloader)
    out.write(new_data_blob)
    out.write(toc_data)
    out.write(struct.pack("!8sIIII64s", b"MEI\x0c\x0b\n\x0b\x0e",
                         archive_length_new, toc_offset_new, len(toc_data),
                         pyvers, pylib_name))
print(f"[OK] 拼接完成, dst={DST_EXE} size={os.path.getsize(DST_EXE)}")

# ---- 3. 验证 ----
ar2 = CArchiveReader(DST_EXE)
print(f"[VERIFY] dst entries = {len(ar2.toc)}")
assert len(ar2.toc) == 325, f"条目数应为 325，实际 {len(ar2.toc)}"

html = ar2.extract(r"public\index.html").decode("utf-8")
n_drag = html.count("modal-head pywebview-drag-region")
assert n_drag == 6, f"index.html 应有 6 处 modal-head 拖动类，实际 {n_drag}"
print("[VERIFY] index.html 6 处弹窗头部已加 pywebview-drag-region")

css = ar2.extract(r"public\css\style.css").decode("utf-8")
assert "cursor: move; user-select: none;" in css, "style.css 未加 user-select"
print("[VERIFY] style.css .modal-head user-select 已加")

js = ar2.extract(r"public\js\app.js").decode("utf-8")
assert "function initModalDrag" not in js, "app.js 死代码 initModalDrag 未删除"
assert "v1.36 重做" in js, "app.js 缺少 v1.36 说明注释"
assert "stopPropagation" in js, "app.js v1.35 修复仍在"
print("[VERIFY] app.js 死代码已删、v1.35 修复保留")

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
assert mismatch == 0, "存在非替换 entry 不一致！"

# ---- 4. 等长版本号 patch 1.35 -> 1.36 ----
data = open(DST_EXE, "rb").read()
txt = data.decode("utf-16-le", "ignore")
m = re.search(r"1\.35\.2026\.\d{3,4}-\d{4}", txt)
if not m:
    raise SystemExit("[FATAL] 未找到 v1.35 版本串")
old_ver = m.group(0)
t = datetime.datetime.now()
new_ver = f"1.36.2026.828-{t.hour:02d}{t.minute:02d}"
assert len(new_ver) == len(old_ver), f"版本串长度不一致 {len(new_ver)} != {len(old_ver)}"
old_b = old_ver.encode("utf-16-le")
new_b = new_ver.encode("utf-16-le")
cnt = data.count(old_b)
assert cnt >= 1, "未找到旧版本串二进制"
data2 = data.replace(old_b, new_b)
assert len(data2) == len(data), "替换后长度变化"
open(DST_EXE, "wb").write(data2)
chk = open(DST_EXE, "rb").read().decode("utf-16-le", "ignore")
assert new_ver in chk and old_ver not in chk, "版本串 patch 校验失败"
print(f"[VERSION] 已将 {old_ver} -> {new_ver} (替换 {cnt} 处)")
print(f"[DONE] {DST_EXE}")

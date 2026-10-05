"""
v1.41：修复 v1.35 误杀标题栏拖动 + 加宽硬盘健康弹窗。

1) 窗口拖动修复：v1.35 capture 阶段 mousedown 监听在"顶边 8px 命中缩放"时
   stopPropagation 阻断 pywebview 拖动——但整段顶边都被标题栏占满，根本没有"顶边
   缩放"这种可点场景，结果把整个标题栏的拖动一并误杀。修正：mousedown 处理器先
   检查目标是否在 .pywebview-drag-region（标题栏/弹窗头部）内，是则早 return 让
   pywebview 正常处理；仅在真边缘热区（非标题栏）才阻断拖动走缩放。边缘缩放
   抗闪的修复本身仍然有效（左/右/下/角区域的停传播仍然必要）。
2) SMART 弹窗加宽：.modal 默认 540px 显示 10 列属性表挤，新增 .modal-wide
   (900px)，smart-modal 改用 modal-wide。

手术：仅前端 3 文件替换（index.html / app.js / style.css），不动 PYZ。
以 v1.40 正式 exe 为基底，等长版本号 patch 1.40 -> 1.41。
"""
import os, sys, struct, zlib, re, datetime

SRC_EXE = r"C:\Users\2721\Desktop\workbuddy\ugreen-NAS-SSH-Client.exe"   # v1.40 基底
DST_EXE = r"C:\Users\2721\Desktop\workbuddy\ugreen-NAS-SSH-Client.v1.41.new.exe"
SOURCE_DIR = r"C:\Users\2721\Desktop\workbuddy\NAS-SSH-Client-dev-kit\source"

sys.path.insert(0, r"C:\Users\2721\.workbuddy\binaries\python\envs\build611\Lib\site-packages")
from PyInstaller.archive.readers import CArchiveReader

COMPRESS_LEVEL = 9
TOC_ENTRY_HEADER_LEN = 18

REPLACE_FRONTEND = {
    r"public\index.html": os.path.join(SOURCE_DIR, "public", "index.html"),
    r"public\js\app.js": os.path.join(SOURCE_DIR, "public", "js", "app.js"),
    r"public\css\style.css": os.path.join(SOURCE_DIR, "public", "css", "style.css"),
}
ALL_REPLACE = {}
for entry_name, src_path in REPLACE_FRONTEND.items():
    raw = open(src_path, "rb").read()
    comp = zlib.compress(raw, COMPRESS_LEVEL)
    ALL_REPLACE[entry_name] = (comp, len(raw))
    print(f"[INFO] {entry_name}: src={len(raw)} -> comp={len(comp)}")

ar = CArchiveReader(SRC_EXE)
whole = open(SRC_EXE, "rb").read()
bootloader_size = ar._start_offset
with open(SRC_EXE, "rb") as f:
    f.seek(-88, os.SEEK_END)
    cookie = f.read(88)
    _m, _a, _to, _tl, pyvers, pylib_name = struct.unpack("!8sIIII64s", cookie)
pylib_name = pylib_name.rstrip(b"\0").ljust(64, b"\0")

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
serialized_parts = []
for data_offset, clen, ulen, flag, tc, name in new_toc_meta:
    name_bytes = name.encode("utf-8")
    name_length = len(name_bytes) + 1
    entry_length = TOC_ENTRY_HEADER_LEN + name_length
    if entry_length % 16 != 0:
        name_length += 16 - (entry_length % 16)
    entry_length_actual = TOC_ENTRY_HEADER_LEN + name_length
    serialized_parts.append(struct.pack(
        f"!IIIIBc{name_length}s",
        entry_length_actual, data_offset, clen, ulen, flag,
        tc.encode("ascii"), name_bytes))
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

# ---- 验证 ----
ar2 = CArchiveReader(DST_EXE)
print(f"[VERIFY] dst entries = {len(ar2.toc)}")
assert len(ar2.toc) == 325

html2 = ar2.extract(r"public\index.html").decode("utf-8")
assert 'class="modal modal-wide"' in html2, "index.html smart-modal 未应用 modal-wide"
print("[VERIFY] index.html: smart-modal 已加宽 (modal-wide)")

js2 = ar2.extract(r"public\js\app.js").decode("utf-8")
# 关键修复存在
assert "pywebview-drag-region" in js2 and "closest" in js2, "app.js 缺拖动区早 return 逻辑"
# 旧逻辑（无早 return）也保留——保证所有方向仍受保护
assert "stopPropagation" in js2, "v1.35 stopPropagation 防护丢失"
# v1.36 弹窗拖动逻辑保留
assert "window_start_drag" in js2, "v1.36 弹窗拖动丢失"
# v1.39 SMART 逻辑保留
assert "get_smart_info" not in js2  # get_smart_info 是后端
assert "smart-detail-toggle" in js2, "v1.40 详细参数逻辑丢失"
print("[VERIFY] app.js: 拖动修复 + v1.35/v1.36/v1.39/v1.40 全部保留")

css2 = ar2.extract(r"public\css\style.css").decode("utf-8")
assert ".modal-wide" in css2 and "width: 900px" in css2, "style.css 缺 modal-wide"
print("[VERIFY] style.css: modal-wide (900px) 存在")

mismatch = 0
for name in ar.toc:
    if name in ALL_REPLACE: continue
    if ar.extract(name) != ar2.extract(name): mismatch += 1
print(f"[VERIFY] 非替换 entry 不一致数 = {mismatch} / {len(ar.toc)-len(ALL_REPLACE)}")
assert mismatch == 0

# ---- 版本号 patch 1.40 -> 1.41 ----
data = open(DST_EXE, "rb").read()
txt = data.decode("utf-16-le", "ignore")
m = re.search(r"1\.40\.2026\.\d{3,4}-\d{4}", txt)
if not m: raise SystemExit("[FATAL] 未找到 v1.40 版本串")
old_ver = m.group(0)
t = datetime.datetime.now()
new_ver = f"1.41.2026.829-{t.hour:02d}{t.minute:02d}"
assert len(new_ver) == len(old_ver)
old_b = old_ver.encode("utf-16-le")
new_b = new_ver.encode("utf-16-le")
cnt = data.count(old_b)
assert cnt >= 1
data2 = data.replace(old_b, new_b)
assert len(data2) == len(data)
open(DST_EXE, "wb").write(data2)
chk = open(DST_EXE, "rb").read().decode("utf-16-le", "ignore")
assert new_ver in chk and old_ver not in chk
print(f"[VERSION] 已将 {old_ver} -> {new_ver} (替换 {cnt} 处)")
print(f"[DONE] {DST_EXE}")

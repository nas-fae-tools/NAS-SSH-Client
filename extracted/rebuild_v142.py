"""
v1.42：标题栏拖动彻底重做（自研 SetWindowPos 路径）+ 恢复顶边/上角缩放。

背景（v1.40/1.41 用户连续反馈"窗口无法拖动"）：
pywebview 6.2.1 的 JS 拖动机制（customize.js: onBodyMouseDown → mousemove →
window.move()）在本机 WebView2 上实测不可靠——v1.34 时代它至少会与缩放打架（闪烁
证明其活跃），但 v1.40/1.41 期间无论放行还是阻断都无法拖动窗口。依赖它的方案全部失败：
- v1.36：给 .modal-head 加 pywebview-drag-region 类 → 无效
- v1.37：后端 WM_NCLBUTTONDOWN HTCAPTION → 无效
- v1.41：放行 drag-region 内 mousedown 让 pywebview 处理 → 仍无效，还误杀了顶边缩放

v1.42 方案（不依赖 pywebview 任何内部行为）：
标题栏拖动改用与边缘缩放完全同一套、久经验证的路径：
  前端 mousedown（capture）记录 GetWindowRect 基准 + setPointerCapture（拖出窗口不中断）
  → mousemove 算目标几何（rAF 节流）→ 后端 resize_from_edge("move", x, y, w, h)
  → ctypes SetWindowPos 一次性设完整外框（与缩放同 API，用户已验证可用）。
规则：
  - 标题栏（非按钮、非边缘 8px）→ 拖动窗口
  - 视口边缘 8px / 四角（含标题栏顶边）→ 缩放（恢复 v1.35~v1.40 行为）
  - 标题栏按钮 → 放行（click 正常）
  - 两种场景统一 stopPropagation 阻断 pywebview JS 拖动，杜绝机制打架
  - 松手时补一次最终位置（覆盖 rAF 节流丢的最后一帧）

手术：仅前端替换 public/js/app.js（后端 resize_from_edge 已支持任意几何无需改）。
以 v1.41 正式 exe 为基底，等长版本号 patch 1.41 -> 1.42。
"""
import os, sys, struct, zlib, re, datetime

SRC_EXE = r"C:\Users\2721\Desktop\workbuddy\ugreen-NAS-SSH-Client.exe"   # v1.41 基底
DST_EXE = r"C:\Users\2721\Desktop\workbuddy\ugreen-NAS-SSH-Client.v1.42.new.exe"
SOURCE_DIR = r"C:\Users\2721\Desktop\workbuddy\NAS-SSH-Client-dev-kit\source"

sys.path.insert(0, r"C:\Users\2721\.workbuddy\binaries\python\envs\build611\Lib\site-packages")
from PyInstaller.archive.readers import CArchiveReader

COMPRESS_LEVEL = 9
TOC_ENTRY_HEADER_LEN = 18

REPLACE_FRONTEND = {
    r"public\js\app.js": os.path.join(SOURCE_DIR, "public", "js", "app.js"),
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

js2 = ar2.extract(r"public\js\app.js").decode("utf-8")
# v1.42 自研拖动
assert "v1.42 窗口拖动" in js2, "缺 v1.42 拖动注释"
assert "dragging" in js2 and "sendDragMove" in js2, "缺自研拖动实现"
assert 'resize_from_edge("move"' in js2, "拖动未复用 resize_from_edge"
assert "setPointerCapture" in js2, "缺指针捕获"
# 顶边缩放恢复（v1.41 早返回已删除）
assert 'closest(".pywebview-drag-region")) return' not in js2, "v1.41 早 return 残留"
assert "titlebar-actions" in js2, "缺按钮放行"
# 历史功能保留
assert "stopPropagation" in js2, "阻断 pywebview 拖动丢失"
assert "smart-detail-toggle" in js2, "v1.40 SMART 详细参数丢失"
assert "window_start_drag" in js2, "initModalDrag 丢失"
print("[VERIFY] app.js: 自研拖动 + 顶边缩放恢复 + 历史功能全保留")

mismatch = 0
for name in ar.toc:
    if name in ALL_REPLACE: continue
    if ar.extract(name) != ar2.extract(name): mismatch += 1
print(f"[VERIFY] 非替换 entry 不一致数 = {mismatch} / {len(ar.toc)-len(ALL_REPLACE)}")
assert mismatch == 0

# ---- 版本号 patch 1.41 -> 1.42 ----
data = open(DST_EXE, "rb").read()
txt = data.decode("utf-16-le", "ignore")
m = re.search(r"1\.41\.2026\.\d{3,4}-\d{4}", txt)
if not m: raise SystemExit("[FATAL] 未找到 v1.41 版本串")
old_ver = m.group(0)
t = datetime.datetime.now()
new_ver = f"1.42.2026.829-{t.hour:02d}{t.minute:02d}"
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

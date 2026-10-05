"""
v1.35：修复 frameless 窗口「上边缘/左上角/右上角拉伸时窗口一直闪」。

根因：顶边 8px 缩放命中区落在标题栏(#titlebar.pywebview-drag-region)内。pywebview 在
document.body(bubble) 上监听 mousedown，目标在标题栏内即启动「窗口拖动」——每帧 window.move()
只挪位置不改大小；同时缩放逻辑每帧 SetWindowPos 改几何。两套几何每帧打架，窗口来回跳 = 闪。
（左/下边缘命中区不在标题栏内，故不闪；旧代码 n 方向顶部 Y 恒定仍闪，证伪了「WinForms 重排」旧理论。）

修复（仅改 public/js/app.js，不动 PYZ）：
1) initWindowResizer 的 mousedown 改 capture 阶段监听，命中缩放方向时 stopPropagation()，
   从源头阻断 pywebview 的标题栏拖动启动；边缘 8px 为缩放热区，其余标题栏区域照常拖动。
2) computeGeometry 恢复 Windows 原生缩放行为：n/nw/ne 顶部跟随鼠标、底部固定
   （此前「顶部 Y 恒定、从底部伸缩」是绕闪妥协，根因修复后不再需要）。
3) 删除「onTitleDrag && d==='n'」豁免（判定类 .titlebar-drag 与 pywebview 的
   .pywebview-drag-region 不一致导致豁免失效，是冲突漏网之鱼）。

以 v1.34 正式 exe 为基底手术替换前端 app.js，等长版本号 patch。
构建到临时名 ugreen-NAS-SSH-Client.v1.35.new.exe，校验通过后再覆盖正式名。
"""
import os, struct, zlib, re, datetime

SRC_EXE = r"C:\Users\2721\Desktop\workbuddy\ugreen-NAS-SSH-Client.exe"   # v1.34 基底（只读）
DST_EXE = r"C:\Users\2721\Desktop\workbuddy\ugreen-NAS-SSH-Client.v1.35.new.exe"  # 先构建到临时名
SOURCE_DIR = r"C:\Users\2721\Desktop\workbuddy\NAS-SSH-Client-dev-kit\source"

import sys
sys.path.insert(0, r"C:\Users\2721\.workbuddy\binaries\python\envs\build611\Lib\site-packages")
from PyInstaller.archive.readers import CArchiveReader

COMPRESS_LEVEL = 9
TOC_ENTRY_HEADER_LEN = 18

# ---- 1. 准备前端替换 ----
REPLACE_FRONTEND = {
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

# 从原 exe 尾部 cookie 读取 pyvers / pylib_name（保持与基底一致，禁止硬编码）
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

new_app = ar2.extract(r"public\js\app.js").decode("utf-8")
assert "stopPropagation" in new_app, "app.js 未写入 stopPropagation 修复"
assert '}, true);  // capture' in new_app, "app.js mousedown 未启用 capture"
assert "if (dir.includes(\"n\")) ny = (startY + startOH) - nh;" in new_app, "app.js 未恢复原生顶部跟随"
assert "onTitleDrag" not in new_app, "app.js 旧豁免逻辑未删除"
print("[VERIFY] app.js 修复标记齐全（stopPropagation / capture / 原生顶部跟随 / 豁免已删）")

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

# ---- 4. 等长版本号 patch 1.34 -> 1.35 ----
data = open(DST_EXE, "rb").read()
txt = data.decode("utf-16-le", "ignore")
m = re.search(r"1\.34\.2026\.\d{3,4}-\d{4}", txt)
if not m:
    raise SystemExit("[FATAL] 未找到 v1.34 版本串")
old_ver = m.group(0)
t = datetime.datetime.now()
new_ver = f"1.35.2026.828-{t.hour:02d}{t.minute:02d}"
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

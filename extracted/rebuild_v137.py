"""
v1.37：弹窗头部拖动窗口（v1.36 的 pywebview-drag-region 实测无法触发，v1.21 的 start_drag
API 也不存在，改为后端 Win32 系统原生移动循环——100% 可靠）。

改动：
1) 后端 source/main.py：WindowApi 类新增 window_start_drag() 方法。
   实现 ReleaseCapture + SendMessage(WM_NCLBUTTONDOWN=0xA1, HTCAPTION=2)，
   让主窗口进入系统模态移动循环，与拖动系统标题栏完全一致。
2) 前端 source/public/index.html：移除全部 6 个 .modal-head 的 pywebview-drag-region 类
   （v1.36 加的，实测 WebView2 下未触发拖动——避免与新机制干扰）。
3) 前端 source/public/js/app.js：恢复 initModalDrag 监听 .modal-head mousedown，
   调 window.pywebview.api.window_start_drag()。

手术要点：
- main 模块在 CArchive 顶层（不在 PYZ-00.pyz），flag=1 zlib 压缩的 marshal(module_code)。
- 类级手术：compile 新 main.py → 取新 WindowApi → 在旧 module 的 co_consts 中按索引替换
  WindowApi → code.replace(co_consts=...) → 重新 marshal+zlib。
- 前端 index.html/app.js 仍按普通 zlib 压缩替换（flag=1）。

以 v1.36 正式 exe 为基底，等长版本号 patch 1.36 -> 1.37。
"""
import os, sys, struct, zlib, re, datetime, types, marshal, tempfile

SRC_EXE = r"C:\Users\2721\Desktop\workbuddy\ugreen-NAS-SSH-Client.exe"   # v1.36 基底
DST_EXE = r"C:\Users\2721\Desktop\workbuddy\ugreen-NAS-SSH-Client.v1.37.new.exe"
SOURCE_DIR = r"C:\Users\2721\Desktop\workbuddy\NAS-SSH-Client-dev-kit\source"

sys.path.insert(0, r"C:\Users\2721\.workbuddy\binaries\python\envs\build611\Lib\site-packages")
from PyInstaller.archive.readers import CArchiveReader

COMPRESS_LEVEL = 9
TOC_ENTRY_HEADER_LEN = 18

def find_class(code, name):
    for c in code.co_consts:
        if isinstance(c, types.CodeType):
            if c.co_name == name: return c
            r = find_class(c, name)
            if r: return r
    return None

# ---- 1. 后端类手术：替换 main 模块内的 WindowApi ----
print("[STEP 1] 后端类手术")
new_main_src = open(os.path.join(SOURCE_DIR, "main.py"), encoding="utf-8").read()
new_main_mod = compile(new_main_src, "main.py", "exec")
new_wapi = find_class(new_main_mod, "WindowApi")
assert new_wapi is not None, "新 main.py 编译后未找到 WindowApi"
new_methods = sorted(x.co_name for x in new_wapi.co_consts if isinstance(x, types.CodeType))
assert "window_start_drag" in new_methods, f"新 WindowApi 缺 window_start_drag，方法集={new_methods}"
print(f"[INFO] 新 WindowApi 方法集 ({len(new_methods)}): {new_methods}")

ar = CArchiveReader(SRC_EXE)
old_main_raw = ar.extract("main")  # CArchiveReader 已自动 zlib 解压
old_module = marshal.loads(old_main_raw)
old_wapi = find_class(old_module, "WindowApi")
assert old_wapi is not None
# 定位旧 WindowApi 在 co_consts 中的索引
old_wapi_idx = -1
for i, c in enumerate(old_module.co_consts):
    if isinstance(c, types.CodeType) and c.co_name == "WindowApi":
        old_wapi_idx = i; break
assert old_wapi_idx >= 0, "旧 main 模块 co_consts 中未找到 WindowApi"
print(f"[INFO] WindowApi 在 co_consts 索引: {old_wapi_idx}")

# code.replace 替换 co_consts
old_consts = list(old_module.co_consts)
old_consts[old_wapi_idx] = new_wapi
new_module = old_module.replace(co_consts=tuple(old_consts))
# 编译回 marshal + zlib
new_main_marshal = marshal.dumps(new_module)
new_main_comp = zlib.compress(new_main_marshal, COMPRESS_LEVEL)
print(f"[INFO] main 模块: marshal={len(new_main_marshal)} comp={len(new_main_comp)}")

# ---- 2. 前端两文件 ----
print("[STEP 2] 前端替换")
REPLACE_FRONTEND = {
    r"public\index.html": os.path.join(SOURCE_DIR, "public", "index.html"),
    r"public\js\app.js": os.path.join(SOURCE_DIR, "public", "js", "app.js"),
}
ALL_REPLACE = {
    "main": (new_main_comp, len(new_main_marshal)),
}
for entry_name, src_path in REPLACE_FRONTEND.items():
    raw = open(src_path, "rb").read()
    comp = zlib.compress(raw, COMPRESS_LEVEL)
    ALL_REPLACE[entry_name] = (comp, len(raw))
    print(f"[INFO] {entry_name}: src={len(raw)} -> comp={len(comp)}")

# ---- 3. 重建 CArchive ----
print("[STEP 3] 重建 CArchive")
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

# ---- 4. 验证 ----
print("[STEP 4] 验证")
ar2 = CArchiveReader(DST_EXE)
print(f"[VERIFY] dst entries = {len(ar2.toc)}")
assert len(ar2.toc) == 325

# 后端：解 main，验证 WindowApi 含 window_start_drag
main_raw2 = ar2.extract("main")
mod2 = marshal.loads(main_raw2)
w2 = find_class(mod2, "WindowApi")
m2 = sorted(x.co_name for x in w2.co_consts if isinstance(x, types.CodeType))
assert "window_start_drag" in m2, f"后端 WindowApi 缺 window_start_drag，方法集={m2}"
# 同时确认其他原方法仍在（未被误删）
for m in ["window_minimize", "window_maximize", "window_close", "get_window_geometry", "resize_from_edge", "window_toggle_maximize"]:
    assert m in m2, f"原有方法 {m} 丢失！"
print(f"[VERIFY] 后端 WindowApi 方法齐全（{len(m2)} 个），含 window_start_drag")

# 前端
html2 = ar2.extract(r"public\index.html").decode("utf-8")
assert html2.count("modal-head pywebview-drag-region") == 0, "v1.36 的 pywebview-drag-region 类未清除"
assert html2.count('class="modal-head"') == 6, "弹窗头部数量异常"
print("[VERIFY] index.html 6 个 modal-head 已无 pywebview-drag-region 类")

js2 = ar2.extract(r"public\js\app.js").decode("utf-8")
assert "function initModalDrag" in js2, "app.js initModalDrag 未恢复"
assert "window_start_drag" in js2, "app.js 未调 window_start_drag API"
assert "stopPropagation" in js2, "v1.35 修复丢失"
print("[VERIFY] app.js initModalDrag 已恢复、调用后端 API、v1.35 修复保留")

# 非替换 entry 一致性
mismatch = 0
for name in ar.toc:
    if name in ALL_REPLACE: continue
    if ar.extract(name) != ar2.extract(name): mismatch += 1
print(f"[VERIFY] 非替换 entry 不一致数 = {mismatch} / {len(ar.toc)-len(ALL_REPLACE)}")
assert mismatch == 0

# ---- 5. 等长版本号 patch 1.36 -> 1.37 ----
print("[STEP 5] 版本号 patch")
data = open(DST_EXE, "rb").read()
txt = data.decode("utf-16-le", "ignore")
m = re.search(r"1\.36\.2026\.\d{3,4}-\d{4}", txt)
if not m: raise SystemExit("[FATAL] 未找到 v1.36 版本串")
old_ver = m.group(0)
t = datetime.datetime.now()
new_ver = f"1.37.2026.828-{t.hour:02d}{t.minute:02d}"
assert len(new_ver) == len(old_ver), f"版本串长度不一致 {len(new_ver)} != {len(old_ver)}"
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

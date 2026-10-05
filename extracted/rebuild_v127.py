"""
v1.27：任务栏图标点击最小化/还原。

改动：
  - main 模块函数级替换（保留其他全部逻辑）：
      * main() 内新增 _install_taskbar_minimize_hook，窗口 loaded 后安装 WndProc 子类化：
        - 给 frameless 窗口补上 WS_MINIMIZEBOX；
        - 拦截 WM_SYSCOMMAND 的 SC_MINIMIZE / SC_RESTORE / SC_MAXIMIZE；
        - 最小化前记录是否处于「工作区最大化」态，还原时若曾最大化则恢复工作区最大化。
  - 无 PYZ/前端改动。
最后做等长版本号 patch 1.26 -> 1.27。
"""
import os, struct, zlib, marshal, datetime
from PyInstaller.archive.readers import CArchiveReader

SRC_EXE = r"C:\Users\2721\Desktop\workbuddy\ugreen-NAS-SSH-Client.exe"
DST_EXE = SRC_EXE
SOURCE_ROOT = r"C:\Users\2721\WorkBuddy\2026-08-21-15-23-39\source"
COMPRESS_LEVEL = 9
TOC_ENTRY_HEADER_LEN = 18

# ---- 1. 编译 source/main.py 并提取 main 函数 code ----
with open(os.path.join(SOURCE_ROOT, "main.py"), "r", encoding="utf-8") as f:
    src_text = f.read()
src_code = compile(src_text, "main.py", "exec")
print("[INFO] 编译 main.py OK")

def find_code(co, name):
    for c in co.co_consts:
        if hasattr(c, "co_name") and c.co_name == name:
            return c
        if hasattr(c, "co_consts"):
            r = find_code(c, name)
            if r:
                return r
    return None

main_fn_code = find_code(src_code, "main")
if main_fn_code is None:
    raise SystemExit("[FATAL] source/main.py 找不到 main 函数")
print("[INFO] 提取 main 函数 code OK")

# ---- 2. main 模块函数级替换 ----
ar = CArchiveReader(SRC_EXE)
main_data = ar.extract("main")
main_code = marshal.loads(main_data)

def replace_in_consts(co, mapping):
    new_consts = list(co.co_consts)
    changed = False
    for i, c in enumerate(new_consts):
        if hasattr(c, "co_name") and c.co_name in mapping:
            new_consts[i] = mapping[c.co_name]
            changed = True
        elif hasattr(c, "co_consts"):
            rep = replace_in_consts(c, mapping)
            if rep is not None:
                new_consts[i] = rep
                changed = True
    if changed:
        return co.replace(co_consts=tuple(new_consts))
    return None

new_main_code = replace_in_consts(main_code, {"main": main_fn_code})
if new_main_code is None:
    raise SystemExit("[FATAL] 未能在 main code object 定位要替换的 main 函数")
new_main_marshalled = marshal.dumps(new_main_code)
new_main_compressed = zlib.compress(new_main_marshalled, COMPRESS_LEVEL)
print(f"[INFO] 新 main 模块: marshal={len(new_main_marshalled)} 压缩={len(new_main_compressed)}")

# ---- 3. 合并写回 CArchive（仅替换 main） ----
with open(SRC_EXE, "rb") as f:
    whole = f.read()
bootloader_size = ar._start_offset
archive_start = bootloader_size
with open(SRC_EXE, "rb") as f:
    f.seek(-88, os.SEEK_END)
    cookie = f.read(88)
    magic, archive_length, toc_offset_abs, toc_length, pyvers, pylib_name = struct.unpack("!8sIIII64s", cookie)

ALL_REPLACE = {
    "main": (new_main_compressed, len(new_main_marshalled)),
}
toc_items = list(ar.toc.items())
for name in ALL_REPLACE:
    assert name in ar.toc, f"TOC 缺 {name}"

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
if os.path.isfile(TEMP):
    try: os.remove(TEMP)
    except Exception: pass
with open(TEMP, "wb") as fp:
    fp.write(new_data_blob)
    fp.write(toc_data)
    fp.write(struct.pack("!8sIIII64s", b"MEI\x0c\x0b\n\x0b\x0e",
                         archive_length_new, toc_offset_new, len(toc_data),
                         pyvers, pylib_name.rstrip(b"\0").ljust(64, b"\0")))
try:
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
except PermissionError:
    print(f"[WARN] 写正式名被占用（PermissionError），改写到临时名")
    alt = DST_EXE.replace(".exe", f".v1.27.new.exe")
    with open(SRC_EXE, "rb") as src:
        bootloader = src.read(bootloader_size)
    with open(alt, "wb") as out:
        out.write(bootloader)
        with open(TEMP, "rb") as pkg:
            while True:
                c = pkg.read(64 * 1024)
                if not c:
                    break
                out.write(c)
    DST_EXE_FINAL = alt
else:
    os.remove(TEMP)
    DST_EXE_FINAL = DST_EXE
print(f"[OK] 拼接完成, dst={DST_EXE_FINAL} size = {os.path.getsize(DST_EXE_FINAL)}")

# ---- 4. 等长版本号 patch 1.26 -> 1.27 ----
t = datetime.datetime.now()
build = f"{t.hour:02d}{t.minute:02d}"
old_ver = "1.26.2026.825-1823"
new_ver = f"1.27.2026.825-{build}"
assert len(new_ver) == len(old_ver), f"版本号长度不等: {len(old_ver)} vs {len(new_ver)}"
data = open(DST_EXE_FINAL, "rb").read()
old_b = old_ver.encode("utf-16-le")
new_b = new_ver.encode("utf-16-le")
cnt = data.count(old_b)
assert cnt >= 1, "未找到旧版本号"
data2 = data.replace(old_b, new_b)
assert len(data2) == len(data)
open(DST_EXE_FINAL, "wb").write(data2)
print(f"[INFO] 版本 patch {old_ver} -> {new_ver} (x{cnt})")

# ---- 5. 验证 ----
ar2 = CArchiveReader(DST_EXE_FINAL)
print(f"[VERIFY] entries = {len(ar2.toc)}")
got = ar2.extract("main")
mc = marshal.loads(got)
names = [c.co_name for c in mc.co_consts if hasattr(c, "co_name")]
print(f"[VERIFY] main 含 main={'main' in names}")
# 检查新代码字符串
co_str = str(mc.co_consts)
print(f"[VERIFY] main 含 _install_taskbar_minimize_hook={'_install_taskbar_minimize_hook' in co_str}")
print(f"[VERIFY] main 含 _taskbar_wndproc={'_taskbar_wndproc' in co_str}")
print(f"[VERIFY] main 含 WM_SYSCOMMAND={'WM_SYSCOMMAND' in co_str}")
# 非替换 entry 一致性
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
chk = open(DST_EXE_FINAL, "rb").read().decode("utf-16-le", "ignore")
print(f"[VERIFY] 新版本在 exe={new_ver in chk}, 旧版本残留={old_ver in chk}")
print(f"[DONE] {DST_EXE_FINAL}")

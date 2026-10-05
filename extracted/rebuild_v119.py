"""
v1.19：在 v1.18 基础上新增「Connection closed 排查提示」。
- 重建 PYZ-00.pyz：ssh_core.connect() 在『连上后被服务器主动关闭』时追加
  NAS 终端机『仅允许本地网络访问』排查提示（所有前端失败入口都会带上）。
- 替换 CArchive 顶层 public\\js\\app.js：连接失败 toast 针对该错误额外弹 12 秒 warn 提示。
PYZ 仍按未压缩存储（flag=0，PYZ\\0 magic）；app.js 保持压缩（flag=1）。
"""
import os, struct, zlib, marshal
from PyInstaller.archive.readers import CArchiveReader, ZlibArchiveReader
from PyInstaller.archive.writers import ZlibArchiveWriter, PYZ_ITEM_MODULE, PYZ_ITEM_PKG, PYZ_ITEM_NSPKG

SRC_EXE = r"C:\Users\2721\Desktop\workbuddy\ugreen-NAS-SSH-Client.exe"
DST_EXE = r"C:\Users\2721\Desktop\workbuddy\ugreen-NAS-SSH-Client.exe"
SOURCE_SSH_CORE = r"C:\Users\2721\WorkBuddy\2026-08-21-15-23-39\source\ssh_core.py"
SOURCE_APP_JS   = r"C:\Users\2721\WorkBuddy\2026-08-21-15-23-39\source\public\js\app.js"
TEMP_PYZ = r"C:\Users\2721\WorkBuddy\2026-08-21-15-23-39\extracted\pyz_v119.pyz"

COMPRESS_LEVEL = 9
TOC_ENTRY_HEADER_LEN = 18

# ---- 1. 重新编译修复版 ssh_core ----
with open(SOURCE_SSH_CORE, "r", encoding="utf-8") as f:
    ssh_src = f.read()
ssh_code = compile(ssh_src, "ssh_core.py", "exec")
print("[INFO] 重新编译 ssh_core OK")

# ---- 2. 读取原 PYZ，重建（替换 ssh_core） ----
ar = CArchiveReader(SRC_EXE)
pyz_data = ar.extract("PYZ-00.pyz")   # flag=0，未压缩，直接是 PYZ 归档
PYZ_SRC = r"C:\Users\2721\WorkBuddy\2026-08-21-15-23-39\extracted\pyz_src_v119.pyz"
open(PYZ_SRC, "wb").write(pyz_data)
pyz = ZlibArchiveReader(PYZ_SRC)

entries = []
code_dict = {}
replaced = False
for name in pyz.toc:
    typecode, _, _ = pyz.toc[name]
    code = pyz.extract(name)
    if name == "ssh_core":
        code = ssh_code
        replaced = True
        print(f"[INFO] PYZ 内 ssh_core 已替换为修复版（原 typecode={typecode}）")
    code_dict[name] = code
    if typecode == PYZ_ITEM_PKG:
        src_path = name + "/__init__.py"
    elif typecode == PYZ_ITEM_NSPKG:
        src_path = "-"
    else:
        src_path = name + ".py"
    entries.append((name, src_path, "PYMODULE"))

assert replaced, "PYZ 内未找到 ssh_core"
new_pyz_path = TEMP_PYZ.replace(".pyz", f"_{os.getpid()}.pyz")
ZlibArchiveWriter(new_pyz_path, entries, code_dict)
new_pyz_data = open(new_pyz_path, "rb").read()
print(f"[INFO] 新 PYZ 大小 = {len(new_pyz_data)}")

# ---- 3. 准备 app.js 新内容（zlib 压缩存储） ----
with open(SOURCE_APP_JS, "r", encoding="utf-8") as f:
    app_js_bytes = f.read().encode("utf-8")
new_app_data = zlib.compress(app_js_bytes, COMPRESS_LEVEL)
print(f"[INFO] 新 app.js 大小 = {len(app_js_bytes)} (压缩 {len(new_app_data)})")

# ---- 4. 重建 CArchive：替换 PYZ-00.pyz 与 public\js\app.js，其余原样 ----
with open(SRC_EXE, "rb") as f:
    whole = f.read()
bootloader_size = ar._start_offset
archive_start = bootloader_size
with open(SRC_EXE, "rb") as f:
    f.seek(-88, os.SEEK_END)
    cookie = f.read(88)
    magic, archive_length, toc_offset_abs, toc_length, pyvers, pylib_name = struct.unpack("!8sIIII64s", cookie)

ALL_REPLACE = {
    "PYZ-00.pyz": (new_pyz_data, len(new_pyz_data)),
    "public\\js\\app.js": (new_app_data, len(app_js_bytes)),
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
try: os.remove(TEMP)
except Exception: pass
print(f"[OK] 拼接完成, dst size = {os.path.getsize(DST_EXE)}")

# ---- 5. 验证 ----
ar2 = CArchiveReader(DST_EXE)
print(f"[VERIFY] dst entries = {len(ar2.toc)}")
pyz_raw2 = ar2.extract("PYZ-00.pyz")
assert pyz_raw2.startswith(b"PYZ\x00"), f"新 PYZ magic 不对: {pyz_raw2[:8]!r}"
open(r"C:\Users\2721\WorkBuddy\2026-08-21-15-23-39\extracted\pyz_verify_v119.pyz", "wb").write(pyz_raw2)
pyz2 = ZlibArchiveReader(r"C:\Users\2721\WorkBuddy\2026-08-21-15-23-39\extracted\pyz_verify_v119.pyz")
ok_all = True
for name in pyz2.toc:
    try:
        pyz2.extract(name)
    except Exception as e:
        ok_all = False
        print(f"  [FAIL] {name}: {e!r}")
print(f"[VERIFY] PYZ 全部模块解压: {'OK' if ok_all else 'FAIL'}")
fixed = pyz2.extract("ssh_core")
print(f"[VERIFY] 新 ssh_core 含 _closed_by_remote_hint={any(getattr(c,'co_name',None)=='_closed_by_remote_hint' for c in fixed.co_consts)}")
app_ext = ar2.extract("public\\js\\app.js")
app_txt = app_ext.decode("utf-8", errors="ignore")
print(f"[VERIFY] 新 app.js 含『排查建议』={'排查建议' in app_txt}")
print(f"[VERIFY] 新 app.js 含『仅允许本地网络访问』={'仅允许本地网络访问' in app_txt}")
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
print(f"[DONE] {DST_EXE}")

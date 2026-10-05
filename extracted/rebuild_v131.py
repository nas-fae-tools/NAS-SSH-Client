"""
v1.31：
1) SSH 连接建立后增加账号可用性预检：若服务器返回 "This account is currently not available."
   则直接报错，不进入 connected 状态，避免反复重连刷屏。
2) 前端错误映射：Permission denied →「账号或密码错误」；账号不可用 →「当前账号为普通用户，请改为管理员」。

以当前 v1.30 正式 exe 为基底：
- 重建 PYZ-00.pyz，替换其中的 ssh_core 模块
- 替换前端 public\js\app.js
- 等长版本号 patch 1.30 -> 1.31
若写正式名被占用，改写到临时名 .v1.31.new.exe。
"""
import os, struct, zlib, marshal, re, datetime
from PyInstaller.archive.readers import CArchiveReader, ZlibArchiveReader
from PyInstaller.archive.writers import ZlibArchiveWriter, PYZ_ITEM_MODULE, PYZ_ITEM_PKG, PYZ_ITEM_NSPKG

SRC_EXE = r"C:\Users\2721\Desktop\workbuddy\ugreen-NAS-SSH-Client.exe"
DST_EXE = SRC_EXE
SOURCE_DIR = r"C:\Users\2721\WorkBuddy\2026-08-21-15-23-39\source"

COMPRESS_LEVEL = 9
TOC_ENTRY_HEADER_LEN = 18

# ---- 1. 重新编译修复版 ssh_core ----
SOURCE_SSH_CORE = os.path.join(SOURCE_DIR, "ssh_core.py")
with open(SOURCE_SSH_CORE, "r", encoding="utf-8") as f:
    ssh_src = f.read()
ssh_code = compile(ssh_src, "ssh_core.py", "exec")
print("[INFO] 重新编译 ssh_core OK")

# ---- 2. 读取原 PYZ，重建（替换 ssh_core） ----
ar = CArchiveReader(SRC_EXE)
pyz_data = ar.extract("PYZ-00.pyz")
PYZ_SRC = os.path.join(SOURCE_DIR, "..", "extracted", f"pyz_src_v131_{os.getpid()}.pyz")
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
        print(f"[INFO] PYZ 内 ssh_core 已替换（原 typecode={typecode}）")
    code_dict[name] = code
    if typecode == PYZ_ITEM_PKG:
        src_path = name + "/__init__.py"
    elif typecode == PYZ_ITEM_NSPKG:
        src_path = "-"
    else:
        src_path = name + ".py"
    entries.append((name, src_path, "PYMODULE"))

assert replaced, "PYZ 内未找到 ssh_core"
new_pyz_path = os.path.join(SOURCE_DIR, "..", "extracted", f"pyz_v131_{os.getpid()}.pyz")
ZlibArchiveWriter(new_pyz_path, entries, code_dict)
new_pyz_data = open(new_pyz_path, "rb").read()
print(f"[INFO] 新 PYZ 大小 = {len(new_pyz_data)}")

# ---- 3. 准备前端替换 ----
REPLACE_FRONTEND = {
    "public\\js\\app.js": os.path.join(SOURCE_DIR, "public", "js", "app.js"),
}
ALL_REPLACE = {"PYZ-00.pyz": (new_pyz_data, len(new_pyz_data))}
for entry_name, src_path in REPLACE_FRONTEND.items():
    raw = open(src_path, "rb").read()
    comp = zlib.compress(raw, COMPRESS_LEVEL)
    ALL_REPLACE[entry_name] = (comp, len(raw))
    print(f"[INFO] {entry_name}: src={len(raw)} -> comp={len(comp)}")

# ---- 4. 重建 CArchive ----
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
    alt = DST_EXE.replace(".exe", ".v1.31.new.exe")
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
    if os.path.isfile(TEMP):
        try: os.remove(TEMP)
        except Exception: pass
    DST_EXE_FINAL = DST_EXE
print(f"[OK] 拼接完成, dst={DST_EXE_FINAL} size = {os.path.getsize(DST_EXE_FINAL)}")

# ---- 5. 验证 ----
ar2 = CArchiveReader(DST_EXE_FINAL)
print(f"[VERIFY] dst entries = {len(ar2.toc)}")
# PYZ
pyz_raw2 = ar2.extract("PYZ-00.pyz")
assert pyz_raw2.startswith(b"PYZ\x00"), f"新 PYZ magic 不对: {pyz_raw2[:8]!r}"
PYZ_VERIFY = os.path.join(SOURCE_DIR, "..", "extracted", f"pyz_verify_v131_{os.getpid()}.pyz")
open(PYZ_VERIFY, "wb").write(pyz_raw2)
pyz2 = ZlibArchiveReader(PYZ_VERIFY)
ok_all = True
for name in pyz2.toc:
    try:
        pyz2.extract(name)
    except Exception as e:
        ok_all = False
        print(f"  [FAIL] {name}: {e!r}")
print(f"[VERIFY] PYZ 全部模块解压: {'OK' if ok_all else 'FAIL'}")
fixed = pyz2.extract("ssh_core")
def _all_co_names(code, found=None):
    if found is None:
        found = set()
    found.add(code.co_name)
    for c in code.co_consts:
        if hasattr(c, 'co_name'):
            _all_co_names(c, found)
    return found
assert "_check_account_available" in _all_co_names(fixed), "ssh_core 缺少 _check_account_available"
print("[VERIFY] ssh_core 已含 _check_account_available")
# 前端
new_app = ar2.extract("public\\js\\app.js").decode("utf-8")
assert "当前账号为普通用户，请改为管理员" in new_app, "app.js 未写入账号不可用提示"
assert "账号或密码错误" in new_app, "app.js 未写入账号或密码错误提示"
assert "currently not available" in new_app, "app.js 未匹配 currently not available"
print("[VERIFY] app.js 文案映射正确")

# 其余 entry 一致性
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

# ---- 6. 等长版本号 patch 1.30 -> 1.31 ----
data = open(DST_EXE_FINAL, "rb").read()
txt = data.decode("utf-16-le", "ignore")
m = re.search(r"1\.30\.2026\.\d{3,4}-\d{4}", txt)
if not m:
    raise SystemExit("[FATAL] 未找到 v1.30 版本串")
old_ver = m.group(0)
t = datetime.datetime.now()
new_ver = f"1.31.2026.826-{t.hour:02d}{t.minute:02d}"
assert len(new_ver) == len(old_ver), f"版本串长度不一致 {len(new_ver)} != {len(old_ver)}"
old_b = old_ver.encode("utf-16-le")
new_b = new_ver.encode("utf-16-le")
cnt = data.count(old_b)
assert cnt >= 1, "未找到旧版本串二进制"
data2 = data.replace(old_b, new_b)
assert len(data2) == len(data), "替换后长度变化"
open(DST_EXE_FINAL, "wb").write(data2)
chk = open(DST_EXE_FINAL, "rb").read().decode("utf-16-le", "ignore")
assert new_ver in chk and old_ver not in chk, "版本串 patch 校验失败"
print(f"[VERSION] 已将 {old_ver} -> {new_ver} (替换 {cnt} 处)")
print(f"[DONE] {DST_EXE_FINAL}")

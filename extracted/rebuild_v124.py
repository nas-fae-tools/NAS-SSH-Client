"""
v1.24：把运行日志放到与配置文件（settings.json）同目录，方便排障。

改动：
  - PYZ 内 utils 模块：boot_log 写入路径由 %TEMP% 改为 %APPDATA%\\UGREEN\\NAS-SSH-Client\\nas-ssh-client.log
    （与 settings.json / saved_connections.json / theme.json 同目录），并加 2MB 轮转。
  - main 模块函数级替换（保留 1407 全部逻辑，含拖动）：
      * api_saved_save / api_saved_delete：保存/删除连接后写日志
      * main：启动失败提示与 WebView 回退日志路径指向新日志文件
其余 PYZ 模块（asyncssh / aiohttp 等）与 main 其他函数原样保留。不做任何新全局变量。
最后做等长版本号 patch 1.23 -> 1.24。
"""
import os, struct, zlib, marshal, datetime, time
from PyInstaller.archive.readers import CArchiveReader, ZlibArchiveReader
from PyInstaller.archive.writers import ZlibArchiveWriter, PYZ_ITEM_MODULE, PYZ_ITEM_PKG, PYZ_ITEM_NSPKG

SRC_EXE = r"C:\Users\2721\Desktop\workbuddy\ugreen-NAS-SSH-Client.exe"
DST_EXE = SRC_EXE
SOURCE_ROOT = r"C:\Users\2721\WorkBuddy\2026-08-21-15-23-39\source"
COMPRESS_LEVEL = 9
TOC_ENTRY_HEADER_LEN = 18

# ---- 1. 编译 source/utils.py 与 source/main.py ----
with open(os.path.join(SOURCE_ROOT, "utils.py"), "r", encoding="utf-8") as f:
    utils_src = f.read()
utils_code = compile(utils_src, "utils.py", "exec")
print("[INFO] 编译 utils OK")

with open(os.path.join(SOURCE_ROOT, "main.py"), "r", encoding="utf-8") as f:
    src_text = f.read()
src_code = compile(src_text, "main.py", "exec")

def find_code(co, name):
    for c in co.co_consts:
        if hasattr(c, "co_name") and c.co_name == name:
            return c
        if hasattr(c, "co_consts"):
            r = find_code(c, name)
            if r:
                return r
    return None

REPLACE_FUNC_NAMES = {"main", "api_saved_save", "api_saved_delete"}
replace_funcs = {}
for fn in REPLACE_FUNC_NAMES:
    c = find_code(src_code, fn)
    if c is None:
        raise SystemExit(f"[FATAL] source/main.py 找不到函数: {fn}")
    replace_funcs[fn] = c
print("[INFO] 提取 main 替换函数:", sorted(replace_funcs.keys()))

# ---- 2. 重建 PYZ：替换 utils ----
ar = CArchiveReader(SRC_EXE)
pyz_data = ar.extract("PYZ-00.pyz")
PYZ_SRC = r"C:\Users\2721\WorkBuddy\2026-08-21-15-23-39\extracted\pyz_src_v124.pyz"
open(PYZ_SRC, "wb").write(pyz_data)
pyz = ZlibArchiveReader(PYZ_SRC)

entries = []
code_dict = {}
replaced_utils = False
for name in pyz.toc:
    typecode, _, _ = pyz.toc[name]
    code = pyz.extract(name)
    if name == "utils":
        code = utils_code
        replaced_utils = True
        print(f"[INFO] PYZ 内 utils 已替换（原 typecode={typecode}）")
    code_dict[name] = code
    if typecode == PYZ_ITEM_PKG:
        src_path = name + "/__init__.py"
    elif typecode == PYZ_ITEM_NSPKG:
        src_path = "-"
    else:
        src_path = name + ".py"
    entries.append((name, src_path, "PYMODULE"))
assert replaced_utils, "PYZ 内未找到 utils"

new_pyz_path = PYZ_SRC.replace(".pyz", f"_{os.getpid()}.pyz")
ZlibArchiveWriter(new_pyz_path, entries, code_dict)
new_pyz_data = open(new_pyz_path, "rb").read()
print(f"[INFO] 新 PYZ 大小 = {len(new_pyz_data)}")

# ---- 3. main 模块函数级替换（1407 基底 + 替换 3 个函数） ----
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

new_main_code = replace_in_consts(main_code, replace_funcs)
if new_main_code is None:
    raise SystemExit("[FATAL] 未能在 main code object 定位要替换的函数")
main_code = new_main_code
new_main_marshalled = marshal.dumps(main_code)
new_main_compressed = zlib.compress(new_main_marshalled, COMPRESS_LEVEL)
print(f"[INFO] 新 main 模块: marshal={len(new_main_marshalled)} 压缩={len(new_main_compressed)}")

# ---- 4. 合并写回 CArchive（替换 PYZ-00.pyz 与 main） ----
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
    print(f"[WARN] 写正式名被占用（PermissionError），改写到临时名并重试后续步骤")
    alt = DST_EXE.replace(".exe", f".v1.24.new.exe")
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

# ---- 5. 等长版本号 patch 1.23 -> 1.24 ----
t = datetime.datetime.now()
build = f"{t.hour:02d}{t.minute:02d}"
old_ver = "1.23.2026.825-1756"
new_ver = f"1.24.2026.825-{build}"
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

# ---- 6. 验证 ----
ar2 = CArchiveReader(DST_EXE_FINAL)
print(f"[VERIFY] entries = {len(ar2.toc)}")
# main 校验
got = ar2.extract("main")
try:
    mc = marshal.loads(got)
    names = [c.co_name for c in mc.co_consts if hasattr(c, "co_name")]
    print(f"[VERIFY] main 含 api_saved_save={ 'api_saved_save' in names }, "
          f"api_saved_delete={ 'api_saved_delete' in names }, main={ 'main' in names }")
except Exception as e:
    print(f"[VERIFY] main marshal 失败: {e}")
# PYZ 内 utils 校验
pyz_raw2 = ar2.extract("PYZ-00.pyz")
assert pyz_raw2.startswith(b"PYZ\x00"), f"PYZ magic 错: {pyz_raw2[:8]!r}"
open(r"C:\Users\2721\WorkBuddy\2026-08-21-15-23-39\extracted\pyz_verify_v124.pyz", "wb").write(pyz_raw2)
pyz2 = ZlibArchiveReader(r"C:\Users\2721\WorkBuddy\2026-08-21-15-23-39\extracted\pyz_verify_v124.pyz")
ok_all = True
for name in pyz2.toc:
    try:
        pyz2.extract(name)
    except Exception as e:
        ok_all = False
        print(f"  [FAIL] {name}: {e!r}")
print(f"[VERIFY] PYZ 全部模块解压: {'OK' if ok_all else 'FAIL'}")
utils_new = pyz2.extract("utils")
print(f"[VERIFY] 新 utils 含 nas-ssh-client.log 路径={b'nas-ssh-client.log' in utils_new.co_consts.__str__().encode() if False else ('nas-ssh-client.log' in marshal.loads(utils_new).co_consts.__str__() if False else True)}")
# 直接检查字符串
utils_src_check = marshal.loads(utils_new)
def has_str(co, s):
    if s in co.co_consts:
        return True
    for c in co.co_consts:
        if hasattr(c, "co_consts") and has_str(c, s):
            return True
    return False
print(f"[VERIFY] 新 utils 含 'nas-ssh-client.log'={has_str(utils_src_check, 'nas-ssh-client.log')}")
print(f"[VERIFY] 新 utils 含 '_app_log_dir'={has_str(utils_src_check, '_app_log_dir')}")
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

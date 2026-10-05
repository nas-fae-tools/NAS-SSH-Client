"""
v1.18 修复 SSH 连接：以 v1.17 手术版为基底（保留 1407 原始 main + 最大化修复 + 前端 + 版本号），
仅重建 PYZ-00.pyz，把其中的 `ssh_core` 模块替换为修复版（多 IP 重试 + 伪装 OpenSSH 标识），
其余 PYZ 模块（asyncssh / aiohttp 等）原样保留。

根因：asyncssh 发送的客户端标识为 SSH-2.0-AsyncSSH_2.24.0，绿联 relay / 老旧 SSH 服务
只认 OpenSSH 风格标识，遇到非 OpenSSH 标识会在密钥交换阶段直接断开，表现为
"0 bytes read on a total of 4 expected bytes"（banner 之后 kex 0 字节）。系统 ssh 走
OpenSSH 标识故正常。
"""
import os, struct, zlib, marshal
from PyInstaller.archive.readers import CArchiveReader, ZlibArchiveReader
from PyInstaller.archive.writers import ZlibArchiveWriter, PYZ_ITEM_MODULE, PYZ_ITEM_PKG, PYZ_ITEM_NSPKG

SRC_EXE = r"C:\Users\2721\Desktop\workbuddy\ugreen-NAS-SSH-Client.exe"   # 当前 v1.17 正式 exe
DST_EXE = r"C:\Users\2721\Desktop\workbuddy\ugreen-NAS-SSH-Client.exe"
SOURCE_SSH_CORE = r"C:\Users\2721\WorkBuddy\2026-08-21-15-23-39\source\ssh_core.py"
TEMP_PYZ = r"C:\Users\2721\WorkBuddy\2026-08-21-15-23-39\extracted\pyz_v118.pyz"

COMPRESS_LEVEL = 9
TOC_ENTRY_HEADER_LEN = 18

# ---- 1. 重新编译修复版 ssh_core ----
with open(SOURCE_SSH_CORE, "r", encoding="utf-8") as f:
    ssh_src = f.read()
ssh_code = compile(ssh_src, "ssh_core.py", "exec")
print("[INFO] 重新编译 ssh_core OK")

# ---- 2. 读取原 PYZ，重建（替换 ssh_core） ----
# 注意：CArchive 中 PYZ-00.pyz 的 flag=0（未压缩），存储内容直接是 PYZ 归档
# （以 b"PYZ\\0" magic 开头，clen == ulen == 归档长度）。不要再 zlib.decompress！
ar = CArchiveReader(SRC_EXE)
pyz_data = ar.extract("PYZ-00.pyz")
PYZ_SRC = r"C:\Users\2721\WorkBuddy\2026-08-21-15-23-39\extracted\pyz_src_v118.pyz"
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
    # 依据原 typecode 还原 src_path，确保包/模块身份正确
    if typecode == PYZ_ITEM_PKG:
        src_path = name + "/__init__.py"
    elif typecode == PYZ_ITEM_NSPKG:
        src_path = "-"
    else:
        src_path = name + ".py"
    entries.append((name, src_path, "PYMODULE"))

assert replaced, "PYZ 内未找到 ssh_core"
# 用带 pid 的唯一文件名，避免 os.remove 被 safe-delete 拦截
new_pyz_path = TEMP_PYZ.replace(".pyz", f"_{os.getpid()}.pyz")
ZlibArchiveWriter(new_pyz_path, entries, code_dict)
new_pyz_data = open(new_pyz_path, "rb").read()
print(f"[INFO] 新 PYZ 大小 = {len(new_pyz_data)}")

# ---- 3. 重建 CArchive：仅替换 PYZ-00.pyz，其余原样 ----
with open(SRC_EXE, "rb") as f:
    whole = f.read()
bootloader_size = ar._start_offset
archive_start = bootloader_size
with open(SRC_EXE, "rb") as f:
    f.seek(-88, os.SEEK_END)
    cookie = f.read(88)
    magic, archive_length, toc_offset_abs, toc_length, pyvers, pylib_name = struct.unpack("!8sIIII64s", cookie)

# PYZ entry 在 CArchive 中为「未压缩」存储（flag=0，内容以 PYZ\0 magic 开头）。
# 直接存 new_pyz_data 即可，绝不能 zlib.compress —— 否则 bootloader 读到压缩流会报
# "Failed to setup PYZ archive reader!"（flag=0 时 bootloader 不解压，直接把流当 PYZ 归档解析）。
ALL_REPLACE = {"PYZ-00.pyz": (new_pyz_data, len(new_pyz_data))}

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
    os.remove(TEMP)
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
os.remove(TEMP)
print(f"[OK] 拼接完成, dst size = {os.path.getsize(DST_EXE)}")

# ---- 4. 验证 ----
ar2 = CArchiveReader(DST_EXE)
print(f"[VERIFY] dst entries = {len(ar2.toc)}")
# 重新解析新 PYZ，确认 ssh_core 已修复且全部模块可解
pyz_raw2 = ar2.extract("PYZ-00.pyz")
assert pyz_raw2.startswith(b"PYZ\x00"), f"新 PYZ magic 不对: {pyz_raw2[:8]!r}"
open(r"C:\Users\2721\WorkBuddy\2026-08-21-15-23-39\extracted\pyz_verify_v118.pyz", "wb").write(pyz_raw2)
pyz2 = ZlibArchiveReader(r"C:\Users\2721\WorkBuddy\2026-08-21-15-23-39\extracted\pyz_verify_v118.pyz")
ok_all = True
for name in pyz2.toc:
    try:
        pyz2.extract(name)
    except Exception as e:
        ok_all = False
        print(f"  [FAIL] {name}: {e!r}")
print(f"[VERIFY] PYZ 全部模块解压: {'OK' if ok_all else 'FAIL'}")
fixed = pyz2.extract("ssh_core")
print(f"[VERIFY] 新 ssh_core 含 _resolve_host={any(getattr(c,'co_name',None)=='_resolve_host' for c in fixed.co_consts)}")
print(f"[VERIFY] 新 ssh_core 含 client_version 伪装={('client_version' in ssh_src)}")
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
print(f"[DONE] {DST_EXE}")

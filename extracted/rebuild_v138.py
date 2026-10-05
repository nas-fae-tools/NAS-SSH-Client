"""
v1.38：性能优化（代码审查产出，全部集中在 I/O 往返次数）。

1) ssh_core._resolve_host：同步 socket.getaddrinfo 改为事件循环异步 getaddrinfo。
   修复：DNS 解析期间阻塞整个事件循环——所有终端冻结、本地服务无响应、健康检查超时。
2) ssh_core.list_dir：listdir(仅名字) + 逐文件 stat 的 N+1 模式改为 readdir 单次往返
   （asyncssh readdir 返回名字+attrs；个别服务器属性缺失时仅对该文件回退 stat）。
   100 文件目录：~101 次 SFTP 往返 → ~1 次。
3) ssh_core.get_device_info：11~26 次顺序 conn.run（每次开新 channel + sudo 密码）改为
   单个 bash 脚本 + __NSSH38_<i>__ 分隔符输出的单次往返；Python 解析/回退逻辑不变；
   批量彻底失败（分隔段<3）自动退回逐条模式。dmidecode 等易挂命令保留条件触发的单独调用。
4) device.js：窗口最小化(document.hidden)时跳过 10s 轮询，恢复可见时立即刷一次。

手术：重建 PYZ-00.pyz 替换 ssh_core（v1.31 模式）+ 前端替换 public/js/device.js。
以 v1.37 正式 exe 为基底，等长版本号 patch 1.37 -> 1.38。
"""
import os, sys, struct, zlib, re, datetime

SRC_EXE = r"C:\Users\2721\Desktop\workbuddy\ugreen-NAS-SSH-Client.exe"   # v1.37 基底（只读）
DST_EXE = r"C:\Users\2721\Desktop\workbuddy\ugreen-NAS-SSH-Client.v1.38.new.exe"
SOURCE_DIR = r"C:\Users\2721\Desktop\workbuddy\NAS-SSH-Client-dev-kit\source"

sys.path.insert(0, r"C:\Users\2721\.workbuddy\binaries\python\envs\build611\Lib\site-packages")
from PyInstaller.archive.readers import CArchiveReader, ZlibArchiveReader
from PyInstaller.archive.writers import ZlibArchiveWriter, PYZ_ITEM_MODULE, PYZ_ITEM_PKG, PYZ_ITEM_NSPKG

COMPRESS_LEVEL = 9
TOC_ENTRY_HEADER_LEN = 18

# ---- 1. 重新编译优化版 ssh_core ----
ssh_src = open(os.path.join(SOURCE_DIR, "ssh_core.py"), encoding="utf-8").read()
ssh_code = compile(ssh_src, "ssh_core.py", "exec")
print("[INFO] 重新编译 ssh_core OK")

# ---- 2. 读取原 PYZ，重建（替换 ssh_core） ----
ar = CArchiveReader(SRC_EXE)
pyz_data = ar.extract("PYZ-00.pyz")
PYZ_SRC = os.path.join(SOURCE_DIR, "..", "extracted", f"pyz_src_v138_{os.getpid()}.pyz")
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
new_pyz_path = os.path.join(SOURCE_DIR, "..", "extracted", f"pyz_v138_{os.getpid()}.pyz")
ZlibArchiveWriter(new_pyz_path, entries, code_dict)
new_pyz_data = open(new_pyz_path, "rb").read()
print(f"[INFO] 新 PYZ 大小 = {len(new_pyz_data)}")

# ---- 3. 前端替换 ----
REPLACE_FRONTEND = {
    r"public\js\device.js": os.path.join(SOURCE_DIR, "public", "js", "device.js"),
}
ALL_REPLACE = {"PYZ-00.pyz": (new_pyz_data, len(new_pyz_data))}
for entry_name, src_path in REPLACE_FRONTEND.items():
    raw = open(src_path, "rb").read()
    comp = zlib.compress(raw, COMPRESS_LEVEL)
    ALL_REPLACE[entry_name] = (comp, len(raw))
    print(f"[INFO] {entry_name}: src={len(raw)} -> comp={len(comp)}")

# ---- 4. 重建 CArchive ----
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

# ---- 5. 验证 ----
ar2 = CArchiveReader(DST_EXE)
print(f"[VERIFY] dst entries = {len(ar2.toc)}")
assert len(ar2.toc) == 325, f"条目数应为 325，实际 {len(ar2.toc)}"

pyz_raw2 = ar2.extract("PYZ-00.pyz")
assert pyz_raw2.startswith(b"PYZ\x00"), f"新 PYZ magic 不对: {pyz_raw2[:8]!r}"
PYZ_VERIFY = os.path.join(SOURCE_DIR, "..", "extracted", f"pyz_verify_v138_{os.getpid()}.pyz")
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
assert ok_all

fixed = pyz2.extract("ssh_core")
def _collect(code, names=None, strs=None):
    """递归收集 code object 的 co_names 与字符串常量。"""
    if names is None: names = set()
    if strs is None: strs = set()
    names.update(code.co_names)
    for c in code.co_consts:
        if isinstance(c, str):
            strs.add(c)
        elif hasattr(c, "co_names"):
            _collect(c, names, strs)
    return names, strs
names, strs = _collect(fixed)
assert "getaddrinfo" in names, "ssh_core 缺异步 DNS"
assert "_DEVINFO_SCRIPT" in names, "ssh_core 缺批量采集脚本"
assert "readdir" in names, "ssh_core 缺 readdir 优化"
assert "__NSSH38_0__" in strs or any("__NSSH38_" in s for s in strs), "批量脚本分隔符缺失"
print("[VERIFY] ssh_core 三项优化标记齐全（异步DNS / 批量采集 / readdir）")

devjs = ar2.extract(r"public\js\device.js").decode("utf-8")
assert "document.hidden" in devjs, "device.js 缺可见性暂停"
assert "visibilitychange" in devjs, "device.js 缺恢复刷新"
print("[VERIFY] device.js 可见性优化齐全")

mismatch = 0
for name in ar.toc:
    if name in ALL_REPLACE:
        continue
    if ar.extract(name) != ar2.extract(name):
        mismatch += 1
print(f"[VERIFY] 非替换 entry 不一致数 = {mismatch} / {len(ar.toc)-len(ALL_REPLACE)}")
assert mismatch == 0

# ---- 6. 等长版本号 patch 1.37 -> 1.38 ----
data = open(DST_EXE, "rb").read()
txt = data.decode("utf-16-le", "ignore")
m = re.search(r"1\.37\.2026\.\d{3,4}-\d{4}", txt)
if not m:
    raise SystemExit("[FATAL] 未找到 v1.37 版本串")
old_ver = m.group(0)
t = datetime.datetime.now()
new_ver = f"1.38.2026.829-{t.hour:02d}{t.minute:02d}"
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

# 清理中间文件
for p in (PYZ_SRC, new_pyz_path, PYZ_VERIFY):
    try: os.remove(p)
    except Exception: pass

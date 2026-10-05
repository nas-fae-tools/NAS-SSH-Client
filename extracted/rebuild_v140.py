"""
v1.40：SMART 硬盘健康面板加「详细参数」展开。

前端每张磁盘卡片底部新增「▸ 详细参数（N 项）」折叠按钮，展开显示：
- SATA：完整 smartctl -A 属性表（ID/属性名/FLAG/VALUE/WORST/THRESH/TYPE/UPDATED/WHEN_FAILED/RAW_VALUE）
- NVMe：key/value 列表（固件版本/PCI ID/Temperature/Percentage Used/等所有 smartctl 报告字段）
- 同时提供「复制为文本」「导出 CSV」按钮（FAE 排障时直接贴工单 / 留档）

后端 ssh_core._parse_smart_disk 扩展：SATA 把属性行收集为 sata_attrs（含全部 10 列），
NVMe 把所有 name: value 行收集为 nvme_attrs（前端以统一表格展示）。其他关键字段解析不变。

手术：PYZ 重建替换 ssh_core + 前端 app.js/style.css 替换。
以 v1.39 正式 exe 为基底，等长版本号 patch 1.39 -> 1.40。
"""
import os, sys, struct, zlib, re, datetime, types

SRC_EXE = r"C:\Users\2721\Desktop\workbuddy\ugreen-NAS-SSH-Client.exe"   # v1.39 基底
DST_EXE = r"C:\Users\2721\Desktop\workbuddy\ugreen-NAS-SSH-Client.v1.40.new.exe"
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
PYZ_SRC = os.path.join(SOURCE_DIR, "..", "extracted", f"pyz_src_v140_{os.getpid()}.pyz")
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
    code_dict[name] = code
    if typecode == PYZ_ITEM_PKG:
        src_path = name + "/__init__.py"
    elif typecode == PYZ_ITEM_NSPKG:
        src_path = "-"
    else:
        src_path = name + ".py"
    entries.append((name, src_path, "PYMODULE"))
assert replaced, "PYZ 内未找到 ssh_core"
new_pyz_path = os.path.join(SOURCE_DIR, "..", "extracted", f"pyz_v140_{os.getpid()}.pyz")
ZlibArchiveWriter(new_pyz_path, entries, code_dict)
new_pyz_data = open(new_pyz_path, "rb").read()
print(f"[INFO] 新 PYZ 大小 = {len(new_pyz_data)}")

# ---- 3. 前端两文件 ----
REPLACE_FRONTEND = {
    r"public\js\app.js": os.path.join(SOURCE_DIR, "public", "js", "app.js"),
    r"public\css\style.css": os.path.join(SOURCE_DIR, "public", "css", "style.css"),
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

# ---- 5. 验证 ----
ar2 = CArchiveReader(DST_EXE)
print(f"[VERIFY] dst entries = {len(ar2.toc)}")
assert len(ar2.toc) == 325

pyz_raw2 = ar2.extract("PYZ-00.pyz")
assert pyz_raw2.startswith(b"PYZ\x00")
PYZ_VERIFY = os.path.join(SOURCE_DIR, "..", "extracted", f"pyz_verify_v140_{os.getpid()}.pyz")
open(PYZ_VERIFY, "wb").write(pyz_raw2)
pyz2 = ZlibArchiveReader(PYZ_VERIFY)
for name in pyz2.toc:
    pyz2.extract(name)
fixed = pyz2.extract("ssh_core")
def _collect(code, names=None, strs=None):
    if names is None: names = set()
    if strs is None: strs = set()
    names.update(code.co_names)
    for c in code.co_consts:
        if isinstance(c, str): strs.add(c)
        elif hasattr(c, "co_names"): _collect(c, names, strs)
    return names, strs
names, strs = _collect(fixed)
assert "get_smart_info" in names, "ssh_core 缺 get_smart_info"
# sata_attrs / nvme_attrs 是 _parse_smart_disk 函数的局部变量，在 co_varnames 中
def _find_func(code, fname):
    for c in code.co_consts:
        if isinstance(c, types.CodeType) and c.co_name == fname:
            return c
    for c in code.co_consts:
        if isinstance(c, types.CodeType):
            r = _find_func(c, fname)
            if r: return r
    return None
parser = _find_func(fixed, "_parse_smart_disk")
assert parser is not None, "缺 _parse_smart_disk"
assert "sata_attrs" in parser.co_varnames, "解析器缺 sata_attrs 局部变量"
assert "nvme_attrs" in parser.co_varnames, "解析器缺 nvme_attrs 局部变量"
assert any("health=unhealthy" in s for s in strs), "v1.39 unhealthy 检测丢失"
print("[VERIFY] ssh_core: get_smart_info + SATA/NVMe 属性收集均到位")

js2 = ar2.extract(r"public\js\app.js").decode("utf-8")
assert "smart-detail-toggle" in js2, "app.js 缺折叠按钮"
assert "smart-copy-btn" in js2 and "smart-csv-btn" in js2, "app.js 缺复制/导出按钮"
assert "buildText" in js2 and "buildCsv" in js2, "app.js 缺构建文本/CSV 函数"
assert "data-disk-idx" in js2, "app.js 缺按钮事件代理"
assert "stopPropagation" in js2, "v1.35 修复丢失"
print("[VERIFY] app.js: 折叠/复制/CSV 全在，v1.35 修复保留")

css2 = ar2.extract(r"public\css\style.css").decode("utf-8")
assert ".smart-detail-toggle" in css2 and ".smart-attr" in css2, "style.css 缺 SMART 详细参数样式"
print("[VERIFY] style.css 详细参数样式齐全")

mismatch = 0
for name in ar.toc:
    if name in ALL_REPLACE: continue
    if ar.extract(name) != ar2.extract(name): mismatch += 1
print(f"[VERIFY] 非替换 entry 不一致数 = {mismatch} / {len(ar.toc)-len(ALL_REPLACE)}")
assert mismatch == 0

# ---- 6. 等长版本号 patch 1.39 -> 1.40 ----
data = open(DST_EXE, "rb").read()
txt = data.decode("utf-16-le", "ignore")
m = re.search(r"1\.39\.2026\.\d{3,4}-\d{4}", txt)
if not m: raise SystemExit("[FATAL] 未找到 v1.39 版本串")
old_ver = m.group(0)
t = datetime.datetime.now()
new_ver = f"1.40.2026.829-{t.hour:02d}{t.minute:02d}"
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

for p in (PYZ_SRC, new_pyz_path, PYZ_VERIFY):
    try: os.remove(p)
    except Exception: pass

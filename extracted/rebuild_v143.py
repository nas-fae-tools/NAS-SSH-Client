"""
v1.43：SMART 检测会话独立 + 设备信息新增 UPS 状态/型号。

1) SMART 会话独立（用户反馈：切换会话后硬盘健康弹窗残留上一台机器的数据，容易误导）：
   - app.js smartCache 改为 sid -> { data, ts } 按机器独立缓存
   - 切换会话 smartOnSessionChange()：弹窗开着时重渲染当前会话数据（无缓存则显示空态）
   - 删除会话 delete smartCache[sid]
2) 设备信息新增 UPS 卡片（品牌/型号/电量/预估供电/连接方式）：
   - 后端 ssh_core.get_device_info 扩展 _DEVINFO_SCRIPT 第 23/24 段：
     cat /etc/nut/ups_server.json（绿联自有 UPS 状态，usb_ups_connected /
     snmp_ups_connected / ups_info.supplier / product_mode / battery_capacity /
     estimate_supply_time）+ upsc -l localhost 回退
   - 踩坑：ups_server.json 末尾无换行，分隔标记会黏在 JSON 结尾——已补 echo
   - 前端 device.js 渲染 UPS 卡片（已连接/未连接/无 NUT 组件三态）

手术：PYZ 重建替换 ssh_core + 前端 app.js/device.js 替换。
以 v1.42 正式 exe 为基底，等长版本号 patch 1.42 -> 1.43。
"""
import os, sys, struct, zlib, re, datetime, types

SRC_EXE = r"C:\Users\2721\Desktop\workbuddy\ugreen-NAS-SSH-Client.exe"   # v1.42 基底
DST_EXE = r"C:\Users\2721\Desktop\workbuddy\ugreen-NAS-SSH-Client.v1.43.new.exe"
SOURCE_DIR = r"C:\Users\2721\Desktop\workbuddy\NAS-SSH-Client-dev-kit\source"

sys.path.insert(0, r"C:\Users\2721\.workbuddy\binaries\python\envs\build611\Lib\site-packages")
from PyInstaller.archive.readers import CArchiveReader, ZlibArchiveReader
from PyInstaller.archive.writers import ZlibArchiveWriter, PYZ_ITEM_MODULE, PYZ_ITEM_PKG, PYZ_ITEM_NSPKG

COMPRESS_LEVEL = 9
TOC_ENTRY_HEADER_LEN = 18

# ---- 1. 重新编译 ssh_core ----
ssh_src = open(os.path.join(SOURCE_DIR, "ssh_core.py"), encoding="utf-8").read()
ssh_code = compile(ssh_src, "ssh_core.py", "exec")
print("[INFO] 重新编译 ssh_core OK")

# ---- 2. 读取原 PYZ，重建（替换 ssh_core） ----
ar = CArchiveReader(SRC_EXE)
pyz_data = ar.extract("PYZ-00.pyz")
PYZ_SRC = os.path.join(SOURCE_DIR, "..", "extracted", f"pyz_src_v143_{os.getpid()}.pyz")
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
new_pyz_path = os.path.join(SOURCE_DIR, "..", "extracted", f"pyz_v143_{os.getpid()}.pyz")
ZlibArchiveWriter(new_pyz_path, entries, code_dict)
new_pyz_data = open(new_pyz_path, "rb").read()
print(f"[INFO] 新 PYZ 大小 = {len(new_pyz_data)}")

# ---- 3. 前端两文件 ----
REPLACE_FRONTEND = {
    r"public\js\app.js": os.path.join(SOURCE_DIR, "public", "js", "app.js"),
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
PYZ_VERIFY = os.path.join(SOURCE_DIR, "..", "extracted", f"pyz_verify_v143_{os.getpid()}.pyz")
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
        elif isinstance(c, (tuple, list, frozenset, set)):
            # Python 3.13 把列表字面量存为 tuple 常量（v1.43 实测踩坑），需要递归
            for x in c:
                if isinstance(x, str): strs.add(x)
                elif hasattr(x, "co_names"): _collect(x, names, strs)
        elif hasattr(c, "co_names"): _collect(c, names, strs)
    return names, strs
names, strs = _collect(fixed)
assert any("ups_server.json" in s for s in strs), "ssh_core 缺 ups_server.json"
assert any("usb_ups_connected" in s for s in strs), "ssh_core 缺 usb_ups_connected"
assert any("upsc -l localhost" in s for s in strs), "ssh_core 缺 upsc 回退"
assert any("__NSSH38_24__" in s for s in strs), "ssh_core 缺 24 段分隔标记"
assert "get_smart_info" in names, "v1.39 SMART 丢失"
assert any("health=unhealthy" in s for s in strs), "v1.39 unhealthy 检测丢失"
def _find_func(code, fname):
    for c in code.co_consts:
        if isinstance(c, types.CodeType) and c.co_name == fname:
            return c
    for c in code.co_consts:
        if isinstance(c, types.CodeType):
            r = _find_func(c, fname)
            if r: return r
    return None
devinfo = _find_func(fixed, "get_device_info")
assert devinfo is not None, "缺 get_device_info"
assert "ups_raw" in devinfo.co_varnames and "ups_names" in devinfo.co_varnames, "get_device_info 缺 UPS 采集局部变量"
assert "usb_ok" in devinfo.co_varnames and "snmp_ok" in devinfo.co_varnames, "get_device_info 缺 UPS 状态判断局部变量"
assert "_json" in devinfo.co_varnames, "get_device_info 缺 json 导入"
print("[VERIFY] ssh_core: UPS 采集/解析 + 历史 SMART 功能全保留")

js2 = ar2.extract(r"public\js\app.js").decode("utf-8")
assert "smartOnSessionChange" in js2, "app.js 缺会话切换钩子"
assert "delete smartCache[sid]" in js2, "app.js 缺缓存清理"
assert "smartMachineLabel" in js2, "app.js 缺机器标签"
assert "resize_from_edge" in js2, "v1.42 自研拖动丢失"
assert "setPointerCapture" in js2, "v1.42 指针捕获丢失"
assert "smart-detail-toggle" in js2, "v1.40 SMART 详细参数丢失"
assert "stopPropagation" in js2, "v1.35 修复丢失"
print("[VERIFY] app.js: v1.43 会话独立 + v1.42 拖动 + 历史功能全保留")

dev2 = ar2.extract(r"public\js\device.js").decode("utf-8")
assert "ups-status" in dev2 and "ups-model" in dev2, "device.js 缺 UPS 卡片字段"
assert "ups-brand" in dev2 and "ups-batt" in dev2, "device.js 缺品牌/电量字段"
assert "ups_available" in dev2, "device.js 缺三态判断"
assert "dev-row" in dev2, "device.js 结构异常"
print("[VERIFY] device.js: UPS 卡片齐全")

mismatch = 0
for name in ar.toc:
    if name in ALL_REPLACE: continue
    if ar.extract(name) != ar2.extract(name): mismatch += 1
print(f"[VERIFY] 非替换 entry 不一致数 = {mismatch} / {len(ar.toc)-len(ALL_REPLACE)}")
assert mismatch == 0

# ---- 6. 等长版本号 patch 1.42 -> 1.43 ----
data = open(DST_EXE, "rb").read()
txt = data.decode("utf-16-le", "ignore")
m = re.search(r"1\.42\.2026\.\d{3,4}-\d{4}", txt)
if not m: raise SystemExit("[FATAL] 未找到 v1.42 版本串")
old_ver = m.group(0)
t = datetime.datetime.now()
new_ver = f"1.43.2026.{t.month}{t.day:d}-{t.hour:02d}{t.minute:02d}"
assert len(new_ver) == len(old_ver), f"版本串长度不等: {new_ver}({len(new_ver)}) vs {old_ver}({len(old_ver)})"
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

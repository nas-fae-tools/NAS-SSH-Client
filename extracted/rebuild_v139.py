"""
v1.39：新功能（基于真实 NAS 扫描验证）。

1) SMART 硬盘健康检测（新功能）：顶栏「💾 硬盘健康」按钮 + 弹窗。
   ssh_core.get_smart_info() 单次 sudo 批量往返（smartctl --scan + 逐盘 -HiA，
   __NSSH39_DEV__ 分隔），解析健康/型号/容量/温度/通电时间/磨损度/预失败指标
   （重分配扇区/待定扇区/离线无法纠正/主轴重试/NVMe Critical Warning 等）。
   main.py 新增 /api/smart 端点。
2) 服务监控 unhealthy 盲区修复：此前只查 status=exited，漏掉「仍在运行但健康检查失败」
   的容器；新增 docker ps --filter health=unhealthy 检测。

真机验证（192.168.101.41 DXP8800 Plus）：
  - SMART: /dev/sda SATA 4TB PASSED 37°C 18368h; /dev/nvme0 NVMe PASSED 36°C 6%磨损
  - unhealthy: hermes-dashboard「Up 20 hours (unhealthy)」成功捕获（此前漏检）

手术：main 整模块替换（CArchive 顶层条目，已验证 source/main.py 与 exe 结构一致）
     + PYZ 重建替换 ssh_core + 前端三文件（index.html/app.js/style.css）。
以 v1.38 正式 exe 为基底，等长版本号 patch 1.38 -> 1.39。
"""
import os, sys, struct, zlib, re, datetime, marshal

SRC_EXE = r"C:\Users\2721\Desktop\workbuddy\ugreen-NAS-SSH-Client.exe"   # v1.38 基底（只读）
DST_EXE = r"C:\Users\2721\Desktop\workbuddy\ugreen-NAS-SSH-Client.v1.39.new.exe"
SOURCE_DIR = r"C:\Users\2721\Desktop\workbuddy\NAS-SSH-Client-dev-kit\source"

sys.path.insert(0, r"C:\Users\2721\.workbuddy\binaries\python\envs\build611\Lib\site-packages")
from PyInstaller.archive.readers import CArchiveReader, ZlibArchiveReader
from PyInstaller.archive.writers import ZlibArchiveWriter, PYZ_ITEM_MODULE, PYZ_ITEM_PKG, PYZ_ITEM_NSPKG

COMPRESS_LEVEL = 9
TOC_ENTRY_HEADER_LEN = 18

# ---- 1. main 整模块替换（编译 source/main.py） ----
print("[STEP 1] main 整模块编译")
main_src = open(os.path.join(SOURCE_DIR, "main.py"), encoding="utf-8").read()
new_main_code = compile(main_src, "main.py", "exec")
# 结构自检：必须包含新端点
import types
def deep_names(code, acc=None):
    if acc is None: acc = set()
    acc.add(code.co_name)
    for c in code.co_consts:
        if isinstance(c, types.CodeType): deep_names(c, acc)
    return acc
assert "api_smart_check" in deep_names(new_main_code), "main.py 缺 api_smart_check"
assert "window_start_drag" in deep_names(new_main_code), "main.py 缺 v1.37 的 window_start_drag（回退了？）"
new_main_marshal = marshal.dumps(new_main_code)
new_main_comp = zlib.compress(new_main_marshal, COMPRESS_LEVEL)
print(f"[INFO] main: marshal={len(new_main_marshal)} comp={len(new_main_comp)}")

# ---- 2. PYZ 重建（替换 ssh_core） ----
print("[STEP 2] PYZ 重建（ssh_core）")
ssh_src = open(os.path.join(SOURCE_DIR, "ssh_core.py"), encoding="utf-8").read()
ssh_code = compile(ssh_src, "ssh_core.py", "exec")

ar = CArchiveReader(SRC_EXE)
pyz_data = ar.extract("PYZ-00.pyz")
PYZ_SRC = os.path.join(SOURCE_DIR, "..", "extracted", f"pyz_src_v139_{os.getpid()}.pyz")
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
new_pyz_path = os.path.join(SOURCE_DIR, "..", "extracted", f"pyz_v139_{os.getpid()}.pyz")
ZlibArchiveWriter(new_pyz_path, entries, code_dict)
new_pyz_data = open(new_pyz_path, "rb").read()
print(f"[INFO] 新 PYZ 大小 = {len(new_pyz_data)}")

# ---- 3. 前端三文件 ----
print("[STEP 3] 前端替换")
REPLACE_FRONTEND = {
    r"public\index.html": os.path.join(SOURCE_DIR, "public", "index.html"),
    r"public\js\app.js": os.path.join(SOURCE_DIR, "public", "js", "app.js"),
    r"public\css\style.css": os.path.join(SOURCE_DIR, "public", "css", "style.css"),
}
ALL_REPLACE = {
    "main": (new_main_comp, len(new_main_marshal)),
    "PYZ-00.pyz": (new_pyz_data, len(new_pyz_data)),
}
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

# main 模块
mod2 = marshal.loads(ar2.extract("main"))
n2 = deep_names(mod2)
assert "api_smart_check" in n2, "新 main 缺 api_smart_check"
assert "window_start_drag" in deep_names(next(c for c in mod2.co_consts if isinstance(c, types.CodeType) and c.co_name == "WindowApi")), "WindowApi 缺 window_start_drag"
print("[VERIFY] main: api_smart_check 端点 + window_start_drag 均在")

# PYZ
pyz_raw2 = ar2.extract("PYZ-00.pyz")
assert pyz_raw2.startswith(b"PYZ\x00")
PYZ_VERIFY = os.path.join(SOURCE_DIR, "..", "extracted", f"pyz_verify_v139_{os.getpid()}.pyz")
open(PYZ_VERIFY, "wb").write(pyz_raw2)
pyz2 = ZlibArchiveReader(PYZ_VERIFY)
for name in pyz2.toc:
    pyz2.extract(name)  # 解压全部（异常即抛）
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
assert any("health=unhealthy" in s for s in strs), "ssh_core 缺 unhealthy 检测"
assert "_SMART_SCRIPT" in names, "ssh_core 缺 SMART 批量脚本"
assert "getaddrinfo" in names and "readdir" in names, "v1.38 优化丢失"
print("[VERIFY] ssh_core: get_smart_info + unhealthy 检测 + v1.38 优化全在")

# 前端
html2 = ar2.extract(r"public\index.html").decode("utf-8")
assert 'id="btn-smart"' in html2 and 'id="smart-modal"' in html2, "index.html 缺 SMART 按钮/弹窗"
assert html2.count('class="modal-head"') == 7, f"弹窗数应为 7（6+smart），实际 {html2.count('class=\"modal-head\"')}"
js2 = ar2.extract(r"public\js\app.js").decode("utf-8")
assert "api/smart" in js2 and "smart-check" in js2, "app.js 缺 SMART 逻辑"
assert "stopPropagation" in js2, "v1.35 修复丢失"
css2 = ar2.extract(r"public\css\style.css").decode("utf-8")
assert ".smart-disk" in css2, "style.css 缺 SMART 卡片样式"
print("[VERIFY] 前端三件套齐全（按钮/弹窗/逻辑/样式）")

mismatch = 0
for name in ar.toc:
    if name in ALL_REPLACE: continue
    if ar.extract(name) != ar2.extract(name): mismatch += 1
print(f"[VERIFY] 非替换 entry 不一致数 = {mismatch} / {len(ar.toc)-len(ALL_REPLACE)}")
assert mismatch == 0

# ---- 6. 等长版本号 patch 1.38 -> 1.39 ----
data = open(DST_EXE, "rb").read()
txt = data.decode("utf-16-le", "ignore")
m = re.search(r"1\.38\.2026\.\d{3,4}-\d{4}", txt)
if not m: raise SystemExit("[FATAL] 未找到 v1.38 版本串")
old_ver = m.group(0)
t = datetime.datetime.now()
new_ver = f"1.39.2026.829-{t.hour:02d}{t.minute:02d}"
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

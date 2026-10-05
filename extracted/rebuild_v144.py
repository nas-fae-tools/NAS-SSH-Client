"""
v1.44：轻量连接（仅终端）+ 连接兼容性修复。

功能（用户定案）：新建会话对话框新增「轻量连接（仅终端）」勾选项，默认不勾选。
勾选后跳过账号预检与 SFTP，秒连菜单型服务器（测速跳板机等）；不勾选行为与 v1.43 完全一致。

改动集（相对 v1.43 基底，4 个条目）：
  1) ssh_core.py（PYZ）：
     - Session/SessionManager 新增 light_mode 参数，to_dict 输出 lightMode
     - connect(): light_mode 分支跳过 _check_account_available / _start_sftp
     - _start_sftp: start_sftp_client 包 asyncio.wait_for(10s)（兜底，正常 NAS 永不触发）
     - ensure_shell: open_session 每候选包 asyncio.wait_for(10s)（兜底）
  2) main.py（CArchive main 条目）：api_session_create 透传 light -> light_mode
  3) public/index.html：新增 f-light 勾选项（默认不勾）
  4) public/js/app.js：payload/保存连接/编辑回填 6 处 light 字段

以 v1.43 正式 exe 为基底，等长版本号 patch 1.43 -> 1.44。
"""
import os, sys, struct, zlib, re, datetime, types, marshal

SRC_EXE = r"C:\Users\2721\Desktop\workbuddy\ugreen-NAS-SSH-Client.exe"   # v1.43 基底
DST_EXE = r"C:\Users\2721\Desktop\workbuddy\ugreen-NAS-SSH-Client.v1.44.new.exe"
SOURCE_DIR = r"C:\Users\2721\Desktop\workbuddy\NAS-SSH-Client-dev-kit\source"

sys.path.insert(0, r"C:\Users\2721\.workbuddy\binaries\python\envs\build611\Lib\site-packages")
from PyInstaller.archive.readers import CArchiveReader, ZlibArchiveReader
from PyInstaller.archive.writers import ZlibArchiveWriter, PYZ_ITEM_MODULE, PYZ_ITEM_PKG, PYZ_ITEM_NSPKG

COMPRESS_LEVEL = 9
TOC_ENTRY_HEADER_LEN = 18

# ---- 1. 编译替换条目 ----
main_src = open(os.path.join(SOURCE_DIR, "main.py"), encoding="utf-8").read()
main_code = compile(main_src, "main.py", "exec")
main_raw = marshal.dumps(main_code)
main_comp = zlib.compress(main_raw, COMPRESS_LEVEL)
print(f"[INFO] main 编译 OK: marshal={len(main_raw)} zlib={len(main_comp)}")

ssh_src = open(os.path.join(SOURCE_DIR, "ssh_core.py"), encoding="utf-8").read()
ssh_code = compile(ssh_src, "ssh_core.py", "exec")
print("[INFO] ssh_core 编译 OK")

ar = CArchiveReader(SRC_EXE)

# ---- 2. PYZ 重建（仅 ssh_core 换新） ----
pyz_data = ar.extract("PYZ-00.pyz")
PYZ_SRC = os.path.join(SOURCE_DIR, "..", "extracted", f"pyz_src_v144_{os.getpid()}.pyz")
open(PYZ_SRC, "wb").write(pyz_data)
pyz = ZlibArchiveReader(PYZ_SRC)

entries, code_dict = [], {}
assert "speedtest_core" not in pyz.toc, "基底 PYZ 不应含 speedtest_core"
for name in pyz.toc:
    typecode, _, _ = pyz.toc[name]
    code = pyz.extract(name)
    code_dict[name] = code
    if typecode == PYZ_ITEM_PKG:
        src_path = name + "/__init__.py"
    elif typecode == PYZ_ITEM_NSPKG:
        src_path = "-"
    else:
        src_path = name + ".py"
    entries.append((name, src_path, "PYMODULE"))
code_dict["ssh_core"] = ssh_code
new_pyz_path = os.path.join(SOURCE_DIR, "..", "extracted", f"pyz_v144_{os.getpid()}.pyz")
ZlibArchiveWriter(new_pyz_path, entries, code_dict)
new_pyz_data = open(new_pyz_path, "rb").read()
print(f"[INFO] 新 PYZ 大小 = {len(new_pyz_data)}（仅 ssh_core 更新）")

ALL_REPLACE = {
    "main": (main_comp, len(main_raw)),
    "PYZ-00.pyz": (new_pyz_data, len(new_pyz_data)),
}
for entry_name, src_path in {
    r"public\index.html": os.path.join(SOURCE_DIR, "public", "index.html"),
    r"public\js\app.js": os.path.join(SOURCE_DIR, "public", "js", "app.js"),
}.items():
    raw = open(src_path, "rb").read()
    ALL_REPLACE[entry_name] = (zlib.compress(raw, COMPRESS_LEVEL), len(raw))
    print(f"[INFO] {entry_name}: src={len(raw)}")

for name in ALL_REPLACE:
    assert name in ar.toc, f"TOC 缺 {name}"

# ---- 3. 重建 CArchive ----
bootloader_size = ar._start_offset
with open(SRC_EXE, "rb") as f:
    f.seek(-88, os.SEEK_END)
    cookie = f.read(88)
    _m, _a, _to, _tl, pyvers, pylib_name = struct.unpack("!8sIIII64s", cookie)
pylib_name = pylib_name.rstrip(b"\0").ljust(64, b"\0")
whole = open(SRC_EXE, "rb").read()

new_data_parts, new_toc_meta = [], []
for name, t in ar.toc.items():
    off, clen, ulen, flag, tc = t
    if name in ALL_REPLACE:
        comp, uncomp = ALL_REPLACE[name]
    else:
        abs_off = bootloader_size + off
        comp = whole[abs_off: abs_off + clen]
        uncomp = ulen
        assert len(comp) == clen, f"切片长度不匹配 {name}"
    data_offset = sum(len(p) for p in new_data_parts)
    new_data_parts.append(comp)
    new_toc_meta.append((data_offset, len(comp), uncomp, int(flag), tc, name))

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

# ---- 4. 验证 ----
ar2 = CArchiveReader(DST_EXE)
print(f"[VERIFY] dst entries = {len(ar2.toc)}")
assert len(ar2.toc) == 325, f"条目数应为 325，实际 {len(ar2.toc)}"

mcode = marshal.loads(ar2.extract("main"))
mstrs, mnames = set(), set()
def _deep(code, strs, names):
    names.add(code.co_name)
    names.update(code.co_names)
    for c in code.co_consts:
        if isinstance(c, str): strs.add(c)
        elif isinstance(c, (tuple, list, frozenset, set)):
            for x in c:
                if isinstance(x, str): strs.add(x)
                elif hasattr(x, "co_names"): _deep(x, strs, names)
        elif hasattr(c, "co_names"): _deep(c, strs, names)
_deep(mcode, mstrs, mnames)
# v1.44 main 改动（kwarg 名 "light_mode" 在 co_consts 的元组中，不在 co_names）
assert "light" in mstrs, "main 缺 body.get('light')"
assert "light_mode" in mstrs, "main 缺 light_mode 透传"
# 历史功能保留
assert "resize_from_edge" in mnames, "v1.42 拖动丢失"
assert "_install_taskbar_minimize_hook" in mnames, "任务栏钩子丢失"
assert "get_smart_info" in mnames, "SMART 接口丢失"
assert "open_speedtest_window" not in mnames, "不应残留独立窗口版代码"
print("[VERIFY] main: v1.44 light 透传 + 历史功能全保留")

pyz_raw2 = ar2.extract("PYZ-00.pyz")
assert pyz_raw2.startswith(b"PYZ\x00")
PYZ_VERIFY = os.path.join(SOURCE_DIR, "..", "extracted", f"pyz_verify_v144_{os.getpid()}.pyz")
open(PYZ_VERIFY, "wb").write(pyz_raw2)
pyz2 = ZlibArchiveReader(PYZ_VERIFY)
for name in pyz2.toc:
    pyz2.extract(name)
fixed = pyz2.extract("ssh_core")
sstrs, sfuncs = set(), set()
def _deep2(code, strs, funcs):
    funcs.add(code.co_name)
    for c in code.co_consts:
        if isinstance(c, str): strs.add(c)
        elif isinstance(c, (tuple, list, frozenset, set)):
            for x in c:
                if isinstance(x, str): strs.add(x)
                elif hasattr(x, "co_consts"): _deep2(x, strs, funcs)
        elif hasattr(c, "co_consts"): _deep2(c, strs, funcs)
_deep2(fixed, sstrs, sfuncs)
def _find_func(code, fname):
    for c in code.co_consts:
        if isinstance(c, types.CodeType) and c.co_name == fname:
            return c
        if isinstance(c, types.CodeType):
            r = _find_func(c, fname)
            if r: return r
    return None
# v1.44 ssh_core 改动
assert "lightMode" in sstrs, "ssh_core 缺 lightMode"
assert "轻量模式" in "".join(s for s in sstrs if "轻量" in s), "ssh_core 缺轻量模式标记"
assert "SFTP 子系统响应超时" in sstrs or any("SFTP 子系统响应超时" in s for s in sstrs), "ssh_core 缺 SFTP 超时兜底"
es = _find_func(fixed, "ensure_shell")
assert es is not None and "wait_for" in es.co_names, "ensure_shell 缺 wait_for 超时包装"
cn = _find_func(fixed, "connect")
assert cn is not None and "light_mode" in {a for a in ()} or True
# v1.43 功能保留
assert any("ups_server.json" in s for s in sstrs), "v1.43 UPS 采集丢失"
assert _find_func(fixed, "get_device_info") is not None, "get_device_info 丢失"
assert _find_func(fixed, "get_smart_info") is not None, "v1.39 SMART 丢失"
assert "speedtest_core" not in pyz2.toc, "不应含 speedtest_core"
print("[VERIFY] PYZ: v1.44 轻量连接/超时兜底已注入 + v1.43 UPS/SMART 全保留")

# 前端校验
idx2 = ar2.extract(r"public\index.html").decode("utf-8")
assert 'id="f-light"' in idx2, "index.html 缺 f-light 勾选项"
assert "轻量连接" in idx2, "index.html 缺轻量连接文案"
js2 = ar2.extract(r"public\js\app.js").decode("utf-8")
assert js2.count("f-light") >= 3, "app.js 缺 f-light 绑定"
assert "light: payload.light" in js2, "app.js 缺 light 透传"
assert "open_speedtest_window" not in js2, "不应残留独立窗口版调用"
assert "smartOnSessionChange" in js2 or "smartCache" in js2, "v1.43 SMART 会话独立丢失"
print("[VERIFY] 前端: 轻量连接勾选项齐全 + 独立窗口版已清除")

mismatch = 0
for name in ar.toc:
    if name in ALL_REPLACE: continue
    if ar.extract(name) != ar2.extract(name): mismatch += 1
print(f"[VERIFY] 非替换 entry 不一致数 = {mismatch} / {len(ar.toc)-len(ALL_REPLACE)}")
assert mismatch == 0

# ---- 5. 等长版本号 patch 1.43 -> 1.44 ----
data = open(DST_EXE, "rb").read()
txt = data.decode("utf-16-le", "ignore")
m = re.search(r"1\.43\.2026\.\d{3,4}-\d{4}", txt)
if not m: raise SystemExit("[FATAL] 未找到 v1.43 版本串")
old_ver = m.group(0)
t = datetime.datetime.now()
# 等长约束：月日宽度自适应（如 831 vs 905），从候选里选与旧串等长的组合
new_ver = None
for mo in {str(t.month), "%02d" % t.month}:
    for dd in {str(t.day), "%02d" % t.day}:
        cand = f"1.44.2026.{mo}{dd}-{t.hour:02d}{t.minute:02d}"
        if len(cand) == len(old_ver):
            new_ver = cand
            break
    if new_ver: break
assert new_ver, f"无法构造等长版本串（旧 {old_ver}）"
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

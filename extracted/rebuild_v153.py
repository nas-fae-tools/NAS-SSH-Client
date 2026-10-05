"""
v1.53：连接串不完整时给出中性灰字提示（用户反馈：v1.52 完全静默无提示）。

改动集（相对 v1.52 基底，2 个条目）：
  1) public/js/app.js：applyConnText 解析失败时显示「⏳ 连接串不完整，输入完成后自动填充」
     （parse-result hint 中性灰字，不打红字）
  2) public/css/style.css：新增 .parse-result.hint 灰字样式

以 v1.52 正式 exe 为基底，等长版本号 patch 1.52 -> 1.53。
"""
import os, sys, struct, zlib, re, datetime, types, marshal

SRC_EXE = r"C:\Users\2721\Desktop\workbuddy\ugreen-NAS-SSH-Client.exe"   # v1.52 基底
DST_EXE = r"C:\Users\2721\Desktop\workbuddy\ugreen-NAS-SSH-Client.v1.53.new.exe"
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

# ---- 2. PYZ 重建（内容与基底一致，仅 ssh_core 换新编译） ----
pyz_data = ar.extract("PYZ-00.pyz")
PYZ_SRC = os.path.join(SOURCE_DIR, "..", "extracted", f"pyz_src_v153_{os.getpid()}.pyz")
open(PYZ_SRC, "wb").write(pyz_data)
pyz = ZlibArchiveReader(PYZ_SRC)

entries, code_dict = [], {}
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
new_pyz_path = os.path.join(SOURCE_DIR, "..", "extracted", f"pyz_v153_{os.getpid()}.pyz")
ZlibArchiveWriter(new_pyz_path, entries, code_dict)
new_pyz_data = open(new_pyz_path, "rb").read()
print(f"[INFO] 新 PYZ 大小 = {len(new_pyz_data)}")

ALL_REPLACE = {
    "main": (main_comp, len(main_raw)),
    "PYZ-00.pyz": (new_pyz_data, len(new_pyz_data)),
}
for entry_name, src_path in {
    r"public\index.html": os.path.join(SOURCE_DIR, "public", "index.html"),
    r"public\js\app.js": os.path.join(SOURCE_DIR, "public", "js", "app.js"),
    r"public\js\sftp.js": os.path.join(SOURCE_DIR, "public", "js", "sftp.js"),
    r"public\js\tool.js": os.path.join(SOURCE_DIR, "public", "js", "tool.js"),
    r"public\css\style.css": os.path.join(SOURCE_DIR, "public", "css", "style.css"),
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
assert "api_session_duplicate" in mnames or "api_session_duplicate" in mstrs, "main 缺 duplicate 接口"
assert " 副本" not in mstrs, "main 不应残留「副本」后缀"
assert "light_mode" in mstrs, "main 缺 light_mode 透传"
assert "resize_from_edge" in mnames, "v1.42 拖动丢失"
assert "_install_taskbar_minimize_hook" in mnames, "任务栏钩子丢失"
assert "get_smart_info" in mnames, "SMART 接口丢失"
print("[VERIFY] main: 原名 duplicate + light + 历史功能全保留")

pyz_raw2 = ar2.extract("PYZ-00.pyz")
assert pyz_raw2.startswith(b"PYZ\x00")
PYZ_VERIFY = os.path.join(SOURCE_DIR, "..", "extracted", f"pyz_verify_v153_{os.getpid()}.pyz")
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
assert "lightMode" in sstrs, "ssh_core 缺 lightMode"
assert any("ups_server.json" in s for s in sstrs), "v1.43 UPS 采集丢失"
assert _find_func(fixed, "get_device_info") is not None, "get_device_info 丢失"
assert _find_func(fixed, "get_smart_info") is not None, "v1.39 SMART 丢失"
assert _find_func(fixed, "_parse_farm") is not None, "v1.49: _parse_farm 丢失"
assert _find_func(fixed, "_farm_compare") is not None, "v1.49: _farm_compare 丢失"
assert any("__NSSH39_FARM__" in s for s in sstrs), "v1.49: FARM 分隔标记丢失"
assert any("该盘不支持 FARM 日志" in s for s in sstrs), "v1.49: 不支持文案丢失"
assert _find_func(fixed, "snapshot_create") is not None, "snapshot_create 丢失"
assert any("不可重复创建" in s for s in sstrs), "v1.50: 快照前置守卫文案缺失"
print("[VERIFY] PYZ: v1.50 快照守卫 + v1.49 FARM + 历史功能全保留")

# 前端校验
idx2 = ar2.extract(r"public\index.html").decode("utf-8")
assert 'id="f-light"' in idx2, "index.html 缺 f-light 勾选项"
assert 'id="f-parse"' not in idx2, "v1.52: f-parse 按钮应保持移除"
assert 'id="f-probe"' in idx2 and 'id="f-parse-result"' in idx2, "提示区/连通性测试误删"
js2 = ar2.extract(r"public\js\app.js").decode("utf-8")
assert "function applyConnText" in js2, "v1.52: applyConnText 缺失"
assert 'addEventListener("input", applyConnText)' in js2, "v1.52: f-conn 实时监听缺失"
assert 'getElementById("f-parse")' not in js2, "v1.52: f-parse click 监听应保持移除"
assert "已自动识别" in js2, "v1.52: 自动识别文案缺失"
# v1.53: 不完整提示
assert "连接串不完整" in js2, "v1.53: 不完整提示文案缺失"
assert 'parse-result hint' in js2, "v1.53: hint 样式类缺失"
# 历史保留
assert js2.count("defaultShellView") == 2, "v1.48: app.js 两处调用点缺失"
assert '{ defaultShellView: !(s.username === "root") }' in js2, "v1.48: selectSession root 判断缺失"
assert "showSessionCtxMenu" in js2 and "/duplicate" in js2, "v1.46: 右键复制缺失"
assert js2.count("sftpAvailable === false && !j.data.lightMode") == 2, "v1.45: SFTP toast 守卫丢失"
assert js2.count("farm-verdict") == 1, "v1.49: farm-verdict 区块缺失"
assert "const farmBlock = els[i].querySelector" in js2, "v1.49b: farm 填充代码缺失"
assert 'rawEl.textContent = dk.farm.raw || ""' in js2, "v1.49b: farm 原始日志填充缺失"
assert 'btn.classList.add("loading")' in js2, "v1.49d: 按钮 loading 逻辑缺失"
sftp2 = ar2.extract(r"public\js\sftp.js").decode("utf-8")
assert "function open(s, opts)" in sftp2, "v1.48: sftp.js open 签名缺失"
tool2 = ar2.extract(r"public\js\tool.js").decode("utf-8")
assert "dataset.hassnap" in tool2, "v1.50: LV hassnap 标记缺失"
assert "snap-exist-hint" in tool2, "v1.50: 已有快照提示条缺失"
assert "[已有快照]" in tool2, "v1.50: LV 选项标注缺失"
assert "body.dataset.snaps" in tool2, "v1.50: snaps 数据传递缺失"
assert "tool-snap-table" in tool2, "tool.js 快照表丢失"
css2 = ar2.extract(r"public\css\style.css").decode("utf-8")
assert ".ctx-menu" in css2, "v1.46: 右键菜单样式丢失"
assert ".farm-table" in css2 and ".farm-raw" in css2, "v1.49: FARM 样式缺失"
assert "btn-spin" in css2, "v1.49d: 按钮 loading 动画样式缺失"
assert ".parse-result.hint" in css2, "v1.53: hint 样式缺失"
print("[VERIFY] 前端: v1.53 不完整提示 + 历史功能全保留")

mismatch = 0
for name in ar.toc:
    if name in ALL_REPLACE: continue
    if ar.extract(name) != ar2.extract(name): mismatch += 1
print(f"[VERIFY] 非替换 entry 不一致数 = {mismatch} / {len(ar.toc)-len(ALL_REPLACE)}")
assert mismatch == 0

# ---- 5. 等长版本号 patch 1.52 -> 1.53 ----
data = open(DST_EXE, "rb").read()
txt = data.decode("utf-16-le", "ignore")
m = re.search(r"1\.52\.2026\.\d{3,4}-\d{4}", txt)
if not m: raise SystemExit("[FATAL] 未找到 v1.52 版本串")
old_ver = m.group(0)
t = datetime.datetime.now()
new_ver = None
for mo in {str(t.month), "%02d" % t.month}:
    for dd in {str(t.day), "%02d" % t.day}:
        cand = f"1.53.2026.{mo}{dd}-{t.hour:02d}{t.minute:02d}"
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

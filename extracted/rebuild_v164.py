"""
v1.64：左上角版本号（基底 = v1.58 正式 exe）。

1) main.py：新增 _pe_file_version() 运行时读取 EXE 版本资源 FileVersion
   + GET /api/version 返回 {full, short}（short 如 v1.64）
2) 前端：标题栏左上角新增 #titlebar-ver 标签，init 时拉取 /api/version 填充
   （app.js initVersionBadge + style.css .titlebar-ver + index.html span）
3) 继承 v1.58：@remote 挂载过滤 + bcache 功能停用开关

以 v1.58 正式 exe 为基底，等长版本号 patch 1.58 -> 1.59。
"""
import os, sys, struct, zlib, re, datetime, types, marshal

SRC_EXE = r"C:\Users\2721\Desktop\workbuddy\ugreen-NAS-SSH-Client.exe"   # v1.58 基底
DST_EXE = r"C:\Users\2721\Desktop\workbuddy\ugreen-NAS-SSH-Client.v1.64.new.exe"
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
PYZ_SRC = os.path.join(SOURCE_DIR, "..", "extracted", f"pyz_src_v164_{os.getpid()}.pyz")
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
new_pyz_path = os.path.join(SOURCE_DIR, "..", "extracted", f"pyz_v164_{os.getpid()}.pyz")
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
assert "api_bcache_info" in mnames and "api_bcache_unload" in mnames, "bcache 路由缺失"
assert "/api/bcache/info" in mstrs and "/api/bcache/unload" in mstrs, "bcache 路由路径缺失"
# v1.64: bcache 功能停用开关
assert "BCACHE_ENABLED" in mnames, "v1.64: BCACHE_ENABLED 开关缺失"
assert any("bcache 模块已暂时停用" in s for s in mstrs), "v1.64: bcache 停用提示缺失"
assert any("ugreen-bcache-remove.sh" in s for s in mstrs), "v1.64: 独立脚本指引文案缺失"
assert "BCACHE_ENABLED = False" in main_src, "v1.64: BCACHE_ENABLED 应为 False"
# v1.64: 左上角版本号接口
assert "api_version" in mnames and "_pe_file_version" in mnames, "v1.64: 版本接口缺失"
assert "GetFileVersionInfoW" in mnames and "VerQueryValueW" in mnames, "v1.64: PE 版本读取 API 缺失"
assert "/api/version" in mstrs, "v1.64: /api/version 路由缺失"
print("[VERIFY] main: bcache 路由 + 停用开关 + 历史功能全保留")

pyz_raw2 = ar2.extract("PYZ-00.pyz")
assert pyz_raw2.startswith(b"PYZ\x00")
PYZ_VERIFY = os.path.join(SOURCE_DIR, "..", "extracted", f"pyz_verify_v164_{os.getpid()}.pyz")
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
                elif hasattr(c, "co_consts"): _deep2(x, strs, funcs)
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
assert any("ups_server.json" in s for s in sstrs), "v1.43 UPS 采集丢失"
assert _find_func(fixed, "get_device_info") is not None, "get_device_info 丢失"
assert _find_func(fixed, "get_smart_info") is not None, "v1.39 SMART 丢失"
assert _find_func(fixed, "_parse_farm") is not None, "v1.49: _parse_farm 丢失"
assert _find_func(fixed, "snapshot_create") is not None, "snapshot_create 丢失"
assert any("不可重复创建" in s for s in sstrs), "v1.50: 快照前置守卫文案缺失"
assert _find_func(fixed, "get_bcache_info") is not None, "get_bcache_info 丢失"
assert _find_func(fixed, "bcache_unload") is not None, "bcache_unload 丢失"
assert _find_func(fixed, "_bcache_topology") is not None, "_bcache_topology 丢失"
assert _find_func(fixed, "_db_dump") is not None, "_db_dump 丢失"
assert any("storage_db.db" in s for s in sstrs), "数据库路径缺失"
# v1.64: 官方对齐改动
assert any("--retry" in s for s in sstrs), "v1.64: dmsetup --retry 缺失"
assert any("lvs --noheadings -o devices" in s for s in sstrs), "v1.64: lvremove --devices 探测缺失"
assert any("已重新挂载" in s for s in sstrs), "v1.64: 重新挂载步骤文案缺失"
assert any("mountpoint -q" in s for s in sstrs), "v1.64: mountpoint 检查缺失"
assert any("vgremove -y" in s for s in sstrs), "v1.64: vgremove 缺失"
assert any("mdadm --stop" in s for s in sstrs), "v1.64: mdadm --stop 缺失"
assert any("zero-superblock" in s for s in sstrs), "v1.64: zero-superblock 缺失"
assert any("systemctl restart storage_serv" in s for s in sstrs), "v1.64: 存储服务重启缺失"
assert any("已停用缓存阵列" in s for s in sstrs), "v1.64: 缓存阵列停用文案缺失"
# v1.64: 多挂载点 + 优雅停服务 + 回滚 + 原参数重挂
assert any("_graceful_release" in s or "已优雅停止服务" in s for s in sstrs), "v1.64: 优雅停服务缺失"
assert any("mount --bind" in s for s in sstrs), "v1.64: bind 挂载恢复缺失"
assert any("已回滚挂载" in s for s in sstrs), "v1.64: 回滚步骤缺失"
assert any("按原参数重新挂载" in s or "已重新挂载 →" in s for s in sstrs), "v1.64: 原参数重挂文案缺失"
assert any("cd /; umount" in s for s in sstrs), "v1.64: umount cd/ 前缀缺失"
assert any("数据库备份失败" in s for s in sstrs), "v1.54: DB 备份守卫丢失"
# v1.64: SSH 会话占用进程 kill 后重试 umount
assert any("已结束 SSH 会话进程" in s for s in sstrs), "v1.64: SSH 会话 kill 步骤文案缺失"
assert any("非 SSH 会话占用" in s for s in sstrs), "v1.64: 中止文案未更新"
assert any("sftp-server|bash|sh|dash|zsh|ash" in s for s in sstrs), "v1.64: 会话进程匹配规则缺失"
assert any("kill -9" in s for s in sstrs), "v1.64: 强杀兜底缺失"
assert any("/mnt/@remote" in s for s in sstrs), "v1.64: @remote 挂载过滤缺失"
assert any("脏数据" in s for s in sstrs), "脏数据步骤丢失"
assert any("_bcache_data" in s for s in sstrs), "dm 包装层匹配规则缺失"
# v1.64: shlex 潜伏 bug 修复 + scope 优雅停止
assert ssh_src[:ssh_src.index("class Session")].count("import shlex") >= 1, \
    "v1.64: 模块级 shlex 导入缺失"
assert any(".scope" in s and "session-" in s for s in sstrs), "v1.64: session scope 优雅停止缺失"
assert any("user-" in s and ".slice" in s for s in sstrs), "v1.64: uid 判定缺失"
# v1.64: bcache-v1 新方案（8K 头拼接）删除序列
assert _find_func(fixed, "_bcache_unload_v1") is not None, "v1.64: bcache-v1 删除序列缺失"
assert any("bcache-v1" in s for s in sstrs), "v1.64: bcache-v1 方案标识缺失"
assert any("_cache_header" in s and "_cache_data" in s for s in sstrs), "v1.64: 新命名缓存 LV 匹配缺失"
assert any("dmsetup table" in s for s in sstrs), "v1.64: 拼接表解析缺失"
assert any("已注销缓存集" in s for s in sstrs), "v1.64: 缓存集注销文案缺失"
assert any("如需恢复缓存请按 SOP 重新创建" in s for s in sstrs), "v1.64: 完成文案缺失"
print("[VERIFY] PYZ: v1.64 官方对齐 + 历史功能全保留")

# 前端校验（v1.64 前端不动，仅回归）
idx2 = ar2.extract(r"public\index.html").decode("utf-8")
assert 'id="f-light"' in idx2, "index.html 缺 f-light 勾选项"
assert 'id="tool-title"' in idx2 and 'id="tool-back"' in idx2, "工具头部模块化缺失"
assert 'id="titlebar-ver"' in idx2, "v1.64: 标题栏版本标签缺失"
js2 = ar2.extract(r"public\js\app.js").decode("utf-8")
assert "function applyConnText" in js2, "applyConnText 缺失"
assert "initVersionBadge" in js2 and "titlebar-ver" in js2, "v1.64: 版本标签填充逻辑缺失"
assert "连接串不完整" in js2, "v1.53 提示文案缺失"
tool2 = ar2.extract(r"public\js\tool.js").decode("utf-8")
assert "renderModuleList" in tool2 and "bcacheUnload" in tool2, "tool.js bcache 模块缺失"
assert "再点一次确认彻底卸载" in tool2, "二次确认文案缺失"
# v1.64: 前端方案动态展示
assert "bcache-v1 新方案" in tool2 and "lvmcache 旧方案" in tool2, "v1.64: 方案标识展示缺失"
assert "8K 头设备" in tool2 and "数据卷设备" in tool2, "v1.64: 拼接信息展示缺失"
assert "研发《Bcache方案》" in tool2, "v1.64: 流程文案缺失"
# v1.64: 前端结果消息按成败区分 + 动态挂载点
assert "bcache 缓存卸载完成，已重新探测" in tool2, "v1.64: 成功文案缺失"
assert "卸载未完成（中止并回滚" in tool2, "v1.64: 失败文案缺失"
# v1.64: 结果区不被重绘冲掉（缓存回填 + 顺序对调）
assert "lastResult" in tool2 and "keepResult" in tool2, "v1.64: 结果缓存回填机制缺失"
assert 'await bcacheDetect({ keepResult: true })' in tool2, "v1.64: 卸载流程探测顺序未对调"
assert "失败原因与已执行步骤见下方结果区" in tool2, "v1.64: 结果区指引文案缺失"
assert 'dev.mounts || []' in tool2, "v1.64: 多挂载点展示缺失"
css2 = ar2.extract(r"public\css\style.css").decode("utf-8")
assert ".tool-module-card" in css2 and ".bc-dev-card" in css2, "模块卡片/bcache 样式缺失"
assert ".titlebar-ver" in css2, "v1.64: 版本标签样式缺失"
print("[VERIFY] 前端: 回归全保留")

mismatch = 0
for name in ar.toc:
    if name in ALL_REPLACE: continue
    if ar.extract(name) != ar2.extract(name): mismatch += 1
print(f"[VERIFY] 非替换 entry 不一致数 = {mismatch} / {len(ar.toc)-len(ALL_REPLACE)}")
assert mismatch == 0

# ---- 5. 等长版本号 patch 1.54 -> 1.55 ----
data = open(DST_EXE, "rb").read()
txt = data.decode("utf-16-le", "ignore")
m = re.search(r"1\.63\.2026\.\d{3,4}-\d{4}", txt)
if not m: raise SystemExit("[FATAL] 未找到 v1.54 版本串")
old_ver = m.group(0)
t = datetime.datetime.now()
new_ver = None
for mo in {str(t.month), "%02d" % t.month}:
    for dd in {str(t.day), "%02d" % t.day}:
        cand = f"1.64.2026.{mo}{dd}-{t.hour:02d}{t.minute:02d}"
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

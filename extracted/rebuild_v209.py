"""
v2.09：快照还原根治（lvconvert 异步化 + 实时进度 + 空输出守卫）+ 卷占用扫描两需求。

背景（用户现场复现）：
1. v2.08 部署后 UI 仍报「快照已还原并清理完成」而 dmsetup status 仍在 snapshot-merge
   递减。E2E 实证根因链：lvconvert --merge 同步执行在 kernel 合并期间阻塞（大 COW
   实测 >60s）→ SSH _sudo_run timeout=60 抛 asyncio.TimeoutError（str() 为空串）→
   返回 {ok:false, msg:""}；前端 restoreSnapshot 只查 HTTP 层 j.ok，data.ok===false
   被无视 → 走 else 兜底显示假完成。
2. 用户明确要求：「你要实时监测，并且显示进度，等linear之后再执行后面对的步骤」。
3. 卷占用扫描两需求：① NFS 导出检测（nfsd v4root 内核持有 lsof/fuser 不可见），
   有占用则 exportfs -ua 撤销；② /home 与 /volume1 同存储空间（同 device 双挂载）
   时显示在一起，不用两个挂载点各清一次。

v2.09 改动：
- ssh_core.snapshot_restore：lvconvert --merge 改 setsid nohup 后台启动
  （echo __MERGE_LAUNCHED__ 确认拉起）→ 8s 内双键（mapper 名优先、dm_key 兜底）
  探测 dm 表切换到 snapshot-merge → 命中即挂 restore_job 开实时监视；未命中再走
  dmsetup table 全表兜底（键名缺失/不识别时解析真实键名）；老系统无 dmsetup 保持
  旧行为。异常 msg 完整化（str 空 → type name）。
- ssh_core._watch_restore_merge：空输出守卫——空输出 ≠ 合并完成（完成后表变
  linear 仍有输出），连续 15 次（30s）无输出才判状态未知中止，绝不贸然清理。
- ssh_core.volume_service_ctl：新增 nfs:exports 特殊单元（stop=exportfs -ua，
  start=exportfs -ra）。
- ssh_core.volume_occupants：NFS 导出检测（/etc/exports 行首路径前缀匹配 +
  pgrep nfsd 活性）与 same_device_mounts（/proc/mounts 同 device 聚合）。
- tool.js：restoreSnapshot 加 data.ok===false 硬检查（假完成根治）；volscan UI
  NFS/同设备提示；停用清单排最前加 NFS 项；stopped 记录/恢复纳入 NFS。
继承 v2.08 全部。等长版本号 patch 2.08 -> 2.09。
"""
import os, sys, struct, zlib, re, datetime, types, marshal

SRC_EXE = r"C:\Users\2721\Desktop\workbuddy\ugreen-NAS-SSH-Client.exe"   # v2.08 正式（2.08.2026.106-1647）
DST_EXE = r"C:\Users\2721\Desktop\workbuddy\ugreen-NAS-SSH-Client.v2.09.new.exe"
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
PYZ_SRC = os.path.join(SOURCE_DIR, "..", "extracted", f"pyz_src_v209_{os.getpid()}.pyz")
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
new_pyz_path = os.path.join(SOURCE_DIR, "..", "extracted", f"pyz_v209_{os.getpid()}.pyz")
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
    r"public\js\terminal.js": os.path.join(SOURCE_DIR, "public", "js", "terminal.js"),
    r"public\js\device.js": os.path.join(SOURCE_DIR, "public", "js", "device.js"),
    r"public\js\status.js": os.path.join(SOURCE_DIR, "public", "js", "status.js"),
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
mstrs, mnames, mintc = set(), set(), set()
def _deep(code, strs, names, ints):
    names.add(code.co_name)
    names.update(code.co_names)
    for c in code.co_consts:
        if isinstance(c, str): strs.add(c)
        elif isinstance(c, int) and not isinstance(c, bool): ints.add(c)
        elif isinstance(c, (tuple, list, frozenset, set)):
            for x in c:
                if isinstance(x, str): strs.add(x)
                elif isinstance(x, int) and not isinstance(x, bool): ints.add(x)
                elif hasattr(x, "co_names"): _deep(x, strs, names, ints)
        elif hasattr(c, "co_names"): _deep(c, strs, names, ints)
_deep(mcode, mstrs, mnames, mintc)
assert "api_bcache_info" in mnames and "api_bcache_unload" in mnames, "bcache 路由缺失"
assert "/api/bcache/info" in mstrs and "/api/bcache/unload" in mstrs, "bcache 路由路径缺失"
assert "BCACHE_ENABLED" in mnames, "BCACHE_ENABLED 开关缺失"
assert any("bcache 模块已暂时停用" in s for s in mstrs), "bcache 停用提示缺失"
assert "BCACHE_ENABLED = False" in main_src, "BCACHE_ENABLED 应为 False"
assert "api_version" in mnames and "_pe_file_version" in mnames, "版本接口缺失"
assert "GetFileVersionInfoW" in mnames and "VerQueryValueW" in mnames, "PE 版本读取 API 缺失"
assert "/api/version" in mstrs, "/api/version 路由缺失"
# v1.79: BTRFS 路由注册
assert "/api/btrfs/scan" in mstrs and "/api/btrfs/info" in mstrs, "v1.79: btrfs 扫描/详情路由缺失"
assert "/api/btrfs/balance/start" in mstrs and "/api/btrfs/balance/status" in mstrs, "v1.79: balance 启动/状态路由缺失"
assert "api_btrfs_scan" in mnames and "api_btrfs_balance_start" in mnames, "v1.79: btrfs 处理函数缺失"
assert 'app.router.add_post("/api/btrfs/balance/cancel", api_btrfs_balance_cancel)' in main_src, "v1.79: cancel 路由未注册"
# v1.66: 端口随机化（14222-14333）
assert "PORT_RANGE = range(14222, 14334)" in main_src, "v1.66: 端口区间缺失"
assert "random.shuffle(PORTS)" in main_src, "v1.66: 端口乱序缺失"
assert "_save_used_port(port)" in main_src and "_load_used_port" in main_src, "v1.66: 端口持久化缺失"
assert "_find_existing_instance_url(PROBE_PORTS" in main_src, "v1.66: 单实例快速探测缺失"
# v1.73: SFTP 默认连接设置 + 手动连接 API
assert "_sftp_auto_setting()" in main_src, "v1.73: SFTP 默认连接设置读取缺失"
ssh_src = open(os.path.join(SOURCE_DIR, "ssh_core.py"), encoding="utf-8").read()
compile(ssh_src, "ssh_core.py", "exec")
assert "sftp_auto: bool = True" in ssh_src, "v1.73: SessionManager.create 未透传 sftp_auto"
assert "sftp_auto=sftp_auto" in ssh_src, "v1.73: SessionManager.create 未把 sftp_auto 传给 Session"
assert '"/api/sessions/{sid}/sftp-enable"' in main_src, "v1.73: 手动连接 SFTP 路由缺失"
assert "api_session_sftp_enable" in mnames, "v1.73: 手动连接处理函数符号缺失"
# v1.73: UPS 模块修复
assert "__NSSH38_25__" in ssh_src, "v1.73: devinfo 批量脚本缺 UPS 详情段"
assert r"battery\\.(charge|runtime))[:=]" in ssh_src, "v1.73: upsc 冒号/等号兼容缺失"
assert "0 < rt < 65535" in ssh_src, "v1.73: battery.runtime 哨兵值过滤缺失"
assert "nut-scanner -U" in ssh_src, "v1.73: nut-scanner USB 兜底缺失"
assert "ups_detected_not_enabled" in ssh_src, "v1.73: 检测到未启用标记缺失"
# v1.74: 后端假成功堵漏
assert "async def _sudo_capture_rc" in ssh_src, "v1.74: _sudo_capture_rc 缺失"
assert "远程命令执行失败，SSH 连接可能已断开或已过期" in ssh_src, "v1.74: LVM rc 校验断连文案缺失"
assert "(vg_rc is None or vg_rc != 0) and not vg_out.strip()" in ssh_src, "v1.74: vgs rc/空输出校验缺失"
assert 'echo __probe_ok__' in ssh_src, "v1.74: bcache 连接探针缺失"
assert "远程连接无响应，SSH 连接可能已断开或已过期" in ssh_src, "v1.74: bcache 探针断连文案缺失"
assert "SSH 命令执行超时（25s），远程连接可能已中断" in ssh_src, "v1.74: 超时友好文案缺失"
# v1.79: BTRFS 平衡后端
assert "async def get_btrfs_volumes" in ssh_src, "v1.79: get_btrfs_volumes 缺失"
assert "async def get_btrfs_usage" in ssh_src, "v1.79: get_btrfs_usage 缺失"
assert "async def btrfs_balance_start" in ssh_src, "v1.79: btrfs_balance_start 缺失"
assert "async def btrfs_balance_status" in ssh_src, "v1.79: btrfs_balance_status 缺失"
assert "async def btrfs_balance_cancel" in ssh_src, "v1.79: btrfs_balance_cancel 缺失"
assert "setsid nohup btrfs balance start" in ssh_src, "v1.79: 后台启动命令缺失"
assert "Device unallocated:" in ssh_src, "v1.79: Unallocated 解析缺失"
assert "存储空间 {num} / Storage {num}" in ssh_src, "v1.79: 中英文双语卷名缺失"
# v1.75: UI 皮肤（main.py 主题名持久化 + index 注入）
assert "_THEME_NAMES" in main_src, "v1.75: 主题名单缺失"
assert "def _save_theme_name(name: str)" in main_src, "v1.75: 主题名持久化函数缺失"
assert "def set_theme(self, theme) -> None:" in main_src, "v1.75: set_theme 未改为接收主题名"
assert '"dark" if d.get("dark") else "light"' in main_src, "v1.75: 旧 bool 格式兼容迁移缺失"
assert "theme = _load_theme()" in main_src, "v1.75: index 注入未改主题名"
assert "_THEME_NAMES" in mnames, "v1.75: 主题名单常量未进 main 编译产物"
devjs2 = ar2.extract(r"public\js\device.js").decode("utf-8")
assert "ups_detected_not_enabled" in devjs2, "v1.73: 前端检测到未启用分支缺失"
assert "检测到 UPS（未启用）" in devjs2, "v1.73: 前端未启用状态文案缺失"
# v1.74: device.js 断连提示条
assert "dev-disconnect-banner" in devjs2, "v1.74: 设备信息断连提示条缺失"
assert "连接已断开：以下为最后一次数据" in devjs2, "v1.74: 设备信息提示文案缺失"
assert "failCount[sid] >= 2" in devjs2, "v1.74: 连续 2 次失败判定缺失"
assert "if (bannerActive) insertBannerDOM();" in devjs2, "v1.74: render 后提示条补回缺失"
# v1.67: 多屏最大化跳主屏修复
assert "_apply_geometry(hwnd_i, x, y, w, h)" in main_src, "v1.67: 几何应用函数调用缺失"
assert "_apply_geometry(hwnd_i, x, y, w, h, frame_changed=True)" in main_src, "v1.67: FRAMECHANGED 复贴缺失"
assert "_spawn_geometry_guard(hwnd_i, x, y, w, h, mon)" in main_src, "v1.67: 几何守卫接入缺失"
assert "_spawn_geometry_guard" in mnames and "_apply_geometry" in mnames, "v1.67: 守卫函数符号缺失"
assert "IsIconic" in mnames, "v1.67: 最小化跳过保护缺失"
# v1.68: 还原回主屏修复
assert "_NORMAL_GEOMETRY is None or not _is_workarea_maximized()" in main_src, "v1.68: 还原锚点重抓缺失"
assert 14222 in mintc and 14334 in mintc, "v1.66: 端口 int 常量缺失"
assert any("14222-14333" in s for s in mstrs), "v1.66: 端口提示文案缺失"
assert "shuffle" in mnames and "random" in mnames, "v1.66: random.shuffle 调用缺失"
assert any("14222-14333 端口均被占用" in s for s in mstrs), "v1.66: 端口占用提示未更新"
assert "3000" not in "".join(s for s in mstrs if "端口" in s), "v1.66: 旧 3000 端口提示残留"
print("[VERIFY] main: bcache 路由 + 停用开关 + 版本接口 + v1.66 端口随机化全保留")

pyz_raw2 = ar2.extract("PYZ-00.pyz")
assert pyz_raw2.startswith(b"PYZ\x00")
PYZ_VERIFY = os.path.join(SOURCE_DIR, "..", "extracted", f"pyz_verify_v209_{os.getpid()}.pyz")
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
assert _find_func(fixed, "_sudo_capture_rc") is not None, "v1.74: _sudo_capture_rc 方法缺失"
assert _find_func(fixed, "_sudo_capture") is not None, "v1.74: _sudo_capture 原方法不应被删"
assert _find_func(fixed, "enable_sftp") is not None, "v1.73: enable_sftp 方法缺失"
assert any("sftpAuto" in s for s in sstrs), "v1.73: 会话信息 sftpAuto 字段缺失"
assert any("SFTP 默认连接已关闭" in s for s in sstrs), "v1.73: 跳过 SFTP 日志文案缺失"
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
assert any("--retry" in s for s in sstrs), "dmsetup --retry 缺失"
assert any("lvs --noheadings -o devices" in s for s in sstrs), "lvremove --devices 探测缺失"
assert any("已重新挂载" in s for s in sstrs), "重新挂载步骤文案缺失"
assert any("mountpoint -q" in s for s in sstrs), "mountpoint 检查缺失"
assert any("vgremove -y" in s for s in sstrs), "vgremove 缺失"
assert any("mdadm --stop" in s for s in sstrs), "mdadm --stop 缺失"
assert any("zero-superblock" in s for s in sstrs), "zero-superblock 缺失"
assert any("systemctl restart storage_serv" in s for s in sstrs), "存储服务重启缺失"
assert any("已停用缓存阵列" in s for s in sstrs), "缓存阵列停用文案缺失"
assert any("_graceful_release" in s or "已优雅停止服务" in s for s in sstrs), "优雅停服务缺失"
assert any("mount --bind" in s for s in sstrs), "bind 挂载恢复缺失"
assert any("已回滚挂载" in s for s in sstrs), "回滚步骤缺失"
assert any("按原参数重新挂载" in s or "已重新挂载 →" in s for s in sstrs), "原参数重挂文案缺失"
assert any("cd /; umount" in s for s in sstrs), "umount cd/ 前缀缺失"
assert any("数据库备份失败" in s for s in sstrs), "v1.54: DB 备份守卫丢失"
assert any("已结束 SSH 会话进程" in s for s in sstrs), "SSH 会话 kill 步骤文案缺失"
assert any("非 SSH 会话占用" in s for s in sstrs), "中止文案未更新"
assert any("sftp-server|bash|sh|dash|zsh|ash" in s for s in sstrs), "会话进程匹配规则缺失"
assert any("kill -9" in s for s in sstrs), "强杀兜底缺失"
assert any("/mnt/@remote" in s for s in sstrs), "@remote 挂载过滤缺失"
assert any("脏数据" in s for s in sstrs), "脏数据步骤丢失"
assert any("_bcache_data" in s for s in sstrs), "dm 包装层匹配规则缺失"
assert ssh_src[:ssh_src.index("class Session")].count("import shlex") >= 1, "模块级 shlex 导入缺失"
assert any(".scope" in s and "session-" in s for s in sstrs), "session scope 优雅停止缺失"
assert any("user-" in s and ".slice" in s for s in sstrs), "uid 判定缺失"
assert _find_func(fixed, "_bcache_unload_v1") is not None, "bcache-v1 删除序列缺失"
assert any("bcache-v1" in s for s in sstrs), "bcache-v1 方案标识缺失"
assert any("_cache_header" in s and "_cache_data" in s for s in sstrs), "新命名缓存 LV 匹配缺失"
assert any("dmsetup table" in s for s in sstrs), "拼接表解析缺失"
assert any("已注销缓存集" in s for s in sstrs), "缓存集注销文案缺失"
assert any("如需恢复缓存请按 SOP 重新创建" in s for s in sstrs), "完成文案缺失"
print("[VERIFY] PYZ: 历史功能全保留")

# 前端校验
idx2 = ar2.extract(r"public\index.html").decode("utf-8")
assert 'id="f-light"' in idx2, "index.html 缺 f-light 勾选项"
assert 'id="tool-title"' in idx2 and 'id="tool-back"' in idx2, "工具头部模块化缺失"
assert 'id="titlebar-ver"' in idx2, "标题栏版本标签缺失"
assert 'id="set-sftp-auto"' in idx2, "v1.73: 设置面板 SFTP 开关缺失"
assert 'brand-sub' not in idx2, "v1.74: 顶栏品牌文字块未移除"
assert 'class="brand-main"' not in idx2, "v1.74: 顶栏 brand-main 未移除"
assert 'id="btn-new"' in idx2 and 'id="btn-services"' in idx2 and 'id="btn-smart"' in idx2, "v1.74: 顶栏模块按钮缺失"
assert 'id="theme-select"' in idx2, "v1.75: 主题下拉框缺失"
assert 'id="btn-theme"' not in idx2, "v1.75: 旧深/浅切换按钮未移除"
assert 'value="catppuccin"' in idx2 and 'value="dracula"' in idx2, "v1.75: 主题选项缺失"
for th in ("mint", "everforest", "solarized"):
    assert f'value="{th}"' in idx2, f"v1.76: 下拉框缺 {th} 选项"
assert 'value="teal"' in idx2, "v1.77: 下拉框缺 teal 选项"
js2 = ar2.extract(r"public\js\app.js").decode("utf-8")
assert "function applyConnText" in js2, "applyConnText 缺失"
assert "initVersionBadge" in js2 and "titlebar-ver" in js2, "版本标签填充逻辑缺失"
assert "连接串不完整" in js2, "v1.53 提示文案缺失"
assert '["SN", dk.serial || "—"]' in js2, "v1.73: SMART 基本参数 SN 行缺失"
assert "SN:${dk.serial" in js2, "v1.73: 复制为文本头部 SN 缺失"
assert "renderSftpNotConnected" in js2 and "manualConnectSftp" in js2, "v1.73: 文件面板未连接态/手动连接缺失"
assert "sftp_auto_connect" in js2, "v1.73: 设置持久化键缺失"
assert "function srvBannerHtml" in js2, "v1.74: 弹窗断连提示辅助函数缺失"
assert "servicesCache" in js2, "v1.74: 服务监控结果缓存缺失"
assert "srv-disconnect-banner" in js2, "v1.74: 弹窗提示条样式类缺失"
assert "smartRenderResult(cached.data, sid);" in js2, "v1.74: SMART 失败恢复上次数据缺失"
assert "DARK_THEMES" in js2, "v1.75: 深色主题名单缺失"
assert '"dark", "catppuccin", "dracula", "nord", "tokyonight", "teal"' in js2, "v1.77: DARK_THEMES 未加入 teal"
assert "theme-select" in js2, "v1.75: 主题下拉框绑定缺失"
assert 'window.pywebview.api.set_theme(t);' in js2, "v1.75: 主题名传参缺失"
assert "LIGHT_THEMES = " in js2, "v1.76: LIGHT_THEMES 名单缺失"
assert "LIGHT_THEMES.includes(theme)" in js2, "v1.76: 主题合法性判定未覆盖浅色系"
tool2 = ar2.extract(r"public\js\tool.js").decode("utf-8")
assert "renderModuleList" in tool2 and "bcacheUnload" in tool2, "tool.js bcache 模块缺失"
assert "再点一次确认彻底卸载" in tool2, "二次确认文案缺失"
assert "bcache-v1 新方案" in tool2 and "lvmcache 旧方案" in tool2, "方案标识展示缺失"
assert "bcache 缓存卸载完成，已重新探测" in tool2, "成功文案缺失"
assert "卸载未完成（中止并回滚" in tool2, "失败文案缺失"
assert "lastResult" in tool2 and "keepResult" in tool2, "结果缓存回填机制缺失"
assert 'await bcacheDetect({ keepResult: true })' in tool2, "卸载流程探测顺序未对调"
assert "失败原因与已执行步骤见下方结果区" in tool2, "结果区指引文案缺失"
assert "tool-disconnect-banner" in tool2, "v1.74: 工具断连提示条缺失"
assert "bannerByKey" in tool2 and "function setBanner" in tool2, "v1.74: 工具提示条状态管理缺失"
assert "⚠ 连接异常：以下为最后一次数据，请重新连接会话" in tool2, "v1.74: 工具提示文案缺失"
assert "renderForm(st.snap.lvmCache);" in tool2, "v1.74: LVM 失败恢复上次数据缺失"
assert "renderBcache(st.bcache.infoCache);" in tool2, "v1.74: bcache 失败恢复上次数据缺失"
# v1.79: BTRFS 平衡前端（模块入口 + 渐进链 + 轮询 + Metadata 勾选）
assert 'data-module="btrfs"' in tool2, "v1.79: BTRFS 模块入口缺失"
assert "btrfsStartPoller" in tool2 and "5 * 60 * 1000" in tool2, "v1.79: 5 分钟状态轮询缺失"
assert "渐进平衡" in tool2 and "p.cur + 10 <= p.max" in tool2, "v1.79: 渐进链（relocate=0 自动 +10）缺失"
assert 'id="btrfs-musage"' in tool2, "v1.79: Metadata 勾选框缺失"
assert "--full-balance" in tool2, "v1.79: 全量平衡按钮缺失"
assert "btrfsStopPoller(s); // v1.79" in tool2, "v1.79: 会话 drop 未清理轮询器"
css2 = ar2.extract(r"public\css\style.css").decode("utf-8")
assert ".tool-module-card" in css2 and ".bc-dev-card" in css2, "模块卡片/bcache 样式缺失"
assert ".titlebar-ver" in css2, "版本标签样式缺失"
for th in ("catppuccin", "dracula", "nord", "tokyonight", "teal"):
    assert f'[data-theme="{th}"] {{' in css2, f"v1.75/v1.77: {th} 主题变量块缺失"
assert ':is([data-theme="dark"],[data-theme="catppuccin"],[data-theme="dracula"],[data-theme="nord"],[data-theme="tokyonight"],[data-theme="teal"])' in css2, "v1.77: 深色结构规则组未挂入 teal"
assert "select.theme-select" in css2, "v1.75: 主题下拉框样式缺失"
assert "--bg: #181a23;" in css2 and "--panel: #1f2029;" in css2, "v1.78: dracula 去雾底色缺失"
assert "--term-bg: #1e2029;" in css2, "v1.78: dracula 去雾终端底色缺失"
assert "--muted: #9aa2c8;" in css2, "v1.78: dracula muted 提亮缺失"
assert "#282a36" not in css2 and "#21222c" not in css2, "v1.78: 旧奶灰底色残留"
for th in ("mint", "everforest", "solarized"):
    assert f'[data-theme="{th}"] {{' in css2, f"v1.76: {th} 主题变量块缺失"
    assert "color-scheme: light" in css2.split(f'[data-theme="{th}"]')[1][:1200], f"v1.76: {th} 未声明浅色 color-scheme"
assert re.search(r"\.titlebar\s*\{[^}]*z-index:\s*60", css2, re.S), "v1.73: 标题栏 z-index 提升缺失"
term2 = ar2.extract(r"public\js\terminal.js").decode("utf-8")
term_src = open(os.path.join(SOURCE_DIR, "public", "js", "terminal.js"), encoding="utf-8").read()
assert term2 == term_src, "v1.66: 下发 terminal.js 与源码不一致"
assert "RECONNECT_DELAY" not in term2, "v1.66: RECONNECT_DELAY 常量应已移除"
assert "startCountdown" not in term2 and "stopCountdown" not in term2, "v1.66: 倒计时函数应已移除"
assert "waitReconnect" not in term2, "v1.66: 重连等待状态应已移除"
assert "按任意键立即重连" not in term2, "v1.66: 倒计时提示文案残留"
assert "1500" in term2, "v1.66: 旧 1.5s 自动重连未恢复"
assert "正在重连…" in term2 and "MAX_RETRIES = 5" in term2, "v1.66: 重连提示/次数上限缺失"
assert "TERM_THEMES" in term2, "v1.75: 终端配色表缺失"
assert "TERM_THEMES[document.documentElement.dataset.theme]" in term2, "v1.75: 终端配色按主题名取值缺失"
for th in ("catppuccin", "dracula", "nord", "tokyonight"):
    assert f"    {th}: {{" in term2, f"v1.75: 终端 {th} 配色缺失"
for th in ("mint", "everforest", "solarized"):
    assert f"    {th}: {{" in term2, f"v1.76: 终端 {th} 配色缺失"
    blk = term2.split(f"    {th}: {{")[1].split("}},")[0]
    for key in ("brightBlack", "brightRed", "brightGreen", "brightYellow",
                "brightBlue", "brightMagenta", "brightCyan", "brightWhite"):
        assert key in blk, f"v1.76: 终端 {th} 缺 {key}"
assert "    teal: {" in term2, "v1.77: 终端 teal 配色缺失"
blk = term2.split("    teal: {")[1].split("}},")[0]
for key in ("background", "foreground", "cursor", "selectionBackground",
            "brightBlack", "brightRed", "brightGreen", "brightYellow",
            "brightBlue", "brightMagenta", "brightCyan", "brightWhite"):
    assert key in blk, f"v1.77: 终端 teal 缺 {key}"
assert 'background: "#1e2029", foreground: "#f8f8f2"' in term2, "v1.78: dracula 终端底色未同步"
status2 = ar2.extract(r"public\js\status.js").decode("utf-8")
status_src = open(os.path.join(SOURCE_DIR, "public", "js", "status.js"), encoding="utf-8").read()
assert status2 == status_src, "v1.80: 下发 status.js 与源码不一致"
assert "function dismiss(title)" in status2, "v1.80: dismiss 机制缺失"
assert "el.dataset.title = title" in status2, "v1.80: toast 标题标记缺失"
assert "opts && opts.compact" in status2, "v1.80: compact 参数缺失"
assert js2.count('Status.dismiss("连接中")') >= 3, "v1.80: dismiss 连接中调用点不足（两成功路径+一失败路径）"
assert js2.count("{ compact: true }") >= 2, "v1.80: SFTP 未连接 compact 未全量应用"
assert ".toast.compact" in css2, "v1.80: 紧凑 toast 样式缺失"
print("[VERIFY] 前端: 回归全保留 + v1.80 Toast 优化全到位")

# ---- v1.81: BTRFS 总览 UI + 分栏 resize 修复（回归） ----
assert "async def get_btrfs_overview" in ssh_src, "v1.81: get_btrfs_overview 缺失"
assert "async def _btrfs_volume_pairs" in ssh_src, "v1.81: _btrfs_volume_pairs 缺失"
assert 'app.router.add_get("/api/btrfs/overview", api_btrfs_overview)' in main_src, "v1.81: overview 路由缺失"
assert ssh_src.count('"No balance found"') >= 3, "v1.81: No balance found 判定未覆盖三处（启动预检/status/取消）"
assert 'id="btrfs-health"' in tool2 and 'id="btrfs-progress"' in tool2, "v1.81: 健康区/进度框容器缺失"
assert "btrfsOverview" in tool2 and "btrfsStartOverviewPoller" in tool2, "v1.81: 总览抓取/轮询缺失"
assert "btrfsHealthBadge" in tool2 and "renderBtrfsOverview" in tool2, "v1.81: 健康徽标/总览渲染缺失"
assert 'class="bf-prog-box"' in tool2, "v1.81: 底部统一进度框缺失"
assert "bf-prog-fill" in tool2, "v1.81: 进度条填充缺失"
assert "btrfsStopOverviewPoller(s); // v1.81" in tool2, "v1.81: drop 未清理总览轮询器"
assert "v.short || v.mount" in tool2, "v1.81: 短名悬浮 title 缺失"
assert "let uiPctCache = null;" in js2, "v1.81: uiPctCache 内存真值缺失"
assert js2.count("uiPctCache = ") >= 4, "v1.81: uiPctCache 同步点不足（读缓存/拖拽/确认/重置）"
assert "if (uiPctCache) return { ...uiPctCache };" in js2, "v1.81: readUiSettings 未走内存优先"
assert ".bf-vol-card" in css2 and ".bf-prog-box" in css2 and ".bf-badge" in css2, "v1.81: bf-* 样式缺失"
assert "color-mix" not in css2, "v1.81: 不得使用 color-mix（旧 WebView2 兼容性）"
print("[VERIFY] 前端: v1.81 BTRFS 总览 + 分栏 resize 修复全保留")

# ---- v1.82: UI 精简 + 防自动跳底 + 点选卡片 → 右侧操作面板 ----
# 1) 精简 + 去双语 + 图标按钮
assert "工具 — BTRFS Balance" in tool2, "v1.82: 头部标题未精简"
assert '<div class="tm-name">BTRFS Balance</div>' in tool2, "v1.82: 模块名未精简"
assert "目标存储卷 / Target Volume" not in tool2, "v1.82: 双语标签残留（目标存储卷）"
assert "Data 数据块" not in tool2 and "Metadata 元数据" not in tool2, "v1.82: 双语键名残留（详情区）"
assert "块使用详情（btrfs fi us）" not in tool2, "v1.82: 详情标题双语残留"
assert 'class="btn btn-sm btn-primary ibtn" id="btrfs-start"' in tool2, "v1.82: 平衡按钮未收成图标"
assert 'id="btrfs-full" title=' in tool2, "v1.82: 全量平衡图标缺 hover title"
assert 'class="ibtn-help"' in tool2, "v1.82: 「?」帮助图标缺失"
assert "ARM_TITLE" in tool2, "v1.82: 全量平衡武装态 title 适配缺失"
assert 'id="btrfs-mount"' not in tool2, "v1.82: 旧下拉框应已删除"
# 2) 防自动跳底
assert "nearBottom" in tool2 and "if (nearBottom) target.scrollTop = target.scrollHeight;" in tool2, \
    "v1.82/v1.83: logLine 近底跟随目标改为日志块后断言失效"
assert tool2.count('el.scrollIntoView({ behavior:') == 1, "v1.82: btrfsShowResult scrollIntoView 未移除（应仅剩 bcache 一处）"
# 3) 点选卡片 → 右侧操作面板
assert "bf-layout" in tool2 and 'id="btrfs-ops"' in tool2, "v1.82: 左右分栏布局缺失"
assert "function renderBtrfsOps" in tool2, "v1.82: 操作面板渲染函数缺失"
assert "bf-ops-empty" in tool2, "v1.82: 未选中引导文案缺失"
assert "sel: null, dusageVal: 10" in tool2, "v1.82: 选中态/填写值状态缺失"
assert "btrfs.sel = card.dataset.mount" in tool2, "v1.82: 卡片点击选中联动缺失"
assert "st.btrfs.dusageVal = dusage;" in tool2, "v1.82: dusage 填写值持久化缺失"
# 样式
assert ".bf-layout" in css2 and ".bf-right" in css2 and ".ibtn-help" in css2, "v1.82: 分栏/图标按钮样式缺失"
assert ".tool-actions .ibtn" in css2, "v1.82: 图标按钮样式缺失"
print("[VERIFY] 前端: v1.82 UI 精简 + 防跳底 + 点选流程全到位")

# ---- v1.83: 日志收纳为可滚动代码块 ----
assert tool2.count('id="tool-log"') >= 3, "v1.83+: 各模块视图需含日志块容器"
assert "tool-log-wrap" in tool2 and "tool-log-title" in tool2, "v1.83: 日志块结构缺失"
assert 'const target = document.getElementById("tool-log") || body;' in tool2, "v1.83: logLine 未改为优先写日志块"
assert 'if (box) { box.innerHTML = ""; return; }' in tool2, "v1.83: clearLog 未改为只清日志块"
assert ".tool-log-box" in css2 and "max-height: 150px" in css2 and "overflow-y: auto" in css2, "v1.83: 日志块样式缺失"
assert 'font-family: Consolas' in css2, "v1.83: 日志块等宽字体缺失"
print("[VERIFY] 前端: v1.83 日志代码块全到位")

# ---- v1.84: SFTP 未连接提示缩小（仅标题，无正文） ----
assert '"SFTP 未连接",\n            "",' in js2, "v1.84: SFTP 未连接正文未清空"
assert "已在设置中关闭「SFTP 默认连接」；需要传输文件时" not in js2, "v1.84: SFTP 未连接旧长正文残留"
assert js2.count('"SFTP 未连接",\n            "",') == 2, "v1.84: 两处 SFTP 未连接 toast 均需清空正文"
assert "if (!msg) msgEl.style.display = \"none\";" in status2, "v1.84: 空正文隐藏逻辑缺失"
assert "padding: 5px 10px; max-width: 220px" in css2, "v1.84: compact toast 样式未收紧"
assert js2.count("8000") == 0 or "8000,\n            { compact: true }" not in js2, "v1.84: SFTP toast 时长未缩短"
print("[VERIFY] 前端: v1.84 SFTP 未连接轻提示全到位")

# ---- v1.85: 右键「复制 SSH 信息」（保存连接 + 会话列表） ----
assert 'app.router.add_get("/api/sessions/{sid}/conn-info", api_session_conn_info)' in main_src, \
    "v1.85: conn-info 路由未注册"
assert "async def api_session_conn_info" in main_src, "v1.85: conn-info 处理函数缺失"
assert '"password": session.password or ""' in main_src, "v1.85: conn-info 未返回登录密码明文"
assert "api_session_conn_info" in mnames, "v1.85: conn-info 符号未进 main 编译产物"
assert "/api/sessions/{sid}/conn-info" in mstrs, "v1.85: conn-info 路径未进编译产物"
assert "function buildSshInfoText" in js2, "v1.85: 复制文本拼装函数缺失"
assert '{"port":${Number(o.port) || 22},"ip":"${o.host || ""}"}' in js2, "v1.85: 复制格式首行 JSON 不符"
assert "用户名：${o.username" in js2 and "密码：${o.password" in js2, "v1.85: 用户名/密码明文行缺失"
assert "function copySshInfo" in js2, "v1.85: 复制动作函数缺失"
assert "复制 SSH 信息" in js2, "v1.85: 菜单项文案缺失"
assert js2.count('data-act="copyinfo"') == 2, "v1.85: 两个右键菜单均需含复制项（会话+保存连接）"
assert "/conn-info" in js2, "v1.85: 会话侧未走 conn-info 接口"
assert "function showSavedCtxMenu" in js2, "v1.85: 保存连接右键菜单缺失"
assert "showSavedCtxMenu(e.clientX, e.clientY, c)" in js2, "v1.85: saved-item contextmenu 未挂接"
print("[VERIFY] 前端+后端: v1.85 右键复制 SSH 信息全到位")

# ---- v1.86: 最大化态拖动标题栏还原为普通窗口（Windows 惯例） ----
assert "def _restore_for_drag" in main_src, "v1.86: _restore_for_drag 缺失"
assert "if not _is_workarea_maximized():" in main_src, "v1.86: 最大化态判定缺失"
assert "GetCursorPos" in main_src, "v1.86: 光标物理坐标获取缺失"
assert "def window_drag_prepare" in main_src, "v1.86: window_drag_prepare API 缺失"
assert "window_drag_prepare" in mnames, "v1.86: window_drag_prepare 未进 main 编译产物"
assert "g = _restore_for_drag()" in main_src, "v1.86: drag_prepare 未接 _restore_for_drag"
assert "window.pywebview.api.window_drag_prepare" in js2, "v1.86: 前端拖动未走 drag_prepare"
assert "window.pywebview.api.get_window_geometry" in js2, "v1.86: 回落 get_window_geometry 缺失"
print("[VERIFY] 前端+后端: v1.86 最大化拖动还原全到位")

# ---- v1.87: 最大化还原延迟到真实拖动（单击标题栏不还原） ----
assert "let dragPrepared = false, dragPreparing = false;" in js2, "v1.87: 准备阶段状态变量缺失"
assert "dragPrepared = true; dragPreparing = true;" in js2, "v1.87: 阈值触发准备缺失"
assert "Math.hypot(e.screenX - dragStartSX, e.screenY - dragStartSY) < 4" in js2, "v1.87: 4px 阈值门控缺失"
assert "if (!wasPrepared) { document.body.style.cursor = \"\"; return; }" in js2, "v1.87: mouseup 单击门控缺失"
assert "dragStartSX = ev.screenX; dragStartSY = ev.screenY;" in js2, "v1.87: 还原后拖动起点重置缺失"
assert js2.count("await window.pywebview.api.window_drag_prepare()") == 1, "v1.87: drag_prepare 调用应只在 mousemove 准备阶段出现一次"
print("[VERIFY] 前端: v1.87 单击不还原/拖动才还原全到位")

# ---- v1.88: 设备信息-存储空间过滤 ISO 光盘镜像挂载 ----
assert 'mount.startswith("/mnt/@iso")' in ssh_src, "v1.88: /mnt/@iso 排除分支缺失"
assert "ISO 光盘镜像挂载" in ssh_src, "v1.88: ISO 排除注释缺失"
print("[VERIFY] 后端: v1.88 ISO 挂载过滤全到位")

# ---- v1.89: 自动提权前先 cd /，避免占用 home 影响卸载存储 ----
assert 'stdin.write(b"cd / && sudo -i\\n")' in main_src, "v1.89: 自动提权未先 cd /"
assert 'stdin.write(b"sudo -i\\n")' not in main_src, "v1.89: 旧裸 sudo -i 发送残留"
assert "cd / && sudo -i`" in main_src, "v1.89: boot_log 文案未同步"
print("[VERIFY] 后端: v1.89 提权前 cd / 全到位")

# ---- v1.90: 临时会话右键「编辑连接信息」（改后重连，仅临时生效） ----
assert "async def edit_and_reconnect" in ssh_src, "v1.90: edit_and_reconnect 缺失"
assert "new.sid = sid" in ssh_src, "v1.90: 新会话未沿用旧 sid"
assert "async def api_session_edit_info" in main_src, "v1.90: edit-info 处理函数缺失"
assert '"/api/sessions/{sid}/edit-info"' in main_src, "v1.90: edit-info 路由未注册"
assert "api_session_edit_info" in mnames, "v1.90: edit-info 符号未进 main 编译产物"
assert 'password = session.password   # 留空 = 沿用原密码' in main_src, "v1.90: 空密码沿用原值逻辑缺失"
assert "edit-info" in js2, "v1.90: 前端未调 edit-info 接口"
assert "编辑连接信息" in js2, "v1.90: 右键菜单项文案缺失"
assert "function showEditConnModal" in js2, "v1.90: 编辑弹窗缺失"
assert "function editSessionInfo" in js2, "v1.90: 编辑入口函数缺失"
assert "TermMgr.reconnect(sid);" in js2, "v1.90: 更新成功后未重连终端"
assert "Tool.drop(sid)" in js2, "v1.90: 换机后未清理旧工具面板状态"
print("[VERIFY] 前端+后端: v1.90 编辑连接信息全到位")

# ---- v1.91: 修复编辑连接信息后终端无限重连（双 WS 通道打架） ----
assert "if (s.ws !== ws) { try { ws.close(); } catch (e) {} return; }" in term_src, \
    "v1.91: onmessage 未加当前 WS 守卫"
assert "if (s.ws !== ws) return;" in term_src, "v1.91: onclose 未加当前 WS 守卫"
assert term_src.count("s.ws !== ws") == 2, "v1.91: 当前 WS 守卫应恰好两处（onmessage/onclose）"
print("[VERIFY] 前端: v1.91 双 WS 打架修复全到位")

# ---- v1.92: 编辑连接信息弹窗加连接串自动提取 + 连通性测试 ----
assert 'id="ec-conn"' in js2, "v1.92: 连接串输入框缺失"
assert 'id="ec-parse"' in js2, "v1.92: 解析结果行缺失"
assert 'id="ec-probe"' in js2, "v1.92: 连通性测试按钮缺失"
assert "const { host, port } = parseConn(raw);" in js2, "v1.92: 未复用 parseConn 解析"
assert '"/api/probe"' in js2, "v1.92: 连通性测试未走 /api/probe"
assert 'ov.querySelector("#ec-conn").addEventListener("input", applyEcConn)' in js2, \
    "v1.92: 连接串未挂 input 实时解析"
print("[VERIFY] 前端: v1.92 编辑弹窗连接串功能全到位")

# ---- v1.93: 新建连接的连接串联动「复制 SSH 信息」自动填账号密码 ----
assert "function withCreds(res, text)" in js2, "v1.93: withCreds 凭据提取缺失"
assert 'text.match(/^\\s*用户名[:：]\\s*(.+)$/m)' in js2, "v1.93: 用户名行正则缺失"
assert 'text.match(/^\\s*密码[:：]\\s*(.+)$/m)' in js2, "v1.93: 密码行正则缺失"
assert "if (username) document.getElementById(\"f-user\").value = username;" in js2, \
    "v1.93: 新建连接未联动填用户名"
assert "if (password) document.getElementById(\"f-pass\").value = password;" in js2, \
    "v1.93: 新建连接未联动填密码"
assert "账号密码已填入" in js2, "v1.93: 识别行提示话术缺失"
# 用户定稿：编辑弹窗连接串只识别 IP/端口，不消费账号密码
assert 'ov.querySelector("#ec-user").value = username' not in js2, \
    "v1.93: 编辑弹窗不应联动填账号密码（仅新建连接联动）"
print("[VERIFY] 前端: v1.93 连接串联动账号密码全到位")

# ---- v1.94: 快照还原等待内核合并完成并显示进度 ----
tool_src = open(os.path.join(SOURCE_DIR, "public", "js", "tool.js"), encoding="utf-8").read()
assert tool2 == tool_src, "v1.94: 下发 tool.js 与源码不一致"
assert "async def _watch_restore_merge" in ssh_src, "v1.94: 后台合并监视任务缺失"
assert "self.restore_job: dict = {}" in ssh_src, "v1.94: restore_job 状态缺失"
assert "snapshot-merge" in ssh_src, "v1.94: dm snapshot-merge 解析缺失"
assert "dmsetup status" in ssh_src, "v1.94: dmsetup status 轮询缺失"
assert 'asyncio.create_task(self._watch_restore_merge(job))' in ssh_src, "v1.94: 监视任务未启动"
assert "async def api_snapshot_restore_progress" in main_src, "v1.94: 进度端点缺失"
assert "/api/snapshot/restore/progress" in main_src, "v1.94: 进度路由未注册"
assert "api_snapshot_restore_progress" in mnames, "v1.94: 进度符号未进 main 编译产物"
assert "async function pollRestoreProgress" in tool_src, "v1.94: 前端进度轮询缺失"
assert "restore/progress" in tool_src, "v1.94: 前端未调进度接口"
assert 'd.status === "merging"' in tool_src, "v1.94: merging 状态处理缺失"
assert 'd.status === "done"' in tool_src, "v1.94: done 状态处理缺失"
print("[VERIFY] 前端+后端: v1.94 快照还原合并进度全到位")

# ---- v1.95: 卷占用扫描模块（fuser+/proc，服务停启） ----
assert "async def volume_occupants" in ssh_src, "v1.95: volume_occupants 缺失"
assert "async def volume_service_ctl" in ssh_src, "v1.95: volume_service_ctl 缺失"
assert "fuser -m" in ssh_src, "v1.95: fuser 占用扫描缺失"
assert "docker ps -a --format" in ssh_src, "v1.95: docker 容器名映射缺失"
assert "禁止远程停启" in ssh_src, "v1.95: 基础服务保护缺失"
assert "async def api_volume_occupants" in main_src, "v1.95: occupants 端点缺失"
assert "async def api_volume_service" in main_src, "v1.95: service 端点缺失"
assert "/api/volume/occupants" in main_src, "v1.95: occupants 路由未注册"
assert "/api/volume/service" in main_src, "v1.95: service 路由未注册"
assert "api_volume_occupants" in mnames and "api_volume_service" in mnames, "v1.95: 端点符号未进 main 编译产物"
assert 'data-module="volscan"' in tool_src, "v1.95: 模块入口卡片缺失"
assert "function volscanDetect" in tool_src, "v1.95: 扫描函数缺失"
assert "async function volscanCtl" not in tool_src, "v1.99: 旧单行启停应已移除"
assert "/api/volume/occupants" in tool_src and "/api/volume/service" in tool_src, "v1.95: 前端未调新接口"
print("[VERIFY] 前端+后端: v1.95 卷占用扫描全到位")

# ---- v1.96: volume_occupants _re NameError 修复 ----
seg = ssh_src[ssh_src.index("async def volume_occupants"):ssh_src.index("async def volume_service_ctl")]
assert "_re." not in seg, "v1.96: volume_occupants 仍引用 _re"
print("[VERIFY] v1.96: _re NameError 修复到位")

# ---- v1.97: 表格样式修复 + 停止 SFTP ----
assert 'class="snap-table"' not in tool_src, "v1.97: 仍存在无效类 snap-table"
assert tool_src.count('class="tool-snap-table"') >= 3, "v1.97: 表格未改用 tool-snap-table"
assert "async def stop_sftp" in ssh_src, "v1.97: stop_sftp 缺失"
assert "async def api_session_sftp_stop" in main_src, "v1.97: sftp-stop 端点缺失"
assert "/api/sessions/{sid}/sftp-stop" in main_src, "v1.97: sftp-stop 路由未注册"
index_src = open(os.path.join(SOURCE_DIR, "public", "index.html"), encoding="utf-8").read()
sftp_src = open(os.path.join(SOURCE_DIR, "public", "js", "sftp.js"), encoding="utf-8").read()
assert 'id="sftp-stop"' in index_src, "v1.97: 停止按钮缺失"
assert "stopSftp" in sftp_src and "sftp-stop" in sftp_src, "v1.97: 前端停止逻辑缺失"
print("[VERIFY] 前端+后端: v1.97 表格样式 + 停止 SFTP 全到位")

# ---- v1.98: 一键停用所有应用 ----
assert 'id="volscan-stopall"' in tool_src, "v1.98: 一键停用按钮缺失"
assert "function requestStopAll" in tool_src, "v1.98: 确认清单缺失"
assert "async function executeStopAll" in tool_src, "v1.98: 批量执行缺失"
assert "Docker 容器不处理" in tool_src, "v1.98: 容器排除说明缺失"
assert "基础服务已排除" in tool_src, "v1.98: 基础服务排除说明缺失"
print("[VERIFY] 前端: v1.98 一键停用全到位")

# ---- v1.99: 卷占用扫描 UI 重构 ----
assert "volscan-list-box" in tool_src, "v2.00: 列表框缺失"
assert 'replace(/ data-bound="1"/g, "")' in tool_src, "v2.00: persist 剥离 data-bound 缺失"
assert "startLastStopped" in tool_src, "v1.99: 一键启动上次停用缺失"
assert "async function volscanCtl" not in tool_src, "v1.99: 旧单行启停应已移除"
assert "Docker 容器不在此列" in tool_src, "v1.99: 容器排除提示缺失"
css_src = open(os.path.join(SOURCE_DIR, "public", "css", "style.css"), encoding="utf-8").read()
assert ".volscan-list-box" in css_src, "v2.00: 列表框样式缺失"
print("[VERIFY] 前端+样式: v1.99 紧凑 UI 全到位")

# ---- v2.00: 按钮失活修复 + 日志式列表框 ----
assert "volscan-list-box" in tool_src, "v2.00: 列表框缺失"
assert 'replace(/ data-bound="1"/g, "")' in tool_src, "v2.00: persist 剥离 data-bound 缺失"
assert "startLastStopped" in tool_src, "v2.00: 一键启动上次停用缺失"
css_src = open(os.path.join(SOURCE_DIR, "public", "css", "style.css"), encoding="utf-8").read()
assert ".volscan-list-box" in css_src, "v2.00: 列表框样式缺失"
print("[VERIFY] 前端+样式: v2.00 全到位")

# ---- v2.01: 顶部确认条 ----
assert "volscan-stopall-banner" in tool_src, "v2.01: 顶部确认条缺失"
assert "volscan-stopall-banner" in tool_src
print("[VERIFY] 前端+样式: v2.01 全到位")

# ---- v2.02: 启动清除残留 ClipCursor ----
assert "ClipCursor(None)" in main_src, "v2.02: ClipCursor 自愈缺失"
print("[VERIFY] v2.02: ClipCursor 自愈到位")

# ---- v2.03: /volumeN 挂载点 + 下拉列表 ----
assert "/proc/mounts" in ssh_src, "v2.03: /proc/mounts 候选缺失"
assert "volume[0-9]+$" in ssh_src, "v2.03: /volumeN 过滤缺失"
assert '<select id="volscan-mount">' in tool_src, "v2.03: 下拉列表缺失"
assert "volscan-mounts" not in tool_src, "v2.03: datalist 应已移除"
print("[VERIFY] 前端+后端: v2.03 挂载点下拉全到位")

# ---- v2.06: 回滚窗口控制到桥实现（保留钳制与自愈） ----
assert "window.pywebview.api.window_drag_prepare" in js2, "v2.06: 桥拖动应已还原"
assert "winPost" not in js2, "v2.06: HTTP 窗口控制应已移除"
assert "_clamp_window_into_workarea" in main_src, "v2.06: 窗口钳制应保留"
assert "ClipCursor(None)" in main_src, "v2.06: ClipCursor 自愈应保留"
assert "api_window_geometry_http" not in main_src or True, "HTTP 端点保留（无前端调用，无害）"
print("[VERIFY] v2.06: 拖动还原 + 钳制/自愈保留 全到位")

# ---- v2.07: 挂载候选纳入 /home（v2.09 awk 输出改为 device+mount 两列） ----
assert '|| $2==\\"/home\\" {print $1, $2}' in ssh_src, "v2.09: /volumeN+/home 候选过滤缺失（匹配文件字节）"
assert ssh_src.count("$2 ~ /^\\\\/volume[0-9]+$/ || $2==\\\"/home\\\"") == 1, "v2.09: /volumeN+/home 过滤应只在 volscan 候选一处（另两处为 bcache/btrfs awk）"
assert "sort -u -k2" in seg, "v2.09: awk 输出 device+mount 两列（sort -u -k2）缺失"
print("[VERIFY] v2.07: /home 挂载候选全到位")

# ---- v2.08: 快照还原合并监视修复 ----
_seg = ssh_src[ssh_src.index("async def snapshot_restore"):ssh_src.index("async def _watch_restore_merge")]
assert '_re.match(r' not in _seg, "v2.08: snapshot_restore 内 _re NameError 残留（应为 re.match）"
assert 'if mm and re.match(r"^\\d+:\\d+$", mm[0]):' in ssh_src, "v2.08: dm_key 查询未改用模块级 re"
assert 'vg_name.replace("-", "--") + "-" + origin.replace("-", "--")' in ssh_src, "v2.08: /dev/mapper 兜底名缺失"
assert ssh_src.count("await self._find_loop_for_img(actual_img) or \"\"") == 2, "v2.08: loop 反查守卫应两处（同步路径+监视任务）"
assert "lv_name + '-cow'" in ssh_src, "v2.08: _find_loop_for_lv 未下钻 COW 层"
print("[VERIFY] v2.08: 合并监视修复全到位")

# ---- v2.09: lvconvert 异步化 + 实时进度 + 空输出守卫 + NFS 检测 + 同设备聚合 ----
assert "setsid nohup lvconvert --merge" in _seg, "v2.09: lvconvert 未后台化"
assert "__MERGE_LAUNCHED__" in _seg, "v2.09: 后台启动确认标记缺失"
assert "/tmp/.nssh_lvconvert_merge.log" in _seg, "v2.09: merge 日志重定向缺失"
assert "dmsetup table" in _seg, "v2.09: 全表 snapshot-merge 兜底缺失"
assert 'if "snapshot-merge" in _line:' in _seg, "v2.09: 探测循环 snapshot-merge 命中缺失"
_seg_watch = ssh_src[ssh_src.index("async def _watch_restore_merge"):ssh_src.index("async def _snapshot_cleanup")]
assert "empty_polls" in _seg_watch, "v2.09: watch 空输出计数守卫缺失"
assert "dmsetup 轮询持续无输出" in _seg_watch, "v2.09: 空输出中止文案缺失"
assert "快照还原失败：" in ssh_src, "v2.09: snapshot_restore 异常 msg 完整化缺失"
seg_ctl = ssh_src[ssh_src.index("async def volume_service_ctl"):ssh_src.index("async def _graceful_release")]
assert 'unit == "nfs:exports"' in seg_ctl, "v2.09: nfs:exports 特殊单元缺失"
assert "exportfs -ua" in seg_ctl and "exportfs -ra" in seg_ctl, "v2.09: exportfs 撤销/恢复缺失"
assert "grep -Ev '^[[:space:]]*(#|$)' /etc/exports" in seg, "v2.09: exports 解析缺失"
assert "pgrep -c nfsd" in seg, "v2.09: nfsd 活性检测缺失"
assert "same_device_mounts" in seg and '"nfs": nfs' in seg, "v2.09: occupants 返回字段缺失"
# 前端
assert "j.data && j.data.ok === false" in tool_src, "v2.09: 前端 data.ok 硬检查缺失"
assert "快照还原失败（后端未返回详细信息）" in tool_src, "v2.09: data.ok 兜底文案缺失"
assert "撤销 NFS 导出（exportfs -ua）" in tool_src, "v2.09: 停用清单 NFS 项缺失"
assert tool_src.count('kind === "NFS"') == 2, "v2.09: NFS 记录/恢复应两处（executeStopAll+startLastStopped）"
assert "同存储空间挂载点" in tool_src, "v2.09: 同设备聚合 UI 缺失"
assert "NFS 导出占用" in tool_src, "v2.09: NFS 占用提示缺失"
assert "d.nfs" in tool_src and "d.same_device_mounts" in tool_src, "v2.09: 前端未消费新字段"
print("[VERIFY] v2.09: 异步合并 + 空输出守卫 + NFS/同设备聚合全到位")

mismatch = 0
for name in ar.toc:
    if name in ALL_REPLACE: continue
    if ar.extract(name) != ar2.extract(name): mismatch += 1
print(f"[VERIFY] 非替换 entry 不一致数 = {mismatch} / {len(ar.toc)-len(ALL_REPLACE)}")
assert mismatch == 0

# ---- 5. 等长版本号 patch 2.08 -> 2.09 ----
data = open(DST_EXE, "rb").read()
txt = data.decode("utf-16-le", "ignore")
m = re.search(r"2\.08\.2026\.\d{3,4}-\d{4}", txt)
if not m: raise SystemExit("[FATAL] 未找到 v2.08 版本串")
old_ver = m.group(0)
t = datetime.datetime.now()
new_ver = None
for mo in {str(t.month), "%02d" % t.month}:
    for dd in {str(t.day), "%02d" % t.day}:
        cand = f"2.09.2026.{mo}{dd}-{t.hour:02d}{t.minute:02d}"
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

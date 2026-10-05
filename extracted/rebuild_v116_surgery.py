"""
v1.16 手术重建：以 v1.15 手术版为基底（已包含 1407 原始 main + 最大化修复 + 工具面板 CSS + 已注入版本号），
仅重新替换前端 5 文件（含最新 tool.js）。
本次修正：除「本身是缓存池 VG」和「VG 内 LV 含缓存」两级过滤外，新增「真身 VG」判定——
若一个普通 VG 的名字拼上 "_bcache" / "_lvmcache" 能命中某个存在的缓存池 VG，则该 VG 也禁止创建快照
（绿联 bcache 结构：ug_xxx_pool4 的真身在 ug_xxx_pool4_bcache 后面，这种 VG 的 LV 实际由缓存提供，不应建 LVM 快照）。
"""
import os, struct, zlib, marshal, types
from PyInstaller.archive.readers import CArchiveReader

SRC_EXE = r"C:\Users\2721\Desktop\workbuddy\backup\ugreen-NAS-SSH-Client-v1.15-20260824.exe"   # v1.15 手术版（main/前端均已修复，版本号已注入）
DST_EXE = r"C:\Users\2721\Desktop\workbuddy\ugreen-NAS-SSH-Client.exe"
SOURCE_PUBLIC = r"C:\Users\2721\WorkBuddy\2026-08-21-15-23-39\source\public"
SOURCE_ROOT = r"C:\Users\2721\WorkBuddy\2026-08-21-15-23-39\source"

COMPRESS_LEVEL = 9
TOC_ENTRY_HEADER_LEN = 18

# ---- 1. 从 source/main.py 编译，提取要替换的函数/类 code object ----
with open(os.path.join(SOURCE_ROOT, 'main.py'), 'r', encoding='utf-8') as f:
    src_text = f.read()
src_code = compile(src_text, 'main.py', 'exec')

def find_code(co, name):
    """递归在 co_consts 里找名为 name 的 code object（函数或类体）。"""
    for c in co.co_consts:
        if hasattr(c, 'co_name') and c.co_name == name:
            return c
        if hasattr(c, 'co_consts'):
            r = find_code(c, name)
            if r:
                return r
    return None

REPLACE_FUNC_NAMES = {
    '_is_workarea_maximized',
    '_maximize_to_workarea',
    '_restore_normal_geometry',
    'WindowApi',
}
replace_funcs = {}
for fn in REPLACE_FUNC_NAMES:
    c = find_code(src_code, fn)
    if c is None:
        raise SystemExit(f"[FATAL] 在 source/main.py 找不到函数/类: {fn}")
    replace_funcs[fn] = c
print("[INFO] 从 source 提取替换函数:", sorted(replace_funcs.keys()))

# ---- 2. 提取 1407 的 main code object ----
ar = CArchiveReader(SRC_EXE)
main_data = ar.extract('main')
main_code = marshal.loads(main_data)   # 这是 1407 的 main module code object

# 递归替换：在 main_code 及其 co_consts 里，把所有名为 REPLACE 的 code object 换成新的
def replace_in_consts(co, mapping):
    new_consts = list(co.co_consts)
    changed = False
    for i, c in enumerate(new_consts):
        if hasattr(c, 'co_name') and c.co_name in mapping:
            new_consts[i] = mapping[c.co_name]
            changed = True
        elif hasattr(c, 'co_consts'):
            rep = replace_in_consts(c, mapping)
            if rep is not None:
                new_consts[i] = rep
                changed = True
    if changed:
        return co.replace(co_consts=tuple(new_consts))
    return None

new_main_code = replace_in_consts(main_code, replace_funcs)
if new_main_code is None:
    raise SystemExit("[FATAL] 未能在 main code object 中定位要替换的函数")
main_code = new_main_code

# 序列化新的 main 模块
new_main_marshalled = marshal.dumps(main_code)
new_main_compressed = zlib.compress(new_main_marshalled, COMPRESS_LEVEL)
print(f"[INFO] 新 main 模块: marshal={len(new_main_marshalled)} 压缩={len(new_main_compressed)}")

# ---- 3. 读原 exe 全部字节 + 元数据 ----
with open(SRC_EXE, 'rb') as f:
    whole = f.read()
bootloader_size = ar._start_offset
archive_start = bootloader_size
with open(SRC_EXE, 'rb') as f:
    f.seek(-88, os.SEEK_END)
    cookie = f.read(88)
    magic, archive_length, toc_offset_abs, toc_length, pyvers, pylib_name = struct.unpack('!8sIIII64s', cookie)

# ---- 4. 前端替换数据 ----
REPLACE_FRONTEND = {
    'public\\css\\style.css': os.path.join(SOURCE_PUBLIC, 'css', 'style.css'),
    'public\\index.html':     os.path.join(SOURCE_PUBLIC, 'index.html'),
    'public\\js\\sftp.js':    os.path.join(SOURCE_PUBLIC, 'js', 'sftp.js'),
    'public\\js\\device.js':  os.path.join(SOURCE_PUBLIC, 'js', 'device.js'),
    'public\\js\\tool.js':    os.path.join(SOURCE_PUBLIC, 'js', 'tool.js'),
}
frontend_data = {}
for name, path in REPLACE_FRONTEND.items():
    with open(path, 'rb') as f:
        raw = f.read()
    frontend_data[name] = (zlib.compress(raw, 9), len(raw))

# main 也作为替换项
all_replace = dict(frontend_data)
all_replace['main'] = (new_main_compressed, len(new_main_marshalled))

toc_items = list(ar.toc.items())
for name in all_replace:
    assert name in ar.toc, f"TOC 缺 {name}"

new_data_parts = []
new_toc_meta = []
for name, t in toc_items:
    off, clen, ulen, flag, tc = t
    if name in all_replace:
        comp, uncomp = all_replace[name]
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
new_data_blob = b''.join(new_data_parts)
print(f"[INFO] 新数据区长度 = {len(new_data_blob)}")

serialized_parts = []
for data_offset, clen, ulen, flag, tc, name in new_toc_meta:
    name_bytes = name.encode('utf-8')
    name_length = len(name_bytes) + 1
    entry_length = TOC_ENTRY_HEADER_LEN + name_length
    if entry_length % 16 != 0:
        name_length += 16 - (entry_length % 16)
    entry_length_actual = TOC_ENTRY_HEADER_LEN + name_length
    part = struct.pack(
        f'!IIIIBc{name_length}s',
        entry_length_actual, data_offset, clen, ulen, flag,
        tc.encode('ascii'), name_bytes)
    serialized_parts.append(part)
toc_data = b''.join(serialized_parts)
toc_offset_new = len(new_data_blob)
archive_length_new = toc_offset_new + len(toc_data) + 88

TEMP = DST_EXE + '.pkg.tmp'
if os.path.isfile(TEMP):
    os.remove(TEMP)
with open(TEMP, 'wb') as fp:
    fp.write(new_data_blob)
    fp.write(toc_data)
    fp.write(struct.pack('!8sIIII64s', b'MEI\x0c\x0b\n\x0b\x0e',
                         archive_length_new, toc_offset_new, len(toc_data),
                         pyvers, pylib_name.rstrip(b'\0').ljust(64, b'\0')))
with open(SRC_EXE, 'rb') as src:
    bootloader = src.read(bootloader_size)
with open(DST_EXE, 'wb') as out:
    out.write(bootloader)
    with open(TEMP, 'rb') as pkg:
        while True:
            c = pkg.read(64 * 1024)
            if not c:
                break
            out.write(c)
os.remove(TEMP)
print(f"[OK] 拼接完成, dst size = {os.path.getsize(DST_EXE)}")

# ---- 5. 验证 ----
ar2 = CArchiveReader(DST_EXE)
print(f"[VERIFY] dst entries = {len(ar2.toc)}")
# 校验 main 解压后是合法 code object
got = ar2.extract('main')
try:
    mc = marshal.loads(got)
    print(f"[VERIFY] main 解压后 code object: co_name={mc.co_name}, "
          f"含 _is_workarea_maximized={any(hasattr(c,'co_name') and c.co_name=='_is_workarea_maximized' for c in mc.co_consts)}")
except Exception as e:
    print(f"[VERIFY] main marshal 失败: {e}")
# 前端校验
for name, path in REPLACE_FRONTEND.items():
    with open(path, 'rb') as f:
        raw = f.read()
    g = ar2.extract(name)
    print(f"  [{'OK' if g==raw else 'MISMATCH'}] {name}")
# 逐 entry 一致性
replace_names = set(all_replace.keys())
mismatch = 0
for name in ar.toc:
    if name in replace_names:
        continue
    o = ar.extract(name)
    f2 = ar2.extract(name)
    if o != f2:
        mismatch += 1
        if mismatch <= 10:
            print(f"  MISMATCH {name}: {len(o)} vs {len(f2)}")
print(f"[VERIFY] 不一致 entry 数 = {mismatch} / {len(ar.toc)-len(replace_names)}")
print(f"[DONE] {DST_EXE}")

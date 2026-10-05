"""
v1.26 设备信息面板：SSH 断开后不再刷新，保留最后一次正常内容。
以当前已交付的 v1.25 exe 为基底，仅替换前端文件。
末尾对版本串做等长 UTF-16-LE patch 到 v1.26。
"""
import os, struct, zlib, re, datetime
from PyInstaller.archive.readers import CArchiveReader

SRC_EXE = r"C:\Users\2721\Desktop\workbuddy\ugreen-NAS-SSH-Client.exe"
DST_EXE = SRC_EXE  # 覆盖式更新正式名
SOURCE_PUBLIC = r"C:\Users\2721\WorkBuddy\2026-08-21-15-23-39\source\public"

COMPRESS_LEVEL = 9
TOC_ENTRY_HEADER_LEN = 18

REPLACE_FRONTEND = {
    "public\\index.html": os.path.join(SOURCE_PUBLIC, "index.html"),
    "public\\css\\style.css": os.path.join(SOURCE_PUBLIC, "css", "style.css"),
    "public\\js\\app.js": os.path.join(SOURCE_PUBLIC, "js", "app.js"),
    "public\\js\\sftp.js": os.path.join(SOURCE_PUBLIC, "js", "sftp.js"),
    "public\\js\\device.js": os.path.join(SOURCE_PUBLIC, "js", "device.js"),
    "public\\js\\tool.js": os.path.join(SOURCE_PUBLIC, "js", "tool.js"),
}

ALL_REPLACE = {}
for entry_name, src_path in REPLACE_FRONTEND.items():
    raw = open(src_path, "rb").read()
    comp = zlib.compress(raw, COMPRESS_LEVEL)
    ALL_REPLACE[entry_name] = (comp, len(raw))
    print(f"[INFO] {entry_name}: src={len(raw)} -> comp={len(comp)}")

with open(SRC_EXE, "rb") as f:
    whole = f.read()
ar = CArchiveReader(SRC_EXE)
bootloader_size = ar._start_offset
archive_start = bootloader_size

with open(SRC_EXE, "rb") as f:
    f.seek(-88, os.SEEK_END)
    cookie = f.read(88)
    magic, archive_length, toc_offset_abs, toc_length, pyvers, pylib_name = struct.unpack("!8sIIII64s", cookie)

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
with open(TEMP, "wb") as fp:
    fp.write(new_data_blob)
    fp.write(toc_data)
    fp.write(struct.pack("!8sIIII64s", b"MEI\x0c\x0b\n\x0b\x0e",
                         archive_length_new, toc_offset_new, len(toc_data),
                         pyvers, pylib_name.rstrip(b"\0").ljust(64, b"\0")))
with open(TEMP, "rb") as pkg:
    blob = pkg.read()
with open(DST_EXE, "wb") as out:
    out.write(whole[:bootloader_size])
    out.write(blob)
if os.path.isfile(TEMP):
    try:
        os.rename(TEMP, TEMP + ".old")
    except Exception:
        pass
print(f"[OK] 拼接完成, dst size = {os.path.getsize(DST_EXE)}")

# ---- 3. 关键内容校验 ----
ar2 = CArchiveReader(DST_EXE)
new_app = ar2.extract("public\\js\\app.js").decode("utf-8")
new_device = ar2.extract("public\\js\\device.js").decode("utf-8")
new_css = ar2.extract("public\\css\\style.css").decode("utf-8")
new_html = ar2.extract("public\\index.html").decode("utf-8")
assert "openDelModal" in new_app and "doDeleteSaved" in new_app, "app.js 未写入删除逻辑"
assert "initDelModal" in new_app, "app.js 未写入 initDelModal 绑定"
assert "confirmDelete" in new_app and "reallyDeleteSaved" in new_app, "app.js 未写入删除开关逻辑"
assert 'id="del-modal"' in new_html and 'id="del-confirm"' in new_html, "index.html 未写入删除确认弹窗"
assert 'id="set-confirm-delete"' in new_html, "index.html 未写入设置开关"
assert "initModalDrag" in new_app, "app.js 丢失 initModalDrag(守卫)"
assert ".modal-head" in new_css and "cursor: move" in new_css, "style.css 改动未写入"
# v1.25 核心校验
toast_line = 'Status.toast("设置已应用", "已应用", "ok")'
assert toast_line in new_app, f"app.js 未写入修正后的 toast 文案"
# v1.26 核心校验
assert "setSessionStatus" in new_device, "device.js 未写入 setSessionStatus"
assert "lastGoodData" in new_device, "device.js 未写入 lastGoodData"
assert "保留最后一次正常内容" in new_device, "device.js 注释/逻辑缺失"
assert "DeviceInfo.setSid(sid, s.status)" in new_app, "app.js selectSession 未传状态"
assert "DeviceInfo.setSessionStatus(status)" in new_app, "app.js termstatus 未同步状态"
print("[VERIFY] device.js 已加入断连保留逻辑；app.js 已同步会话状态到 DeviceInfo")

# ---- 4. 等长 UTF-16-LE 版本串 patch 1.25 -> 1.26 ----
data = open(DST_EXE, "rb").read()
txt = data.decode("utf-16-le", "ignore")
m = re.search(r"1\.25\.2026\.\d{3,4}-\d{4}", txt)
if not m:
    raise SystemExit("[FATAL] 未找到 v1.25 版本串")
old_ver = m.group(0)
t = datetime.datetime.now()
new_ver = f"1.26.2026.825-{t.hour:02d}{t.minute:02d}"
assert len(new_ver) == len(old_ver), f"版本串长度不一致 {len(new_ver)} != {len(old_ver)}"
old_b = old_ver.encode("utf-16-le")
new_b = new_ver.encode("utf-16-le")
cnt = data.count(old_b)
assert cnt >= 1, "未找到旧版本串二进制"
data2 = data.replace(old_b, new_b)
assert len(data2) == len(data), "替换后长度变化"
open(DST_EXE, "wb").write(data2)
chk = open(DST_EXE, "rb").read().decode("utf-16-le", "ignore")
print(f"[VERSION] 已将 {old_ver} -> {new_ver} (替换 {cnt} 处)")
assert new_ver in chk and old_ver not in chk, "版本串 patch 校验失败"
print(f"[DONE] {DST_EXE}")

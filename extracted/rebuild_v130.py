"""
v1.30：编辑已保存连接时隐藏密码显示按钮，避免他人直接查看已保存密码。
以当前已交付的 v1.29 exe 为基底，仅替换前端文件：
  public\js\app.js    （新增 setPwdToggleVisible，新建/编辑区分显示）
  public\index.html   （无变化，复用已有 f-pass-toggle）
  public\css\style.css（无变化，复用已有 .pwd-toggle）
末尾做等长版本号 patch 1.29 -> 1.30。
若写正式名被占用，改写到临时名 .v1.30.new.exe。
"""
import os, struct, zlib, re, datetime
from PyInstaller.archive.readers import CArchiveReader

SRC_EXE = r"C:\Users\2721\Desktop\workbuddy\ugreen-NAS-SSH-Client.exe"
DST_EXE = SRC_EXE
SOURCE_PUBLIC = r"C:\Users\2721\WorkBuddy\2026-08-21-15-23-39\source\public"

COMPRESS_LEVEL = 9
TOC_ENTRY_HEADER_LEN = 18

REPLACE_FRONTEND = {
    "public\\js\\app.js": os.path.join(SOURCE_PUBLIC, "js", "app.js"),
    "public\\index.html": os.path.join(SOURCE_PUBLIC, "index.html"),
    "public\\css\\style.css": os.path.join(SOURCE_PUBLIC, "css", "style.css"),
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

try:
    with open(SRC_EXE, "rb") as src:
        bootloader = src.read(bootloader_size)
    with open(DST_EXE, "wb") as out:
        out.write(bootloader)
        with open(TEMP, "rb") as pkg:
            while True:
                c = pkg.read(64 * 1024)
                if not c:
                    break
                out.write(c)
except PermissionError:
    print(f"[WARN] 写正式名被占用（PermissionError），改写到临时名")
    alt = DST_EXE.replace(".exe", ".v1.30.new.exe")
    with open(SRC_EXE, "rb") as src:
        bootloader = src.read(bootloader_size)
    with open(alt, "wb") as out:
        out.write(bootloader)
        with open(TEMP, "rb") as pkg:
            while True:
                c = pkg.read(64 * 1024)
                if not c:
                    break
                out.write(c)
    DST_EXE_FINAL = alt
else:
    if os.path.isfile(TEMP):
        try: os.remove(TEMP)
        except Exception: pass
    DST_EXE_FINAL = DST_EXE
print(f"[OK] 拼接完成, dst={DST_EXE_FINAL} size = {os.path.getsize(DST_EXE_FINAL)}")

ar2 = CArchiveReader(DST_EXE_FINAL)
new_app = ar2.extract("public\\js\\app.js").decode("utf-8")
assert "setPwdToggleVisible" in new_app, "app.js 未写入 setPwdToggleVisible"
assert "setPwdToggleVisible(false)" in new_app, "app.js 未在编辑模式隐藏密码按钮"
assert "setPwdToggleVisible(true)" in new_app, "app.js 未在新建模式显示密码按钮"
new_html = ar2.extract("public\\index.html").decode("utf-8")
assert "f-pass-toggle" in new_html, "index.html 未保留密码显示按钮"
new_css = ar2.extract("public\\css\\style.css").decode("utf-8")
assert ".pwd-toggle" in new_css, "style.css 未保留密码显示样式"
print("[VERIFY] 前端三文件均已替换，逻辑校验通过")

# 等长 UTF-16-LE 版本串 patch 1.29 -> 1.30
data = open(DST_EXE_FINAL, "rb").read()
txt = data.decode("utf-16-le", "ignore")
m = re.search(r"1\.29\.2026\.\d{3,4}-\d{4}", txt)
if not m:
    raise SystemExit("[FATAL] 未找到 v1.29 版本串")
old_ver = m.group(0)
t = datetime.datetime.now()
new_ver = f"1.30.2026.826-{t.hour:02d}{t.minute:02d}"
assert len(new_ver) == len(old_ver), f"版本串长度不一致 {len(new_ver)} != {len(old_ver)}"
old_b = old_ver.encode("utf-16-le")
new_b = new_ver.encode("utf-16-le")
cnt = data.count(old_b)
assert cnt >= 1, "未找到旧版本串二进制"
data2 = data.replace(old_b, new_b)
assert len(data2) == len(data), "替换后长度变化"
open(DST_EXE_FINAL, "wb").write(data2)
chk = open(DST_EXE_FINAL, "rb").read().decode("utf-16-le", "ignore")
assert new_ver in chk and old_ver not in chk, "版本串 patch 校验失败"
print(f"[VERSION] 已将 {old_ver} -> {new_ver} (替换 {cnt} 处)")
print(f"[DONE] {DST_EXE_FINAL}")

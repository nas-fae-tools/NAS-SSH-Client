import sys, struct, zlib

exe = r"C:\Users\2721\Desktop\workbuddy\ugreen-NAS-SSH-Client.exe"
data = open(exe, "rb").read()

# 找 CArchive magic
idx = data.rfind(b"MEI\x0c\x0b\x0a\x0b\x0e")
print("CArchive magic at", idx, "len", len(data))

# 在 CArchive 范围内搜索 app.js 的目录项 (name 在 TOC 中明文)
name = b"public/js/app.js"
pos = data.find(name, idx)
print("app.js name found at", pos)
if pos > 0:
    # TOC entry 头部在 name 之前: !IIIIBc 18字节 + name(16对齐)
    # name 之前是 18 字节 header，header 前是上一个 entry 的 name+padding
    # 我们直接向后扫描直到下一个合理边界，提取一段明文看是否含锚定
    seg = data[pos:pos+6000]
    # 找可读的 computeGeometry / ny=
    txt = seg.replace(b"\x00", b" ")
    for kw in [b"ny = startY", b"ny=startY", b"computeGeometry", b"nh = startOH - dy", b"nh = startOH+dy"]:
        print(kw, "->", kw in txt)
    # 打印含 startY 的行片段
    for line in txt.split(b"\n"):
        if b"startY" in line or b"computeGeometry" in line or b"nh =" in line:
            print("  ", line[:160])

"""
探查 1407 exe 的 PYZ-00.pyz 内部结构，定位 public/css/style.css。
"""
import sys, struct, zlib, marshal
from PyInstaller.archive.readers import CArchiveReader

EXE = r"C:\Users\2721\Desktop\ugreen-NAS-SSH-Client.exe"
ar = CArchiveReader(EXE)

# 找 PYZ-00.pyz
if 'PYZ-00.pyz' not in ar.toc:
    print("NO PYZ-00.pyz"); sys.exit(1)
pyz_off, pyz_cl, pyz_ul, pyz_cf, pyz_tc = ar.toc['PYZ-00.pyz']
print(f"PYZ-00.pyz: type={pyz_tc} cmpr={pyz_cl} uncmpr={pyz_ul} offset=0x{pyz_off:x} cflag={pyz_cf}")

with open(EXE, 'rb') as f:
    f.seek(pyz_off)
    raw = f.read(pyz_cl)

print(f"Raw bytes: {len(raw)}, magic: {raw[:7]!r}")

# PYZ 格式: magic(7) + toc_pos(4)
if raw[:7] != b"MEI\014\013\012\013\016":
    print("BAD PYZ MAGIC")
    # 试一下 zlib 解压
    try:
        raw = zlib.decompress(raw)
        print(f"After zlib decompress: {len(raw)}, magic: {raw[:7]!r}")
    except Exception as ex:
        print(f"Not zlib: {ex}")
        sys.exit(1)

toc_pos = struct.unpack(">I", raw[7:11])[0]
print(f"PYZ toc_pos: {toc_pos}")
toc_data_raw = raw[toc_pos:]

# 试 marshal 直接
toc = None
try:
    toc = marshal.loads(toc_data_raw)
    print(f"marshal direct OK, type={type(toc).__name__}, count={len(toc)}")
except Exception as ex:
    print(f"marshal direct failed: {ex}")
    try:
        toc = marshal.loads(zlib.decompress(toc_data_raw))
        print(f"zlib + marshal OK, count={len(toc)}")
    except Exception as ex2:
        print(f"zlib + marshal failed: {ex2}")
        sys.exit(1)

# 找 public 资源
print("\n=== public 资源 ===")
public_keys = [k for k in toc if 'public' in str(k)]
for k in public_keys:
    v = toc[k]
    if isinstance(v, tuple):
        print(f"  {k!r:50s} pos={v[0]} len={v[1]} (uncmpr len={v[2] if len(v)>2 else '?'})")
    else:
        print(f"  {k!r:50s} type={type(v).__name__}")

# 找 public/css/style.css
key = 'public/css/style.css'
if key in toc:
    v = toc[key]
    pos, cl = v[0], v[1]
    print(f"\n=== {key} ===")
    print(f"PYZ internal offset: {pos}, length: {cl}")
    # PYZ 内部是 zlib 压缩的
    data = raw[pos:pos+cl]
    try:
        decomp = zlib.decompress(data)
        print(f"Decompressed: {len(decomp)} bytes")
        print(f"First 200 chars: {decomp[:200]!r}")
    except Exception as ex:
        print(f"decompress fail: {ex}")
        # 试试直接当 raw bytes 解释
        print(f"First 100 bytes: {data[:100]!r}")
else:
    print(f"\n{key} NOT IN PYZ TOC (key name might differ)")
    # 找相似的
    for k in public_keys:
        if 'css' in str(k) or 'style' in str(k):
            print(f"  similar: {k!r}")

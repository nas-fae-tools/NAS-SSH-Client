import struct, sys, traceback
from PyInstaller.archive.readers import CArchiveReader

ORIG = r"C:\Users\2721\Desktop\ugreen-NAS-SSH-Client.exe"
FIX  = r"C:\Users\2721\Desktop\workbuddy\ugreen-NAS-SSH-Client-1407fix-20260823-1748.exe"

def analyze(path, label):
    print(f"\n===== {label}: {path} =====")
    with open(path, 'rb') as f:
        data = f.read()
    print(f"file size = {len(data)}")
    cookie_off = len(data) - 88
    cookie = data[cookie_off:cookie_off+88]
    magic, archive_length, toc_offset, toc_length, pyvers, pylib_name = struct.unpack('!8sIIII64s', cookie)
    print(f"magic={magic!r} archive_length={archive_length} toc_offset=0x{toc_offset:x} toc_length={toc_length} pyvers={pyvers}")
    print(f"pylib_name={pylib_name.rstrip(b'\\0')!r}")
    try:
        ar = CArchiveReader(path)
        print(f"CArchiveReader OK, toc entries = {len(ar.toc)}")
        bad = 0
        for name in ar.toc:
            try:
                ar.extract(name)
            except Exception as e:
                bad += 1
                if bad <= 5:
                    print(f"  [EXTRACT FAIL] {name!r}: {e}")
        print(f"extract 测试: 失败 {bad} / {len(ar.toc)}")
    except Exception as e:
        print(f"CArchiveReader FAIL: {e}")
        traceback.print_exc()

analyze(ORIG, "ORIG 1407")
analyze(FIX, "REBUILD FIX")

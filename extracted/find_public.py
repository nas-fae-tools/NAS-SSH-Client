"""
列出 1407 exe 的 CArchive 全部条目，搜 public 资源。
"""
from PyInstaller.archive.readers import CArchiveReader

EXE = r"C:\Users\2721\Desktop\ugreen-NAS-SSH-Client.exe"
ar = CArchiveReader(EXE)

print("=== 所有 CArchive 条目中含 'public' 的 ===")
for name, t in ar.toc.items():
    if 'public' in name.lower():
        entry_offset, data_length, uncompressed_length, compression_flag, typecode = t
        print(f"  {name!r:50s}  type={typecode}  cmpr={data_length}  uncmpr={uncompressed_length}  offset=0x{entry_offset:x}")

import PyInstaller.archive.readers as r

EXE = r"C:\Users\2721\Desktop\workbuddy\ugreen-NAS-SSH-Client.exe"
arc = r.CArchiveReader(EXE)
if isinstance(arc.toc, dict):
    items = list(arc.toc.items())
else:
    items = [(t[0], t[1]) for t in arc.toc]
for name, meta in items:
    print(repr(name), meta[0] if len(meta) > 0 else '')

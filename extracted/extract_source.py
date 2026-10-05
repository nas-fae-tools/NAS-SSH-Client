import os
import PyInstaller.archive.readers as r

EXE = r"C:\Users\2721\Desktop\workbuddy\ugreen-NAS-SSH-Client.exe"
SRC = r"C:\Users\2721\WorkBuddy\2026-08-21-15-23-39\source"
os.makedirs(SRC, exist_ok=True)

arc = r.CArchiveReader(EXE)
print("toc entries:", len(arc.toc))

if isinstance(arc.toc, dict):
    items = list(arc.toc.items())
else:
    items = [(t[0], t[1]) for t in arc.toc]

wanted = []
for name, meta in items:
    if name == 'main' or name.startswith('public/'):
        wanted.append(name)

print("wanted count:", len(wanted))
for name in sorted(wanted):
    rel = name.replace('\\', '/')
    outp = os.path.join(SRC, rel)
    os.makedirs(os.path.dirname(outp), exist_ok=True)
    try:
        data = arc.extract(name)
        with open(outp, 'wb') as f:
            f.write(data)
        print("OK", name, len(data))
    except Exception as e:
        print("FAIL", name, repr(e))

import os
import io
import PyInstaller.archive.readers as r

EXE = r"C:\Users\2721\Desktop\workbuddy\ugreen-NAS-SSH-Client.exe"
SRC = r"C:\Users\2721\WorkBuddy\2026-08-21-15-23-39\source"
os.makedirs(SRC, exist_ok=True)

arc = r.CArchiveReader(EXE)

# Find _internal entry
internal_name = None
for name in (list(arc.toc.keys()) if isinstance(arc.toc, dict) else [t[0] for t in arc.toc]):
    if name in ('_internal', 'pyi-contents-directory _internal'):
        internal_name = name
        break
print("internal_name:", internal_name)

# extract _internal bytes
internal_bytes = arc.extract(internal_name)
print("internal bytes len:", len(internal_bytes))

# Now open as nested CArchive
arc2 = r.CArchiveReader(io.BytesIO(internal_bytes))
print("nested toc entries:", len(arc2.toc))

def save(arcobj, name):
    data = arcobj.extract(name)
    rel = name.replace('\\', '/')
    outp = os.path.join(SRC, rel)
    os.makedirs(os.path.dirname(outp), exist_ok=True)
    with open(outp, 'wb') as f:
        f.write(data)
    return len(data)

if isinstance(arc2.toc, dict):
    nested_items = list(arc2.toc.items())
else:
    nested_items = [(t[0], t[1]) for t in arc2.toc]

count = 0
for name, meta in nested_items:
    if name == 'main' or name.startswith('public/') or name.startswith('public\\'):
        try:
            n = save(arc2, name)
            print("OK", name, n)
            count += 1
        except Exception as e:
            print("FAIL", name, repr(e))
print("extracted public+main:", count)

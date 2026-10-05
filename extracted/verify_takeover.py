import sys, re
sys.path.insert(0, r"C:/Users/2721/.workbuddy/binaries/python/envs/build611/Lib/site-packages")
from PyInstaller.archive.readers import CArchiveReader

base = r"C:/Users/2721/Desktop/workbuddy/NAS-SSH-Client-dev-kit/base/ugreen-NAS-SSH-Client-v1.34.exe"
ar = CArchiveReader(base)
names = list(ar.toc.keys())
print("TOC entries:", len(names))
print("has PYZ:", "PYZ-00.pyz" in names)
print("has app.js:", any(n.endswith("app.js") for n in names))
pyz = ar.extract("PYZ-00.pyz")
print("PYZ magic:", pyz[:4], "len:", len(pyz))
data = open(base, "rb").read()
m = re.findall(rb"1\.3[0-9]\.2026\.[0-9]{4}-[0-9]{4}", data)
print("version strings found:", sorted(set(x.decode() for x in m)))

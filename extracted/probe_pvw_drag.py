import sys
sys.path.insert(0, r"C:/Users/2721/.workbuddy/binaries/python/envs/build611/Lib/site-packages")
from PyInstaller.archive.readers import CArchiveReader, ZlibArchiveReader
base = r"C:/Users/2721/Desktop/workbuddy/NAS-SSH-Client-dev-kit/base/ugreen-NAS-SSH-Client-v1.34.exe"
ar = CArchiveReader(base)
names = [n for n in ar.toc if "webview" in n.lower() and n.endswith(".js")]
print("js entries:", names)
# check pywebview version in PYZ
import tempfile, os
pyz_data = ar.extract("PYZ-00.pyz")
tmp = os.path.join(tempfile.gettempdir(), "probe_pyz_v134.pyz")
open(tmp, "wb").write(pyz_data)
pyz = ZlibArchiveReader(tmp)
mods = [n for n in pyz.toc if n.startswith("webview") or n.startswith("pywebview")]
print("pyz webview modules:", mods[:20])
# version
import marshal
for cand in ["webview", "webview._version", "webview.__version__"]:
    if cand in pyz.toc:
        code = pyz.extract(cand)
        s = repr(code.co_consts)
        if "version" in s.lower():
            print(cand, "=> consts snippet:", s[:300])

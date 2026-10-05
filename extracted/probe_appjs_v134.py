import sys
sys.path.insert(0, r"C:/Users/2721/.workbuddy/binaries/python/envs/build611/Lib/site-packages")
from PyInstaller.archive.readers import CArchiveReader
base = r"C:/Users/2721/Desktop/workbuddy/NAS-SSH-Client-dev-kit/base/ugreen-NAS-SSH-Client-v1.34.exe"
ar = CArchiveReader(base)
js = ar.extract(r"public\js\app.js").decode("utf-8")
i = js.find("function computeGeometry")
print(js[i:i+1400] if i >= 0 else "computeGeometry NOT FOUND")
print("----")
print("has start_drag:", "start_drag" in js)

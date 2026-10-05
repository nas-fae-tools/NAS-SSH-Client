import sys
sys.path.insert(0, r"C:/Users/2721/.workbuddy/binaries/python/envs/build611/Lib/site-packages")
from PyInstaller.archive.readers import CArchiveReader
ar = CArchiveReader(r"C:/Users/2721/Desktop/workbuddy/ugreen-NAS-SSH-Client.exe")
print([n for n in ar.toc if n.startswith("public")][:15])

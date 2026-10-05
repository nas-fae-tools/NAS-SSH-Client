import sys, types
sys.path.insert(0, r"C:/Users/2721/.workbuddy/binaries/python/envs/build611/Lib/site-packages")
from PyInstaller.archive.readers import CArchiveReader, ZlibArchiveReader
import tempfile, os, marshal

ar = CArchiveReader(r"C:/Users/2721/Desktop/workbuddy/ugreen-NAS-SSH-Client.exe")
pyz_data = ar.extract("PYZ-00.pyz")
tmp = os.path.join(tempfile.gettempdir(), "probe_main.pyz")
open(tmp, "wb").write(pyz_data)
pyz = ZlibArchiveReader(tmp)
main_code = pyz.extract("main")

def all_co_names(code, found=None):
    if found is None: found = set()
    found.add(code.co_name)
    for c in code.co_consts:
        if isinstance(c, types.CodeType): all_co_names(c, found)
    return found

# 找 WindowApi 类
def find_class(code, name, path=""):
    for c in code.co_consts:
        if isinstance(c, types.CodeType):
            if c.co_name == name:
                return c, path + "/" + c.co_name
            r, p = find_class(c, name, path + "/" + c.co_name)
            if r: return r, p
    return None, None

cls, p = find_class(main_code, "WindowApi")
print("WindowApi 位置:", p)
print("WindowApi 方法:", sorted(all_co_names(cls)))

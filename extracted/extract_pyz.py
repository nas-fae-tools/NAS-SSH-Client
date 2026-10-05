import os
from PyInstaller.archive.readers import CArchiveReader
from PyInstaller.archive.readers import ZlibArchiveReader  # PYZ

p = r"C:\Users\2721\Desktop\ugreen-NAS-SSH-Client.exe"
out = r"C:\Users\2721\WorkBuddy\2026-08-21-15-23-39\extracted\1407_pyz"
os.makedirs(out, exist_ok=True)

ar = CArchiveReader(p)
# 找 main 条目 (PYZ)
for name in ar.toc:
    if name == "main":
        data = ar.extract(name)
        with open(os.path.join(out, "main_pyz"), "wb") as f:
            f.write(data)
        print("extracted main PYZ size:", len(data))
        break

# 解 PYZ 找 main.pyc
try:
    pyz = ZlibArchiveReader(os.path.join(out, "main_pyz"))
    toc = pyz.toc
    print("PYZ entries:", len(toc))
    names = list(toc.keys())
    # 找 main 模块
    for k in names:
        if k == "main" or k.endswith("main"):
            d = pyz.extract(k)
            with open(os.path.join(out, "main_extracted.pyc"), "wb") as f:
                f.write(d)
            print("extracted main.pyc ->", k, len(d))
except Exception as e:
    print("PYZ parse err:", repr(e))
    # 打印部分 toc 名
    try:
        print([n for n in toc.keys()][:20])
    except Exception:
        pass

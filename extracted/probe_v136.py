import sys
sys.path.insert(0, r"C:/Users/2721/.workbuddy/binaries/python/envs/build611/Lib/site-packages")
from PyInstaller.archive.readers import CArchiveReader
ar = CArchiveReader(r"C:/Users/2721/Desktop/workbuddy/ugreen-NAS-SSH-Client.exe")
html = ar.extract(r"public\index.html").decode("utf-8")
print("modal-head 行数:", html.count("modal-head"))
print("带 pywebview-drag-region 的 modal-head:", html.count("modal-head pywebview-drag-region"))
# 打印前两个 modal-head 上下文
for i, m in enumerate(__import__("re").finditer(r'<div class="modal-head[^"]*">', html)):
    print(f"  [{i}]", m.group(0))

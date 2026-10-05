from PyInstaller.archive.readers import CArchiveReader
import re

exe = r"C:\Users\2721\Desktop\workbuddy\ugreen-NAS-SSH-Client.exe"
ar = CArchiveReader(exe)
print("[VERIFY] CArchive entries =", len(ar.toc))

app_name = "public\\js\\app.js"
app = ar.extract(app_name).decode("utf-8")
print("[VERIFY] app.js 含 连接中 toast =", 'Status.toast("连接中"' in app)
print("[VERIFY] app.js 含 连接中文案 =", ("正在连接" in app) and ("c.host" in app))

data = open(exe, "rb").read()
txt = data.decode("utf-16-le", "ignore")
m = re.search(r"1\.\d{2}\.2026\.\d{3,4}-\d{4}", txt)
print("[VERIFY] 当前版本串 =", m.group(0) if m else "NONE")
print("[VERIFY] 残留 1.27 版本串 =", "1.27.2026" in txt)
print("[DONE]")

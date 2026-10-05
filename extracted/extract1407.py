import os
from PyInstaller.archive.readers import CArchiveReader

p = r"C:\Users\2721\Desktop\ugreen-NAS-SSH-Client.exe"
out = r"C:\Users\2721\WorkBuddy\2026-08-21-15-23-39\extracted\1407"
ar = CArchiveReader(p)
sep = "\\"
targets = [
    "public" + sep + "css" + sep + "style.css",
    "public" + sep + "index.html",
    "public" + sep + "js" + sep + "app.js",
    "public" + sep + "js" + sep + "device.js",
    "public" + sep + "js" + sep + "sftp.js",
    "public" + sep + "js" + sep + "status.js",
    "public" + sep + "js" + sep + "terminal.js",
    "public" + sep + "js" + sep + "tool.js",
]
for name in targets:
    try:
        data = ar.extract(name)
        dest = os.path.join(out, name.replace(sep, "/"))
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        with open(dest, "wb") as f:
            f.write(data)
        print("OK", name, len(data))
    except Exception as e:
        print("FAIL", name, repr(e))

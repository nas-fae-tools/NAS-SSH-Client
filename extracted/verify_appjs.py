import os
from PyInstaller.archive.readers import CArchiveReader

exe = r"C:\Users\2721\Desktop\workbuddy\ugreen-NAS-SSH-Client.exe"
ar = CArchiveReader(exe)
name = "public/js/app.js"
raw = ar.extract(name).decode("utf-8", "replace")
print("app.js length:", len(raw))
# 找 computeGeometry 函数区域
idx = raw.find("function computeGeometry")
print("computeGeometry at", idx)
print("---- snippet ----")
print(raw[idx:idx+700])
print("---- checks ----")
print("ny = startY present:", "ny = startY" in raw or "ny=startY" in raw)
print("has 'nh = startOH - dy':", "nh = startOH - dy" in raw)
print("has 'nh = startOH + dy':", "nh = startOH + dy" in raw)
print("has SWP / resize_from_edge front call:", "resize_from_edge" in raw)

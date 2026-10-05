import datetime
from PyInstaller.archive.readers import CArchiveReader

DST = r"C:\Users\2721\Desktop\workbuddy\ugreen-NAS-SSH-Client.exe"
ar = CArchiveReader(DST)
app = ar.extract("public\\js\\app.js").decode("utf-8")
css = ar.extract("public\\css\\style.css").decode("utf-8")
print("initModalDrag present:", "initModalDrag" in app)
print("modal-head cursor:move present:", ".modal-head" in css and "cursor: move" in css)
idx = css.find(".modal-head")
print("modal-head line:", css[idx:idx+130].replace("\n", " "))
print("residual app-region near modal-head:", "-webkit-app-region: drag" in css[idx:idx+170])

# 版本 patch
t = datetime.datetime.now()
build = "%02d%02d" % (t.hour, t.minute)
old_ver = "1.20.2026.825-1702"
new_ver = "1.21.2026.825-" + build
assert len(new_ver) == len(old_ver), (len(new_ver), len(old_ver))
data = open(DST, "rb").read()
old_b = old_ver.encode("utf-16-le")
new_b = new_ver.encode("utf-16-le")
cnt = data.count(old_b)
assert cnt >= 1, "未找到旧版本串"
data2 = data.replace(old_b, new_b)
assert len(data2) == len(data), "替换后长度变化"
open(DST, "wb").write(data2)
print("VERSION patched %s -> %s (x%d)" % (old_ver, new_ver, cnt))
chk = open(DST, "rb").read().decode("utf-16-le", "ignore")
print("new version in exe:", new_ver in chk, "| old still present:", old_ver in chk)

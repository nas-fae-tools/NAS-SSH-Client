# -*- coding: utf-8 -*-
"""v1.82 部署：杀旧进程 -> backup 归档 -> os.replace 换名 -> 工具目录版本归档(8上限) -> 启动"""
import os, shutil, subprocess, time, glob, re

BASE = r"C:\Users\2721\Desktop\workbuddy"
OFFICIAL = os.path.join(BASE, "ugreen-NAS-SSH-Client.exe")
NEW = os.path.join(BASE, "ugreen-NAS-SSH-Client.v1.82.new.exe")
BACKUP_DIR = os.path.join(BASE, "backup")
ARCHIVE_DIR = r"C:\Users\2721\Desktop\工具\ssh-client\ugreen-NAS-SSH-Client"
ARCHIVE_NAME = "ugreen-NAS-SSH-Client-v1.82.exe"
MAX_KEEP = 8

# 1. 杀旧进程（全量 tasklist + grep，GBK 解码）
out = subprocess.run(["tasklist", "/FO", "CSV"], capture_output=True).stdout.decode("gbk", "replace")
killed = []
for line in out.splitlines():
    if "ugreen-NAS-SSH-Client" in line:
        pid = line.split('","')[1].strip('"')
        r = subprocess.run(["taskkill", "/F", "/PID", pid], capture_output=True)
        killed.append((pid, r.returncode))
print("[KILL]", killed)
time.sleep(2)

# 2. backup 归档上一版（带时间戳）
os.makedirs(BACKUP_DIR, exist_ok=True)
prev_md5 = subprocess.run(["certutil", "-hashfile", OFFICIAL, "MD5"], capture_output=True).stdout.decode("gbk", "replace").splitlines()[1].strip()
print("[PREV-MD5]", prev_md5)
stamp = time.strftime("%Y%m%d-%H%M%S")
bak = os.path.join(BACKUP_DIR, f"ugreen-NAS-SSH-Client-{stamp}.exe")
shutil.copy2(OFFICIAL, bak)
print("[BACKUP]", bak, os.path.getsize(bak))

# 3. 覆盖式换名
os.replace(NEW, OFFICIAL)
print("[REPLACE] ->", OFFICIAL, os.path.getsize(OFFICIAL))

# 4. 工具目录版本归档 + 8 上限清理
os.makedirs(ARCHIVE_DIR, exist_ok=True)
shutil.copy2(OFFICIAL, os.path.join(ARCHIVE_DIR, ARCHIVE_NAME))
print("[ARCHIVE]", ARCHIVE_NAME)
arch = sorted(glob.glob(os.path.join(ARCHIVE_DIR, "ugreen-NAS-SSH-Client-v*.exe")),
              key=lambda p: [int(x) for x in re.findall(r"\d+", os.path.basename(p))])
while len(arch) > MAX_KEEP:
    old = arch.pop(0)
    os.remove(old)
    print("[PRUNE]", os.path.basename(old))

# 5. 启动新版本
subprocess.Popen([OFFICIAL], cwd=BASE)
print("[START] launched, waiting 12s ...")
time.sleep(12)

out2 = subprocess.run(["tasklist", "/FO", "CSV"], capture_output=True).stdout.decode("gbk", "replace")
alive = [l for l in out2.splitlines() if "ugreen-NAS-SSH-Client" in l]
print("[LIVENESS] processes:", len(alive))
for l in alive:
    print("   ", l.split('","')[0].strip('"'), "PID", l.split('","')[1].strip('"'))
print("[DONE]")

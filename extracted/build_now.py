import os, sys, subprocess

SRC = r"C:\Users\2721\WorkBuddy\2026-08-21-15-23-39\source"
PYINST = r"C:\Users\2721\.workbuddy\binaries\python\envs\build611\Scripts\pyinstaller.exe"
SPEC = os.path.join(SRC, "ugreen-NAS-SSH-Client.spec")

# 清理旧产物（用 python 删，避免 bash 路径问题）
for d in ("build", "dist"):
    dp = os.path.join(SRC, d)
    if os.path.isdir(dp):
        import shutil
        shutil.rmtree(dp, ignore_errors=True)

os.chdir(SRC)
cmd = [PYINST, SPEC, "--noconfirm"]
print("RUN:", " ".join(cmd))
r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
print("RC:", r.returncode)
print("STDOUT TAIL:")
print("\n".join(r.stdout.splitlines()[-25:]))
print("STDERR TAIL:")
print("\n".join(r.stderr.splitlines()[-15:]))

out = os.path.join(SRC, "dist", "ugreen-NAS-SSH-Client.exe")
print("OUTPUT EXISTS:", os.path.isfile(out), out)
if os.path.isfile(out):
    print("SIZE:", os.path.getsize(out))

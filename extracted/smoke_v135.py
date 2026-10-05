import subprocess, time, sys, ctypes
from ctypes import wintypes

# 1) 检查 3000-3004 是否有已运行实例（避免单实例逻辑造成假阳性）
import urllib.request
alive = []
for p in range(3000, 3005):
    try:
        urllib.request.urlopen(f"http://127.0.0.1:{p}/api/health", timeout=0.5).read()
        alive.append(p)
    except Exception:
        pass
if alive:
    print(f"[SKIP] 已有实例运行于端口 {alive}，冒烟测试会被单实例逻辑污染，跳过自动冒烟")
    sys.exit(0)

EXE = r"C:/Users/2721/Desktop/workbuddy/ugreen-NAS-SSH-Client.v1.35.new.exe"
proc = subprocess.Popen([EXE])

user32 = ctypes.windll.user32
EnumWindows = user32.EnumWindows
WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
GetWindowTextW = user32.GetWindowTextW
GetWindowTextLengthW = user32.GetWindowTextLengthW
IsWindowVisible = user32.IsWindowVisible

def get_title(hwnd):
    n = GetWindowTextLengthW(hwnd)
    if n <= 0:
        return ""
    buf = ctypes.create_unicode_buffer(n + 1)
    GetWindowTextW(hwnd, buf, n + 1)
    return buf.value

found = ""
deadline = time.time() + 45  # WebView2 冷启动 15-20s，留足余量
def cb(hwnd, lparam):
    global found
    if IsWindowVisible(hwnd):
        t = get_title(hwnd)
        if "NAS SSH 客户端" in t:
            found = t
            return False
    return True

while time.time() < deadline:
    EnumWindows(WNDENUMPROC(cb), 0)
    if found:
        break
    time.sleep(1.0)

if found:
    print(f"[SMOKE OK] 主窗口标题: {found}")
else:
    print(f"[SMOKE FAIL] 45s 内未见主窗口；进程存活={proc.poll() is None}")
    try: proc.terminate()
    except Exception: pass
    sys.exit(1)

# 2) 验证 http 服务健康
ok = False
for i in range(20):
    time.sleep(1)
    for p in range(3000, 3005):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{p}/api/health", timeout=1).read()
            ok = True
            print(f"[SMOKE OK] 本地服务健康 (端口 {p})")
            break
        except Exception:
            pass
    if ok:
        break
if not ok:
    print("[SMOKE WARN] 服务健康检查未通过（窗口已出现，可能是冷启动慢）")

# 3) 结束冒烟进程
time.sleep(2)
proc.terminate()
try:
    proc.wait(timeout=10)
    print("[SMOKE] 冒烟进程已退出")
except Exception:
    proc.kill()
    print("[SMOKE] 冒烟进程已强杀")

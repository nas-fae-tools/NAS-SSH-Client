"""验证注入输入能否驱动 WebView2 内的 JS：点击标题栏「最小化」按钮，看窗口是否最小化。"""
import subprocess, time, sys, ctypes
from ctypes import wintypes

EXE = sys.argv[1]
TAG = sys.argv[2] if len(sys.argv) > 2 else "click"

user32 = ctypes.windll.user32
user32.SetProcessDPIAware()
LEFTDOWN, LEFTUP = 0x0002, 0x0004
WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

def find_hwnd(timeout=45):
    hwnd = None
    def cb(h, _):
        nonlocal hwnd
        n = user32.GetWindowTextLengthW(h)
        if user32.IsWindowVisible(h) and n > 0:
            buf = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(h, buf, n + 1)
            if "NAS SSH 客户端" in buf.value:
                hwnd = h; return False
        return True
    deadline = time.time() + timeout
    while time.time() < deadline:
        user32.EnumWindows(WNDENUMPROC(cb), 0)
        if hwnd: return hwnd
        time.sleep(0.5)
    return None

def click(x, y):
    user32.SetCursorPos(x, y)
    time.sleep(0.15)
    user32.mouse_event(LEFTDOWN, 0, 0, 0, 0)
    time.sleep(0.05)
    user32.mouse_event(LEFTUP, 0, 0, 0, 0)

proc = subprocess.Popen([EXE])
hwnd = find_hwnd()
assert hwnd
time.sleep(2.0)
r = wintypes.RECT()
user32.GetWindowRect(hwnd, ctypes.byref(r))
w = r.right - r.left
# 最小化按钮：标题栏右侧三个按钮的第一个，大约在 right-120
bx, by = r.right - 110, r.top + 18
print(f"[{TAG}] 点击最小化按钮 @({bx},{by})")
click(bx, by)
time.sleep(1.5)
iconic = bool(user32.IsIconic(hwnd))
print(f"[{TAG}] 窗口已最小化: {iconic}")
if iconic:
    user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    time.sleep(1)
proc.terminate()
try: proc.wait(timeout=10)
except Exception: proc.kill()
sys.exit(0 if iconic else 1)

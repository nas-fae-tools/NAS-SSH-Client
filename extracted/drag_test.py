"""自动化窗口拖动测试：模拟鼠标在标题栏按下→移动→松开，检查窗口位置变化。
用法：python drag_test.py <exe路径> [标签]
"""
import subprocess, time, sys, ctypes
from ctypes import wintypes

EXE = sys.argv[1]
TAG = sys.argv[2] if len(sys.argv) > 2 else EXE.split("\\")[-1]

user32 = ctypes.windll.user32
user32.SetProcessDPIAware()
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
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
                hwnd = h
                return False
        return True
    deadline = time.time() + timeout
    while time.time() < deadline:
        user32.EnumWindows(WNDENUMPROC(cb), 0)
        if hwnd: return hwnd
        time.sleep(0.5)
    return None

def rect_of(hwnd):
    r = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(r))
    return r

proc = subprocess.Popen([EXE])
hwnd = find_hwnd()
assert hwnd, f"[{TAG}] 窗口未出现"
time.sleep(1.5)  # 等 WebView 完全就绪

r0 = rect_of(hwnd)
cx, cy = r0.left + (r0.right - r0.left) // 2, r0.top + 18  # 标题栏中间
user32.SetCursorPos(cx, cy)
time.sleep(0.3)
user32.mouse_event(MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
time.sleep(0.15)
for i in range(1, 13):  # 分步移动 12 步（+120,+60）
    user32.SetCursorPos(cx + i * 10, cy + i * 5)
    time.sleep(0.04)
time.sleep(0.25)
user32.mouse_event(MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
time.sleep(0.4)

r1 = rect_of(hwnd)
moved = (r1.left != r0.left) or (r1.top != r0.top)
dx, dy = r1.left - r0.left, r1.top - r0.top
result = "拖动OK" if moved else "拖动失效"
print(f"[{TAG}] {result}  位置变化: ({r0.left},{r0.top}) -> ({r1.left},{r1.top})  d=({dx},{dy})")

proc.terminate()
try:
    proc.wait(timeout=10)
except Exception:
    proc.kill()
time.sleep(2)  # 等端口释放，避免单实例逻辑干扰下一个版本
sys.exit(0 if moved else 1)

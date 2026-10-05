"""诊断版拖动测试：验证模拟输入真实性 + 多位置尝试。"""
import subprocess, time, sys, ctypes
from ctypes import wintypes

EXE = sys.argv[1]
TAG = sys.argv[2] if len(sys.argv) > 2 else "diag"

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
                hwnd = h; return False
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

def cur_pos():
    pt = wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(pt))
    return pt.x, pt.y

def btn_down():
    return bool(user32.GetAsyncKeyState(0x01) & 0x8000)

proc = subprocess.Popen([EXE])
hwnd = find_hwnd()
assert hwnd, "窗口未出现"
time.sleep(2.0)

r0 = rect_of(hwnd)
w = r0.right - r0.left
print(f"[{TAG}] 窗口 rect=({r0.left},{r0.top},{w}x{r0.bottom-r0.top})")

# 位置1：标题栏左部（标题文字区）
positions = [
    (r0.left + 150, r0.top + 18, "标题文字区"),
    (r0.left + w // 2, r0.top + 18, "标题栏中部"),
    (r0.left + 60, r0.top + 20, "logo 区"),
]

for cx, cy, label in positions:
    user32.SetCursorPos(cx, cy)
    time.sleep(0.25)
    gx, gy = cur_pos()
    user32.mouse_event(MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
    time.sleep(0.1)
    down = btn_down()
    moved_during = []
    for i in range(1, 13):
        user32.SetCursorPos(cx + i * 8, cy + i * 4)
        time.sleep(0.04)
        if i % 4 == 0:
            rr = rect_of(hwnd)
            moved_during.append((rr.left, rr.top))
    time.sleep(0.3)
    user32.mouse_event(MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
    time.sleep(0.4)
    r1 = rect_of(hwnd)
    dx, dy = r1.left - r0.left, r1.top - r0.top
    ok = dx != 0 or dy != 0
    print(f"[{TAG}] {label}: cursor设置=({gx},{gy}) 按下生效={down} 位移=({dx},{dy}) "
          f"{'✓拖动' if ok else '✗没动'} 过程位置={moved_during[-1] if moved_during else '-'}")
    if ok:
        break
    # 拖回原点避免影响下轮（其实没动就不用）

proc.terminate()
try: proc.wait(timeout=10)
except Exception: proc.kill()
time.sleep(2)
sys.exit(0)

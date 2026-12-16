"""Native Windows transitions for a client-drawn title bar.

Windows owns minimize/maximize animation and normal placement. The non-client
calculation keeps the HTML title bar, and GETMINMAXINFO protects the taskbar on
the monitor containing this HWND (including negative desktop coordinates).
"""
import ctypes
from ctypes import wintypes as w
import os


WM_SIZE, WM_GETMINMAXINFO = 0x0005, 0x0024
WM_WINDOWPOSCHANGED = 0x0047
WM_DPICHANGED = 0x02E0
WM_NCCALCSIZE, WM_NCACTIVATE, WM_SYSCOMMAND = 0x0083, 0x0086, 0x0112
SC_MINIMIZE, SC_MAXIMIZE, SC_RESTORE = 0xF020, 0xF030, 0xF120
WS_OVERLAPPEDWINDOW = 0x00CF0000
GWL_STYLE, GWL_WNDPROC = -16, -4
SW_RESTORE, SW_MAXIMIZE, SW_MINIMIZE = 9, 3, 6
RESIZE_HIT = {'w': 10, 'e': 11, 'n': 12, 'nw': 13, 'ne': 14,
              's': 15, 'sw': 16, 'se': 17}


def enable_monitor_dpi():
    """Render the WebView at the screen's physical resolution on supported Windows."""
    try:
        setter = ctypes.WinDLL('user32', use_last_error=True).SetProcessDpiAwarenessContext
        setter.argtypes = [ctypes.c_void_p]
        setter.restype = w.BOOL
        return bool(setter(ctypes.c_void_p(-4)))  # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2
    except (AttributeError, OSError):
        # Older Windows builds retain the host's normal DPI handling.
        return False


class MinMaxInfo(ctypes.Structure):
    _fields_ = [(name, w.POINT) for name in
                ('reserved', 'max_size', 'max_position', 'min_track', 'max_track')]


class MonitorInfo(ctypes.Structure):
    _fields_ = [('size', w.DWORD), ('monitor', w.RECT), ('work', w.RECT), ('flags', w.DWORD)]


# A live WndProc must never be garbage-collected, even if later initialization
# fails. Keep each installed callback until process exit, including old HWNDs.
_installed = []


class NativeChrome:
    def __init__(self, hwnd, post, on_state, on_action, log, *, form=None):
        self.hwnd, self.post = int(hwnd), post
        self.form = form
        self.layout_suspended = False
        self.on_state, self.on_action, self.log = on_state, on_action, log
        self.enabled = False
        self.requested = None
        self.pending = 0
        self.resize_pending = False
        self.dpi_serial = 0
        self.state = None
        self.normal = None
        self.old_proc = None
        self.user = ctypes.WinDLL('user32', use_last_error=True)
        signatures = {
            'IsWindow': ([w.HWND], w.BOOL), 'IsIconic': ([w.HWND], w.BOOL),
            'IsZoomed': ([w.HWND], w.BOOL),
            'IsWindowEnabled': ([w.HWND], w.BOOL),
            'GetForegroundWindow': ([], w.HWND),
            'GetAsyncKeyState': ([ctypes.c_int], ctypes.c_short),
            'GetCursorPos': ([ctypes.POINTER(w.POINT)], w.BOOL),
            'ReleaseCapture': ([], w.BOOL),
            'SendMessageW': ([w.HWND, w.UINT, w.WPARAM, w.LPARAM], ctypes.c_ssize_t),
            'GetWindowThreadProcessId': ([w.HWND, ctypes.POINTER(w.DWORD)], w.DWORD),
            'GetWindowLongW': ([w.HWND, ctypes.c_int], w.LONG),
            'SetWindowLongW': ([w.HWND, ctypes.c_int, w.LONG], w.LONG),
            'GetSystemMetrics': ([ctypes.c_int], ctypes.c_int),
            'MonitorFromWindow': ([w.HWND, w.DWORD], w.HANDLE),
            'GetMonitorInfoW': ([w.HANDLE, ctypes.POINTER(MonitorInfo)], w.BOOL),
            'ShowWindow': ([w.HWND, ctypes.c_int], w.BOOL),
            'GetWindowRect': ([w.HWND, ctypes.POINTER(w.RECT)], w.BOOL),
            'SetWindowPos': ([w.HWND, w.HWND, ctypes.c_int, ctypes.c_int,
                              ctypes.c_int, ctypes.c_int, w.UINT], w.BOOL),
            'DefWindowProcW': ([w.HWND, w.UINT, w.WPARAM, w.LPARAM], ctypes.c_ssize_t),
            'CallWindowProcW': ([ctypes.c_void_p, w.HWND, w.UINT, w.WPARAM, w.LPARAM], ctypes.c_ssize_t),
        }
        for name, (args, result) in signatures.items():
            fn = getattr(self.user, name)
            fn.argtypes, fn.restype = args, result
        # A separate function object avoids changing SetWindowLongW's style
        # argument signature when it also serves as the 32-bit pointer setter.
        pointer_api = ctypes.WinDLL('user32', use_last_error=True)
        self.set_proc = getattr(pointer_api, 'SetWindowLongPtrW', pointer_api.SetWindowLongW)
        self.set_proc.argtypes = [w.HWND, ctypes.c_int, ctypes.c_void_p]
        self.set_proc.restype = ctypes.c_void_p
        try:
            self.user.GetDpiForWindow.argtypes = [w.HWND]
            self.user.GetDpiForWindow.restype = w.UINT
            self.user.GetSystemMetricsForDpi.argtypes = [ctypes.c_int, w.UINT]
            self.user.GetSystemMetricsForDpi.restype = ctypes.c_int
        except AttributeError:
            pass

    def valid(self):
        pid = w.DWORD()
        return bool(self.user.IsWindow(self.hwnd) and
                    self.user.GetWindowThreadProcessId(self.hwnd, ctypes.byref(pid)) and
                    pid.value == os.getpid())

    @property
    def maximized(self):
        if self.requested is not None:
            return self.requested
        if self.user.IsIconic(self.hwnd):
            return bool(self.state)
        return bool(self.user.IsZoomed(self.hwnd))

    def _limits(self, address):
        info = MonitorInfo()
        info.size = ctypes.sizeof(info)
        monitor = self.user.MonitorFromWindow(self.hwnd, 2)
        if not monitor or not self.user.GetMonitorInfoW(monitor, ctypes.byref(info)):
            return
        limits = ctypes.cast(address, ctypes.POINTER(MinMaxInfo)).contents
        limits.max_position.x = info.work.left - info.monitor.left
        limits.max_position.y = info.work.top - info.monitor.top
        limits.max_size.x = info.work.right - info.work.left
        limits.max_size.y = info.work.bottom - info.work.top
        # WinForms on this host keeps its 900x600 MinimumSize in physical
        # pixels. Scale the tracking floor without changing the form mid-drag.
        if self.form is not None and hasattr(self.user, 'GetDpiForWindow'):
            dpi = self.user.GetDpiForWindow(self.hwnd) or 96
            for axis, logical in [('x', 900), ('y', 600)]:
                floor = max(getattr(limits.min_track, axis), (logical * dpi + 48) // 96)
                setattr(limits.min_track, axis, min(floor, getattr(limits.max_size, axis)))

    def _sync(self):
        if not self.enabled or self.user.IsIconic(self.hwnd):
            return
        actual = bool(self.user.IsZoomed(self.hwnd))
        if not actual:
            rect = w.RECT()
            if self.user.GetWindowRect(self.hwnd, ctypes.byref(rect)):
                self.normal = {'x': rect.left, 'y': rect.top,
                               'w': rect.right-rect.left, 'h': rect.bottom-rect.top}
        if actual != self.state:
            self.state = actual
            self.on_state(actual)

    def _client_frame(self, address):
        if not self.user.IsZoomed(self.hwnd):
            return
        # Windows expands a maximized thick frame beyond the work area. Keep
        # that invisible resize border outside the HTML client, or the title
        # bar and bottom controls are clipped by eight pixels at 100% DPI.
        try:
            dpi = self.user.GetDpiForWindow(self.hwnd)
            metric = lambda index: self.user.GetSystemMetricsForDpi(index, dpi)
            x, y = metric(32) + metric(92), metric(33) + metric(92)
        except AttributeError:
            x = self.user.GetSystemMetrics(32) + self.user.GetSystemMetrics(92)
            y = self.user.GetSystemMetrics(33) + self.user.GetSystemMetrics(92)
        rect = ctypes.cast(address, ctypes.POINTER(w.RECT)).contents
        rect.left += x
        rect.right -= x
        rect.top += y
        rect.bottom -= y

    def _dpi_bounds(self, bounds, dpi, serial):
        # WinForms on .NET Framework can leave physical dimensions unchanged.
        # Apply the OS suggestion only if the host hasn't handled it already.
        if (serial != self.dpi_serial or not self.enabled or not self.valid() or self.user.IsIconic(self.hwnd) or
                self.user.IsZoomed(self.hwnd) or self.user.GetDpiForWindow(self.hwnd) != dpi):
            return
        left, top, width, height = bounds
        current = w.RECT()
        if width <= 0 or height <= 0 or not self.user.GetWindowRect(self.hwnd, ctypes.byref(current)):
            return
        info = MonitorInfo()
        info.size = ctypes.sizeof(info)
        monitor = self.user.MonitorFromWindow(self.hwnd, 2)
        if monitor and self.user.GetMonitorInfoW(monitor, ctypes.byref(info)):
            work = info.work
            width = min(width, work.right - work.left)
            height = min(height, work.bottom - work.top)
            left = min(max(left, work.left), work.right - width)
            top = min(max(top, work.top), work.bottom - height)
        if (current.right-current.left, current.bottom-current.top) == (width, height):
            return
        self.user.SetWindowPos(self.hwnd, 0, left, top, width, height, 0x0014)  # NOACTIVATE | NOZORDER

    def _wndproc(self, hwnd, message, wp, lp):
        try:
            if self.enabled:
                # WinForms docks WebView2 to the icon-sized client area before
                # WM_SIZE. Keep its bounds (including the scroll viewport) intact.
                # Forward the message so Windows still handles placement/state.
                if message == WM_WINDOWPOSCHANGED and self.form is not None:
                    if self.user.IsIconic(hwnd):
                        if not self.layout_suspended:
                            self.form.SuspendLayout()
                            self.layout_suspended = True
                    elif self.layout_suspended:
                        # The original handler can dispatch another position change.
                        self.layout_suspended = False
                        result = self.user.CallWindowProcW(self.old_proc, hwnd, message, wp, lp)
                        try:
                            self.form.ResumeLayout(True)
                        except Exception as exc:
                            self.log(f'窗口布局恢复失败：{exc!r}')
                        return result
                if message == WM_DPICHANGED and lp:
                    # The pointer is valid only for this message. Let WinForms and
                    # its WebView finish the DPI transition before resizing once.
                    rect = ctypes.cast(lp, ctypes.POINTER(w.RECT)).contents
                    bounds = rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top
                    dpi = wp & 0xffff
                    self.dpi_serial += 1
                    serial = self.dpi_serial
                    if not self.user.IsIconic(hwnd) and not self.user.IsZoomed(hwnd):
                        self.post(lambda: self._dpi_bounds(bounds, dpi, serial))
                if message == WM_NCCALCSIZE and wp:
                    if lp:
                        self._client_frame(lp)
                    return 0
                if message == WM_NCACTIVATE:
                    return self.user.DefWindowProcW(hwnd, message, wp, -1)
                if message == WM_GETMINMAXINFO:
                    result = self.user.CallWindowProcW(self.old_proc, hwnd, message, wp, lp)
                    if lp:
                        self._limits(lp)
                    return result
                if message == WM_SYSCOMMAND and (wp & 0xFFF0) in (SC_MINIMIZE, SC_MAXIMIZE, SC_RESTORE):
                    self.on_action()
                    # Let the OS run its transition and restore placement. Do not
                    # call the pywebview bridge or wait for JavaScript here.
                    return self.user.DefWindowProcW(hwnd, message, wp, lp)
                if message == 0x0231:  # WM_ENTERSIZEMOVE
                    self.on_action()
                if message in (WM_SIZE, 0x0003):  # WM_MOVE
                    self._sync()
        except Exception as exc:
            self.log(f'窗口消息处理失败：{exc!r}')
        return self.user.CallWindowProcW(self.old_proc, hwnd, message, wp, lp)

    def install(self):
        """Called only on the owning WinForms UI thread."""
        if not self.valid():
            raise RuntimeError('主窗口归属已变化')
        old_style = self.user.GetWindowLongW(self.hwnd, GWL_STYLE)
        original = w.RECT()
        if not self.user.GetWindowRect(self.hwnd, ctypes.byref(original)):
            raise ctypes.WinError(ctypes.get_last_error())
        self.callback = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, w.HWND, w.UINT, w.WPARAM, w.LPARAM)(self._wndproc)
        ctypes.set_last_error(0)
        self.old_proc = self.set_proc(self.hwnd, GWL_WNDPROC, self.callback)
        if not self.old_proc:
            raise ctypes.WinError(ctypes.get_last_error())
        _installed.append(self)
        try:
            self.enabled = True
            ctypes.set_last_error(0)
            result = self.user.SetWindowLongW(self.hwnd, GWL_STYLE, old_style | WS_OVERLAPPEDWINDOW)
            if not result and ctypes.get_last_error():
                raise ctypes.WinError(ctypes.get_last_error())
            if not self.user.SetWindowPos(self.hwnd, 0, original.left, original.top,
                                         original.right-original.left, original.bottom-original.top, 0x0034):
                raise ctypes.WinError(ctypes.get_last_error())
            self._sync()
        except Exception:
            self.user.SetWindowLongW(self.hwnd, GWL_STYLE, old_style)
            self.enabled = False
            self.user.SetWindowPos(self.hwnd, 0, original.left, original.top,
                                   original.right-original.left, original.bottom-original.top, 0x0034)
            raise

    def start_resize(self, direction):
        """Hand one mouse gesture to Windows on the owning UI thread.

        SendMessage enters the OS sizing loop until release, so it must never
        run on the HTTP/SSH event loop. Recheck the physical mouse button after
        queueing: a slow request must not resize after release or focus loss.
        """
        hit = RESIZE_HIT.get(direction)
        if not hit or not self.enabled or not self.valid() or self.resize_pending:
            return False
        self.resize_pending = True

        def begin():
            try:
                button = 0x02 if self.user.GetSystemMetrics(23) else 0x01
                def ready():
                    return (self.enabled and self.valid() and
                            self.user.IsWindowEnabled(self.hwnd) and
                            not self.user.IsIconic(self.hwnd) and
                            not self.user.IsZoomed(self.hwnd) and
                            self.user.GetForegroundWindow() == self.hwnd and
                            bool(self.user.GetAsyncKeyState(button) & 0x8000))
                if not ready():
                    self.log(f'系统边缘拉伸已取消（已松手或窗口状态变化）：{direction}')
                    return
                point = w.POINT()
                if not self.user.GetCursorPos(ctypes.byref(point)) or not ready():
                    return
                self.on_action()
                self.log(f'系统边缘拉伸开始：{direction}')
                position = (point.x & 0xffff) | ((point.y & 0xffff) << 16)
                self.user.ReleaseCapture()
                self.user.SendMessageW(self.hwnd, 0x00A1, hit, position)
                self.log(f'系统边缘拉伸结束：{direction}')
            except Exception as exc:
                self.log(f'系统边缘拉伸失败：{exc!r}')
            finally:
                self.resize_pending = False
        try:
            self.post(begin)
        except Exception as exc:
            self.resize_pending = False
            self.log(f'系统边缘拉伸不可用：{exc!r}')
            return False
        return True

    def show(self, command):
        """Queue state changes on the UI thread without blocking SSH or HTTP."""
        if not self.enabled or not self.valid():
            return False
        self.on_action()
        previous = self.requested
        if command in (SW_MAXIMIZE, SW_RESTORE):
            self.requested = command == SW_MAXIMIZE
        self.pending += 1

        def apply():
            try:
                if self.valid():
                    self.user.ShowWindow(self.hwnd, command)
                    self._sync()
            except Exception as exc:
                self.log(f'窗口切换失败：{exc!r}')
            finally:
                self.pending -= 1
                if not self.pending:
                    self.requested = None
        try:
            self.post(apply)
        except Exception:
            self.pending -= 1
            self.requested = previous
            raise
        return True

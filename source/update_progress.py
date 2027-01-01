"""Non-activating Win32 progress window for the committed update helper only.

No web server, browser, CLR or access to SSH state. The single writer is the
helper. Painting samples its latest phase; closing the window is not cancellation.
"""

from __future__ import annotations

import ctypes as c
from ctypes import wintypes as w
from contextlib import ExitStack
import math
from pathlib import Path
import threading
import time


# (active step, title, secondary text). Only a verified restore may say restored.
_TITLE = '正在升级 NAS SSH Client'
PHASES = {
    'prepare': (0, _TITLE, '正在退出旧版客户端'),
    'install': (1, _TITLE, '正在校验并替换客户端文件'),
    'launch': (2, _TITLE, '正在启动新版，请稍候'),
    'check': (2, _TITLE, '正在检查新版运行状态'),
    'success': (3, '升级完成', '新版客户端已启动'),
    'restoring': (2, '正在恢复旧版', '更新未完成，请稍候'),
    'restored': (2, '已恢复旧版', '请手动重新打开客户端'),
    'error': (-1, '升级未完成', '请查看更新日志，确认客户端状态'),
}
LIGHT = {'light', 'edge', 'porcelain', 'linen', 'mist', 'sage', 'mint', 'everforest', 'solarized'}


class Progress:
    def __init__(self, light, log):
        self.light, self.log = light, log
        self.phase = 'prepare'
        self.stop = threading.Event()
        self.worker = threading.Thread(target=self._run, name='update-progress', daemon=True)
        self.worker.start()

    def _run(self):
        try:
            with ExitStack() as resources:
                _window(self, resources)
        except Exception as exc:
            self.log(f'升级提示窗口不可用，继续更新：{exc}')

    def finish(self):
        # Called only after releasing the process handles and update lock.
        # Never wait indefinitely for a UI thread, even on a broken desktop.
        self.worker.join(0.95 if self.phase == 'success' else 5.5)
        self.stop.set()


def _window(progress, resources):
    user = c.WinDLL('user32', use_last_error=True)
    gdi = c.WinDLL('gdi32', use_last_error=True)
    plus = c.WinDLL('gdiplus', use_last_error=True)
    H, I, P, S = c.c_void_p, c.c_int, c.c_void_p, c.c_wchar_p

    def api(dll, name, result, *args):
        fn = getattr(dll, name)
        fn.argtypes, fn.restype = args, result
        return fn

    def owned(handle, cleanup):
        if not handle:
            raise c.WinError(c.get_last_error())
        resources.callback(cleanup, handle)
        return handle

    def gdip(name, *args):
        fn = api(plus, name, I, *args)

        def call(*values):
            status = fn(*values)
            if status:
                raise OSError(f'{name}: {status}')

        return call

    # Use the work area on the monitor where the user confirmed the update.
    if hasattr(user, 'SetThreadDpiAwarenessContext'):
        api(user, 'SetThreadDpiAwarenessContext', H, H)(-4)

    class MonitorInfo(c.Structure):
        _fields_ = [('size', w.DWORD), ('screen', w.RECT), ('work', w.RECT), ('flags', w.DWORD)]

    point, info = w.POINT(), MonitorInfo()
    info.size = c.sizeof(info)
    api(user, 'GetCursorPos', I, P)(c.byref(point))
    monitor = api(user, 'MonitorFromPoint', H, w.POINT, I)(point, 2)
    if not api(user, 'GetMonitorInfoW', I, H, P)(monitor, c.byref(info)):
        raise c.WinError(c.get_last_error())
    r = info.work
    create = api(user, 'CreateWindowExW', H, w.DWORD, S, S, w.DWORD, I, I, I, I, H, H, H, P)
    # Layered, mouse-transparent, no activation and no taskbar entry. The
    # per-pixel alpha includes the shadow: no binary region or colour key.
    hwnd = owned(
        create(
            0x080800A0,
            'STATIC',
            'NAS SSH Client · 升级',
            0x80000000,
            point.x,
            point.y,
            1,
            1,
            None,
            None,
            None,
            None,
        ),
        api(user, 'DestroyWindow', I, H),
    )
    dpi = api(user, 'GetDpiForWindow', w.UINT, H)(hwnd) if hasattr(user, 'GetDpiForWindow') else 96
    scale = min((dpi or 96) / 96, (r.right - r.left) / 480, (r.bottom - r.top) / 408)
    width, height = round(480 * scale), round(408 * scale)
    left, top = (r.left + r.right - width) // 2, (r.top + r.bottom - height) // 2
    move = api(user, 'SetWindowPos', I, H, H, I, I, I, I, w.UINT)
    move(hwnd, -1, left, top, width, height, 0x10)
    dc = owned(api(gdi, 'CreateCompatibleDC', H, H)(None), api(gdi, 'DeleteDC', I, H))
    select = api(gdi, 'SelectObject', H, H, H)
    bits = P()
    # Top-down 32-bit BI_RGB DIB. GDI+ and UpdateLayeredWindow share BGRA/PARGB.
    header = (w.DWORD * 10)(40, width, (-height) & 0xFFFFFFFF, 0x00200001)
    create_dib = api(gdi, 'CreateDIBSection', H, H, P, I, P, H, w.DWORD)
    dib = owned(create_dib(dc, header, 0, c.byref(bits), None, 0), api(gdi, 'DeleteObject', I, H))
    resources.callback(select, dc, select(dc, dib))
    update = api(user, 'UpdateLayeredWindow', I, H, H, P, P, H, P, w.DWORD, P, w.DWORD)
    origin, size, source = w.POINT(left, top), w.SIZE(width, height), w.POINT(0, 0)
    blend = (c.c_ubyte * 4)(0, 0, 255, 1)
    set_caption = api(user, 'SetWindowTextW', I, H, S)

    class Startup(c.Structure):
        _fields_ = [('version', w.UINT), ('debug', P), ('no_thread', I), ('no_codec', I)]

    token, image = H(), H()
    gdip('GdiplusStartup', P, P, P)(c.byref(token), c.byref(Startup(1, None, 0, 1)), None)
    resources.callback(api(plus, 'GdiplusShutdown', None, H), token)
    atlas = Path(__file__).resolve().parent / 'assets' / 'update-progress.png'
    gdip('GdipLoadImageFromFile', S, P)(str(atlas), c.byref(image))
    resources.callback(api(plus, 'GdipDisposeImage', I, H), image)
    # GDI+ may convert the full source bitmap on every high-quality resample.
    # Extract only the animated rows once, with pre-multiplied pixels.
    moving = H()
    gdip('GdipCloneBitmapAreaI', I, I, I, I, I, H, P)(0, 6240, 960, 208, 0xE200B, image, c.byref(moving))
    resources.callback(api(plus, 'GdipDisposeImage', I, H), moving)
    surface, graph = H(), H()
    gdip('GdipCreateBitmapFromScan0', I, I, I, I, P, P)(
        width, height, width * 4, 0xE200B, bits, c.byref(surface)
    )
    resources.callback(api(plus, 'GdipDisposeImage', I, H), surface)
    gdip('GdipGetImageGraphicsContext', H, P)(surface, c.byref(graph))
    resources.callback(api(plus, 'GdipDeleteGraphics', I, H), graph)
    gdip('GdipSetInterpolationMode', H, I)(graph, 7)  # high-quality bicubic
    gdip('GdipSetPixelOffsetMode', H, I)(graph, 4)  # align pixel centres
    clear = gdip('GdipGraphicsClear', H, w.DWORD)
    flush = gdip('GdipFlush', H, I)
    sprite = gdip('GdipDrawImageRectRect', H, H, *([c.c_float] * 8), I, P, P, P)

    def draw(x, y, dx, dy, sx, sy, sw, sh):
        atlas = image
        if sy >= 6240:
            atlas, sy = moving, sy - 6240
        sprite(
            graph,
            atlas,
            x * scale,
            y * scale,
            dx * scale,
            dy * scale,
            sx,
            sy,
            sw,
            sh,
            2,
            None,
            None,
            None,
        )

    # Only recompose the background, labels and stepper when the actual phase
    # changes. Each frame thereafter moves just the two plates and the pulse.
    cache = c.create_string_buffer(width * height * 4)

    def paint(phase, elapsed, animate, changed):
        stage = PHASES[phase][0]
        row = tuple(PHASES).index(phase)
        if changed:
            clear(graph, 0)
            draw(0, 0, 480, 408, 0, 816 * progress.light, 960, 816)
            draw(48, 185, 384, 144, 0, 1632 + 288 * (8 * progress.light + row), 768, 288)
            flush(graph, 1)
            c.memmove(cache, bits, len(cache))
        else:
            c.memmove(bits, cache, len(cache))
        wave = math.sin(elapsed * math.tau / 2.15) if animate else 0
        icon = 3 if row >= 5 else 2 if phase == 'success' else 1
        draw(177, 84 + wave * 3, 126, 72, 0, 6240, 224, 128)
        draw(177, 59 + wave * 6, 126, 72, 224 * icon, 6240, 224, 128)
        if 0 <= stage <= 2 and phase != 'restored':
            diameter = 30 + wave * 6
            draw(
                128 + 112 * stage - diameter / 2,
                278 - diameter / 2,
                diameter,
                diameter,
                (progress.light + 2 * (phase == 'restoring')) * 80,
                6368,
                80,
                80,
            )
        flush(graph, 1)

    motion = I(1)
    api(user, 'SystemParametersInfoW', I, w.UINT, w.UINT, P, w.UINT)(0x1042, 0, c.byref(motion), 0)
    peek = api(user, 'PeekMessageW', I, P, H, w.UINT, w.UINT, w.UINT)
    dispatch = api(user, 'DispatchMessageW', c.c_ssize_t, P)
    valid = api(user, 'IsWindow', I, H)
    msg = w.MSG()
    start = time.monotonic()
    shown, until, last = False, None, None
    while not progress.stop.is_set() and valid(hwnd):
        while peek(c.byref(msg), None, 0, 0, 1):
            if msg.message in (0x10, 0x12):  # WM_CLOSE/WM_QUIT: hide only the UI
                return
            dispatch(c.byref(msg))
        phase, now = progress.phase, time.monotonic()
        completed = phase in ('success', 'restored', 'error')
        if completed and until is None:
            until = now + (0.72 if phase == 'success' else 5.0)
        if until and now >= until:
            break
        if phase == last and not motion.value:
            progress.stop.wait(0.08)
            continue
        if motion.value:
            fade = min(1.0, (now - start + 0.03) / 0.20, (until - now) / 0.2 if until else 1.0)
            blend[2] = round(255 * fade * fade * (3 - 2 * fade))
        if phase != last or not completed:
            paint(phase, now - start, motion.value and not completed, phase != last)
        if phase != last:
            set_caption(hwnd, 'NAS SSH Client · ' + PHASES[phase][2])
        if not update(hwnd, None, c.byref(origin), c.byref(size), dc, c.byref(source), 0, blend, 2):
            raise c.WinError(c.get_last_error())
        if not shown:
            api(user, 'ShowWindow', I, H, I)(hwnd, 4)  # SW_SHOWNOACTIVATE
            shown = True
        if phase != last:
            progress.log('升级提示：' + PHASES[phase][2])
            last = phase
        progress.stop.wait(max(0.005, 1 / 30 - (time.monotonic() - now)) if motion.value else 0.10)

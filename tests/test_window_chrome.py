"""Native frame regression without starting a GUI or operating another HWND."""
import ctypes
from ctypes import wintypes as w
import gc
import importlib.util
import os
from pathlib import Path
import unittest
from unittest.mock import Mock, patch
import weakref

spec = importlib.util.spec_from_file_location('window_chrome', Path(__file__).resolve().parents[1] / 'source/window_chrome.py')
chrome = importlib.util.module_from_spec(spec)
spec.loader.exec_module(chrome)


class NativeChromeTests(unittest.TestCase):
    def setUp(self):
        self.user = Mock()
        self.user.IsWindow.return_value = True
        self.user.IsIconic.return_value = False
        self.user.IsZoomed.return_value = False
        self.user.SetWindowLongPtrW.return_value = 123456
        self.user.SetWindowLongW.return_value = 0x80000
        self.user.GetWindowLongW.return_value = 0x80000
        self.user.GetWindowThreadProcessId.side_effect = self.pid
        self.user.GetWindowRect.side_effect = self.rect
        self.user.MonitorFromWindow.return_value = 55
        self.user.GetMonitorInfoW.side_effect = self.monitor
        self.user.CallWindowProcW.return_value = 17
        self.user.DefWindowProcW.return_value = 29
        self.user.GetDpiForWindow.return_value = 144
        self.user.GetSystemMetricsForDpi.side_effect = lambda i, dpi: {32:6,33:6,92:6}[i]
        self.user.GetSystemMetrics.side_effect = lambda i: {23:0,32:4,33:4,92:4}[i]
        self.user.IsWindowEnabled.return_value = True
        self.user.GetForegroundWindow.return_value = 101
        self.user.GetAsyncKeyState.return_value = 0x8000
        self.user.GetCursorPos.side_effect = self.cursor
        self.work = (-1840, 40, 0, 1080)
        self.area = (-1920, 0, 0, 1080)
        self.posted = []
        with patch.object(ctypes, 'WinDLL', return_value=self.user, create=True):
            self.c = chrome.NativeChrome(101, self.posted.append, Mock(), Mock(), Mock())
        self.c.enabled = True
        self.c.old_proc = 123456

    @staticmethod
    def pid(hwnd, ptr):
        ctypes.cast(ptr, ctypes.POINTER(w.DWORD)).contents.value = os.getpid()
        return 21

    @staticmethod
    def rect(hwnd, ptr):
        r = ctypes.cast(ptr, ctypes.POINTER(w.RECT)).contents
        r.left, r.top, r.right, r.bottom = 100, 120, 1280, 880
        return True

    def monitor(self, handle, ptr):
        m = ctypes.cast(ptr, ctypes.POINTER(chrome.MonitorInfo)).contents
        for field, coords in [('monitor', self.area), ('work', self.work)]:
            r = getattr(m, field)
            r.left, r.top, r.right, r.bottom = coords
        return True

    @staticmethod
    def cursor(ptr):
        point = ctypes.cast(ptr, ctypes.POINTER(w.POINT)).contents
        point.x, point.y = -1240, -80
        return True

    def test_all_resize_directions_queue_once_without_blocking_request_thread(self):
        for direction, hit in chrome.RESIZE_HIT.items():
            with self.subTest(direction=direction):
                self.user.SendMessageW.reset_mock()
                self.assertTrue(self.c.start_resize(direction))
                self.assertFalse(self.c.start_resize(direction))
                self.user.SendMessageW.assert_not_called()
                self.posted.pop(0)()
                self.user.SendMessageW.assert_called_once_with(101, 0x00A1, hit,
                    (-1240 & 0xffff) | ((-80 & 0xffff) << 16))
                self.assertFalse(self.c.resize_pending)
        self.assertEqual(self.c.on_action.call_count, 8)

    def test_resize_rechecks_button_focus_and_window_after_queueing(self):
        changes = [('GetAsyncKeyState',0), ('GetForegroundWindow',202), ('IsWindow',False),
                   ('IsWindowEnabled',False), ('IsIconic',True), ('IsZoomed',True)]
        for name, value in changes:
            with self.subTest(name=name):
                self.assertTrue(self.c.start_resize('se'))
                fn = getattr(self.user,name); previous = fn.return_value; fn.return_value=value
                self.posted.pop(0)()
                fn.return_value=previous
                self.user.SendMessageW.assert_not_called()
                self.assertFalse(self.c.resize_pending)
        self.assertTrue(self.c.start_resize('nw'))
        self.c.enabled=False
        self.posted.pop(0)()
        self.user.SendMessageW.assert_not_called()

    def test_resize_honors_swapped_mouse_buttons_and_cancelled_cursor_query(self):
        self.user.GetSystemMetrics.side_effect = lambda i: 1 if i == 23 else 4
        self.assertTrue(self.c.start_resize('ne')); self.posted.pop(0)()
        self.user.GetAsyncKeyState.assert_called_with(0x02)
        self.user.SendMessageW.reset_mock()
        self.user.GetCursorPos.side_effect = None
        self.user.GetCursorPos.return_value = False
        self.assertTrue(self.c.start_resize('sw')); self.posted.pop(0)()
        self.user.SendMessageW.assert_not_called()

    def test_resize_invalid_direction_and_failed_queue_allow_fallback(self):
        self.assertFalse(self.c.start_resize('move'))
        self.assertFalse(self.c.start_resize(''))
        self.assertEqual(self.posted,[])
        self.c.post=Mock(side_effect=RuntimeError('closed'))
        self.assertFalse(self.c.start_resize('se'))
        self.assertFalse(self.c.resize_pending)

    def test_workarea_on_negative_monitor_with_top_and_left_taskbars(self):
        m = chrome.MinMaxInfo()
        m.min_track.x, m.min_track.y = 900, 600
        self.assertEqual(self.c._wndproc(101, chrome.WM_GETMINMAXINFO, 0, ctypes.addressof(m)), 17)
        self.assertEqual((m.max_position.x,m.max_position.y,m.max_size.x,m.max_size.y), (80,40,1840,1040))
        self.assertEqual((m.min_track.x,m.min_track.y), (900,600))

    def test_dpi_change_copies_rect_and_preserves_default_dispatch(self):
        r = w.RECT(-1800,100,-450,1000)
        self.assertEqual(self.c._wndproc(101,chrome.WM_DPICHANGED,144 | (144<<16),ctypes.addressof(r)),17)
        r.left = 0
        self.user.SetWindowPos.assert_not_called()
        self.posted.pop()()
        self.user.SetWindowPos.assert_called_once_with(101,0,-1800,100,1350,900,0x14)

    def test_dpi_stale_or_duplicate_resize_is_ignored(self):
        r = w.RECT(-1800,100,-450,1000)
        def queue():
            self.c._wndproc(101,chrome.WM_DPICHANGED,144,ctypes.addressof(r))
            return self.posted.pop()
        old = queue()
        new = queue()
        old()
        self.user.GetDpiForWindow.return_value = 96
        new()
        self.user.GetDpiForWindow.return_value = 144
        for api in ('IsIconic','IsZoomed','IsWindow'):
            fn = queue()
            method = getattr(self.user,api)
            method.return_value = api != 'IsWindow'
            fn()
            method.return_value = api == 'IsWindow'
        r = w.RECT(-1400,100,-220,860)
        queue()()
        self.user.SetWindowPos.assert_not_called()

    def test_dpi_minimum_and_clamp_to_workarea(self):
        self.c.form = Mock()
        m = chrome.MinMaxInfo()
        self.c._limits(ctypes.addressof(m))
        self.assertEqual((m.min_track.x,m.min_track.y),(1350,900))
        r = w.RECT(-2000,-100,90,1400)
        self.c._wndproc(101,chrome.WM_DPICHANGED,144,ctypes.addressof(r))
        self.posted.pop()()
        self.user.SetWindowPos.assert_called_once_with(101,0,-1840,40,1840,1040,0x14)

    def test_maximized_client_excludes_dpi_scaled_invisible_frame(self):
        self.user.IsZoomed.return_value = True
        r = w.RECT(-12,-12,1932,1044)
        self.c._wndproc(101, chrome.WM_NCCALCSIZE, 1, ctypes.addressof(r))
        self.assertEqual((r.left,r.top,r.right,r.bottom), (0,0,1920,1032))
        self.user.IsZoomed.return_value = False
        r = w.RECT(100,120,1280,880)
        self.c._wndproc(101, chrome.WM_NCCALCSIZE, 1, ctypes.addressof(r))
        self.assertEqual((r.left,r.top,r.right,r.bottom), (100,120,1280,880))

    def test_frame_metrics_fallback_for_older_windows(self):
        self.user.IsZoomed.return_value = True
        self.user.GetDpiForWindow.side_effect = AttributeError()
        r = w.RECT(-8,-8,1928,1040)
        self.c._client_frame(ctypes.addressof(r))
        self.assertEqual((r.left,r.top,r.right,r.bottom), (0,0,1920,1032))

    def test_system_commands_cancel_guard_and_use_os_transition(self):
        for command in (chrome.SC_MINIMIZE, chrome.SC_MAXIMIZE, chrome.SC_RESTORE):
            with self.subTest(command=command):
                self.assertEqual(self.c._wndproc(101,chrome.WM_SYSCOMMAND,command|2,0),29)
                self.user.DefWindowProcW.assert_called_with(101,chrome.WM_SYSCOMMAND,command|2,0)
        self.assertEqual(self.c.on_action.call_count,3)
        self.user.CallWindowProcW.assert_not_called()
        self.user.ShowWindow.assert_not_called()

    def test_queued_transitions_do_not_block_request_thread(self):
        self.c.show(chrome.SW_MAXIMIZE)
        self.assertTrue(self.c.maximized)
        self.c.show(chrome.SW_RESTORE)
        self.assertFalse(self.c.maximized)
        self.user.ShowWindow.assert_not_called()
        self.posted.pop(0)()
        self.assertFalse(self.c.maximized)
        self.assertEqual(self.c.pending,1)
        self.posted.pop(0)()
        self.assertEqual(self.c.pending,0)
        self.assertIsNone(self.c.requested)
        self.assertEqual([c.args[1] for c in self.user.ShowWindow.call_args_list], [3,9])

    def test_icon_sizing_keeps_webview_bounds_until_restored(self):
        # Model WinForms docking its child to each new client rectangle.
        calls = []
        self.c.form = Mock()
        self.c.form.SuspendLayout.side_effect = lambda: calls.append('hold')
        self.c.form.ResumeLayout.side_effect = lambda perform: calls.append(('resume', perform))
        def dispatch(old, hwnd, message, wp, lp):
            calls.append(lp)
            return 17
        self.user.CallWindowProcW.side_effect = dispatch
        for minimized, size in [(False, 'normal'), (True, 'icon'), (True, 'move'),
                                (False, 'restored'), (False, 'drag')]:
            self.user.IsIconic.return_value = minimized
            self.assertEqual(self.c._wndproc(101, chrome.WM_WINDOWPOSCHANGED, 0, size), 17)
        self.assertEqual(calls, ['normal', 'hold', 'icon', 'move', 'restored', ('resume', True), 'drag'])

    def test_minimize_does_not_overwrite_normal_placement_or_max_state(self):
        self.c._sync()
        saved = dict(self.c.normal)
        self.user.IsZoomed.return_value = True
        self.c._sync()
        self.user.IsIconic.return_value = True
        self.user.IsZoomed.return_value = False
        self.c._sync()
        self.assertEqual(self.c.normal, saved)
        self.assertTrue(self.c.maximized)
        self.assertEqual([c.args[0] for c in self.c.on_state.call_args_list], [False,True])

    def test_lost_hwnd_and_failed_post_never_leave_pending_state(self):
        self.user.IsWindow.return_value = False
        self.assertFalse(self.c.show(3))
        self.assertEqual(self.posted,[])
        self.user.IsWindow.return_value = True
        self.c.post = Mock(side_effect=RuntimeError('closed'))
        with self.assertRaises(RuntimeError): self.c.show(3)
        self.assertEqual(self.c.pending,0)
        self.assertIsNone(self.c.requested)

    def test_install_failure_retains_callback_and_forwards_messages(self):
        self.user.SetWindowPos.side_effect = [False, True]
        # user32 keeps a pointer, not a Python reference to the callback.
        refs=[]
        def install(hwnd, index, callback):
            refs.append(weakref.ref(callback)); return 123456
        self.user.SetWindowLongPtrW.side_effect=install
        native_type=getattr(ctypes,'WINFUNCTYPE',ctypes.CFUNCTYPE)
        with patch.object(ctypes,'WINFUNCTYPE',native_type,create=True), \
             patch.object(ctypes,'set_last_error',Mock(),create=True), \
             patch.object(ctypes,'get_last_error',return_value=5,create=True), \
             patch.object(ctypes,'WinError',return_value=OSError('test failure'),create=True):
            with self.assertRaises(OSError): self.c.install()
        self.assertFalse(self.c.enabled)
        self.user.SetWindowLongW.assert_called_with(101,chrome.GWL_STYLE,0x80000)
        self.assertEqual(self.c._wndproc(101,chrome.WM_NCCALCSIZE,1,0),17)
        self.user.SetWindowLongPtrW.reset_mock()
        del self.c
        gc.collect()
        self.assertIsNotNone(refs[0]())


if __name__ == '__main__':
    unittest.main()

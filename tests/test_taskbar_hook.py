"""任务栏钩子回归：仅执行 main.py 的真实 AST，不导入应用或调用原生 user32。"""
import ast
import ctypes
import ctypes.wintypes
import gc
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock
import weakref


MAIN = Path(__file__).resolve().parents[1] / 'source/main.py'
PID = 9876
TITLE = '测试主窗口'


def load_hook(user32, kernel32):
    tree = ast.parse(MAIN.read_text(encoding='utf-8'), filename=str(MAIN))
    main = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'main')
    names = {
        'GWL_WNDPROC', 'WM_SYSCOMMAND', 'SC_MINIMIZE', 'SC_RESTORE',
        'SC_MAXIMIZE', 'WS_MINIMIZEBOX', '_TASKBAR_WNDPROC_CB',
        '_TASKBAR_WNDPROC_BY_HWND',
    }
    setup = [n for n in ast.walk(main) if isinstance(n, ast.Assign)
             and any(isinstance(t, ast.Name) and t.id in names for t in n.targets)]
    # 只抽取初始化，不把安装函数内的赋值移动到外层。
    setup = [n for n in setup if n.col_offset == 12]
    assert len(setup) == len(names), '必须抽取真实的钩子常量和持有容器'
    hook = next(n for n in ast.walk(main) if isinstance(n, ast.FunctionDef)
                and n.name == '_install_taskbar_minimize_hook')
    factory = ast.parse('def factory():\n    pass\n').body[0]
    factory.body = setup + [hook] + ast.parse(
        'return _install_taskbar_minimize_hook, '
        'lambda: (_TASKBAR_WNDPROC_CB, _TASKBAR_WNDPROC_BY_HWND)'
    ).body
    helper = next(n for n in tree.body if isinstance(n, ast.FunctionDef)
                  and n.name == '_client_window_pid')
    fake_ctypes = SimpleNamespace(**vars(ctypes))
    fake_ctypes.windll = SimpleNamespace(user32=user32, kernel32=kernel32)
    refs = []

    def callback_type(*args):
        native_type = getattr(ctypes, 'WINFUNCTYPE', ctypes.CFUNCTYPE)(*args)

        def make_callback(function):
            cb = native_type(function)
            refs.append(weakref.ref(cb))
            return cb

        return make_callback

    fake_ctypes.WINFUNCTYPE = callback_type
    env = {
        'ctypes': fake_ctypes,
        'os': SimpleNamespace(getpid=lambda: PID),
        'WINDOW_TITLE': TITLE,
        '_get_main_hwnd': Mock(return_value=101),
        '_get_window_style': lambda hwnd: user32.GetWindowLongW(hwnd, -16),
        '_cancel_geometry_guard': Mock(),
        '_is_workarea_maximized': lambda: False,
        '_maximize_to_workarea': Mock(),
        '_restore_normal_geometry': Mock(),
        'SW_RESTORE': 9,
        'webview': SimpleNamespace(windows=[SimpleNamespace(minimize=Mock(), restore=Mock())]),
        'boot_log': Mock(),
    }
    module = ast.fix_missing_locations(ast.Module(body=[helper, factory], type_ignores=[]))
    exec(compile(module, str(MAIN), 'exec'), env)
    install, state = env['factory']()
    return install, state, env, refs


class FakeSetter:
    """模拟 Win32 仅保存函数地址；测试设施自身不能强引用 callback。"""
    def __init__(self, user32):
        self.user32 = user32
        self.calls = []
        self.result = 0x12345678
        self.error = 0
        self.exception = None

    def __call__(self, hwnd, index, cb):
        assert index == -4
        pointer = ctypes.cast(cb, ctypes.c_void_p).value
        self.calls.append((hwnd, index, pointer))
        if self.exception:
            raise self.exception
        self.user32.kernel32.last_error = self.error
        return self.result


class FakeKernel32:
    def __init__(self):
        self.last_error = 999  # 确认安装前确实清空了残留错误。
        self.SetLastError = Mock(side_effect=self._set_error)
        self.GetLastError = Mock(side_effect=lambda: self.last_error)

    def _set_error(self, error):
        self.last_error = error


class FakeUser32:
    def __init__(self, kernel32):
        self.kernel32 = kernel32
        self.windows = {101: PID, 202: PID}
        self.IsWindow = Mock(side_effect=lambda h: h in self.windows)
        self.GetAncestor = Mock(side_effect=lambda h, flag: h)
        self.GetWindowLongW = Mock(return_value=0)
        self.GetClassNameW = Mock(side_effect=lambda h, buf, count:
                                     self._text('WindowsForms10.Window.test', buf))
        self.GetWindowTextW = Mock(side_effect=lambda h, buf, count: self._text(TITLE, buf))
        self.GetWindowThreadProcessId = Mock(side_effect=self._get_pid)
        self.SetWindowLongW = Mock(return_value=1)
        self.SetWindowLongPtrW = FakeSetter(self)
        self.CallWindowProcW = Mock(return_value=73)
        self.ShowWindow = Mock()
        self.IsIconic = Mock(return_value=True)

    @staticmethod
    def _text(text, buffer):
        buffer.value = text
        return len(text)

    def _get_pid(self, hwnd, pointer):
        ctypes.cast(pointer, ctypes.POINTER(ctypes.wintypes.DWORD))[0] = self.windows[hwnd]
        return 123


class TaskbarHookTests(unittest.TestCase):
    def setUp(self):
        self.kernel = FakeKernel32()
        self.user = FakeUser32(self.kernel)
        self.setter = self.user.SetWindowLongPtrW
        self.install, self.state, self.env, self.refs = load_hook(self.user, self.kernel)

    def assert_not_installed(self):
        current, installed = self.state()
        self.assertIsNone(current)
        self.assertEqual(installed, {})
        self.assertFalse(any('已安装' in str(call) for call in self.env['boot_log'].call_args_list))

    def test_restore_from_iconic_preserves_maximized_geometry(self):
        self.env['_is_workarea_maximized'] = lambda: True
        order = []
        self.user.ShowWindow.side_effect = lambda h, cmd: order.append((h, cmd))
        self.env['_maximize_to_workarea'].side_effect = lambda: order.append('workarea')
        self.install()
        wndproc = self.state()[0]
        self.assertEqual(wndproc(101, 0x112, 0xF020, 0), 0)
        self.assertEqual(wndproc(101, 0x112, 0xF120, 0), 0)
        self.assertEqual(order, [(101, 6), (101, 9), 'workarea'])
        self.env['_cancel_geometry_guard'].assert_called_once_with()

    def test_native_move_cancels_previous_geometry_correction(self):
        self.install()
        wndproc = self.state()[0]
        self.assertEqual(wndproc(101, 0x0231, 0, 0), 73)
        self.env['_cancel_geometry_guard'].assert_called_once_with()

    def test_restore_works_after_titlebar_minimize_and_from_normal(self):
        self.install()
        wndproc = self.state()[0]
        self.assertEqual(wndproc(101, 0x112, 0xF120, 0), 0)
        self.user.ShowWindow.assert_called_once_with(101, 9)
        self.env['_maximize_to_workarea'].assert_not_called()
        self.env['_is_workarea_maximized'] = lambda: True
        self.user.IsIconic.return_value = False
        self.assertEqual(wndproc(101, 0x112, 0xF120, 0), 0)
        self.env['_restore_normal_geometry'].assert_called_once_with()

    def test_icon_update_queued_without_waiting_for_script_completion(self):
        import sys
        from unittest.mock import patch
        source = ast.parse(MAIN.read_text(encoding='utf-8'))
        notify = next(n for n in source.body if getattr(n, 'name', None) == '_notify_max_state')
        form = Mock(IsHandleCreated=True, IsDisposed=False)
        window = SimpleNamespace(native=form, evaluate_js=Mock(side_effect=AssertionError('synchronous bridge')))
        env = {'os': SimpleNamespace(name='nt'), 'webview': SimpleNamespace(windows=[window])}
        exec(compile(ast.Module(body=[notify], type_ignores=[]), str(MAIN), 'exec'), env)
        with patch.dict(sys.modules, {'System': SimpleNamespace(Action=lambda cb: cb)}):
            env['_notify_max_state'](True)
        form.browser.webview.ExecuteScriptAsync.assert_not_called()
        callback, = form.BeginInvoke.call_args.args
        callback()
        form.browser.webview.ExecuteScriptAsync.assert_called_once()
        window.evaluate_js.assert_not_called()
        self.assertFalse(form.browser.webview.ExecuteScriptAsync.return_value.mock_calls)

    def test_repeated_loaded_installs_same_hwnd_only_once(self):
        self.install()
        self.install('重复 loaded')
        self.assertEqual(len(self.setter.calls), 1)
        self.assertEqual(len(self.refs), 1)
        self.assertEqual(self.user.SetWindowLongW.call_count, 1)
        self.assertEqual(set(self.state()[1]), {101})

    def test_callback_is_strongly_retained_and_forwards_to_old_proc(self):
        self.install()
        gc.collect()
        self.assertIsNotNone(self.refs[0]())
        self.assertIs(self.state()[0], self.refs[0]())
        self.assertIs(self.state()[1][101], self.refs[0]())
        self.assertEqual(self.refs[0]()(101, 0x400, 2, 3), 73)
        self.user.CallWindowProcW.assert_called_once_with(self.setter.result, 101, 0x400, 2, 3)
        self.assertEqual(self.setter.restype, ctypes.c_void_p)

    def test_two_hwnds_keep_old_callback_alive(self):
        self.install()
        first_pointer = self.setter.calls[0][2]
        self.env['_get_main_hwnd'].return_value = 202
        del self.user.windows[101]
        self.install()
        gc.collect()
        self.assertEqual(len(self.setter.calls), 2)
        self.assertEqual(set(self.state()[1]), {101, 202})
        self.assertIsNotNone(self.refs[0]())
        self.assertEqual(ctypes.cast(self.refs[0](), ctypes.c_void_p).value, first_pointer)
        self.assertIs(self.state()[0], self.refs[1]())
        self.assertIsNot(self.refs[0](), self.refs[1]())

    def test_null_with_last_error_is_not_marked_and_can_retry(self):
        self.setter.result = None
        self.setter.error = 5
        self.install()
        self.assert_not_installed()
        self.kernel.SetLastError.assert_called_once_with(0)
        self.kernel.GetLastError.assert_called_once_with()
        self.setter.result = 0x12345678
        self.setter.error = 0
        self.install()
        self.assertEqual(len(self.setter.calls), 2)
        self.assertEqual(set(self.state()[1]), {101})

    def test_null_without_last_error_is_also_rejected(self):
        self.setter.result = 0
        self.install()
        self.assert_not_installed()
        self.kernel.SetLastError.assert_called_once_with(0)
        self.kernel.GetLastError.assert_called_once_with()
        self.assertEqual(self.kernel.last_error, 0)

    def test_setter_exception_is_not_marked(self):
        self.setter.exception = OSError('模拟安装失败')
        self.install()
        self.assert_not_installed()

    def test_failed_new_hwnd_does_not_replace_previous_callback(self):
        self.install()
        self.env['_get_main_hwnd'].return_value = 202
        self.setter.result = None
        self.setter.error = 5
        self.install()
        gc.collect()
        self.assertEqual(set(self.state()[1]), {101})
        self.assertIs(self.state()[0], self.refs[0]())
        self.assertIsNotNone(self.refs[0]())

    def test_invalid_or_foreign_window_is_rejected(self):
        for hwnd, pid in ((None, None), (303, None), (101, PID + 1)):
            with self.subTest(hwnd=hwnd, pid=pid):
                self.env['_get_main_hwnd'].return_value = hwnd
                if pid is not None:
                    self.user.windows[hwnd] = pid
                self.install()
                self.assert_not_installed()
        self.assertEqual(self.setter.calls, [])
        self.user.SetWindowLongW.assert_not_called()
        self.assertEqual(self.refs, [])

    def test_window_pid_is_rechecked_immediately_before_install(self):
        self.user.SetWindowLongW.side_effect = lambda *args: self.user.windows.update({101: PID + 1})
        self.install()
        self.assert_not_installed()
        self.assertEqual(self.setter.calls, [])
        self.kernel.SetLastError.assert_not_called()

    def test_setwindowlongw_fallback_preserves_guard(self):
        del self.user.SetWindowLongPtrW
        self.user.GetWindowLongW.return_value = 0x00020000
        self.user.SetWindowLongW = self.setter
        self.install()
        self.install()
        self.assertEqual(len(self.setter.calls), 1)
        self.assertEqual(set(self.state()[1]), {101})


if __name__ == '__main__':
    unittest.main()

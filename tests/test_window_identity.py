"""窗口身份回归：仅执行真实 main.py 的 AST helper，不导入应用或启动 GUI。"""
import ast
import ctypes
import ctypes.wintypes
import os
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock


MAIN = Path(__file__).resolve().parents[1] / 'source/main.py'
HELPERS = (
    '_client_window_pid', '_process_image_path', '_find_client_window',
    '_get_main_hwnd', '_activate_existing_window',
)
API_NAMES = {
    'EnumWindows', 'GetWindowThreadProcessId', 'GetWindowTextW', 'GetClassNameW',
    'GetAncestor', 'IsWindow', 'GetWindowLongW', 'ShowWindow',
    'SetForegroundWindow', 'OpenProcess', 'QueryFullProcessImageNameW', 'CloseHandle',
}


def load_helpers(user32, kernel32, process_id=9876, executable=None):
    """抽取原型、常量和五个函数；ctypes/os/sys 均隔离，不修改全局模块。"""
    tree = ast.parse(MAIN.read_text(encoding='utf-8'), filename=str(MAIN))
    ctypes_env = SimpleNamespace(**vars(ctypes))
    ctypes_env.windll = SimpleNamespace(user32=user32, kernel32=kernel32)
    ctypes_env.WINFUNCTYPE = getattr(ctypes, 'WINFUNCTYPE', ctypes.CFUNCTYPE)
    env = {
        'ctypes': ctypes_env,
        'os': SimpleNamespace(path=os.path, getpid=lambda: process_id),
        'sys': SimpleNamespace(executable=executable or sys.executable),
        'webview': SimpleNamespace(windows=[]),
        'time': SimpleNamespace(time=lambda: 0.0, sleep=lambda _: None),
        'UI_PREVIEW': False,
    }
    setup_names = {'_u32', '_k32', '_HWND', '_LONG', '_BOOL', '_DWORD', '_ENUM_WINDOWS_PROC'}
    setup = []
    for block in tree.body:
        if isinstance(block, ast.Try):
            for node in block.body:
                if not isinstance(node, ast.Assign):
                    continue
                target = node.targets[0]
                if isinstance(target, ast.Name) and target.id in setup_names:
                    setup.append(node)
                elif (isinstance(target, ast.Attribute)
                      and target.attr in {'argtypes', 'restype'}
                      and isinstance(target.value, ast.Attribute)
                      and target.value.attr in API_NAMES):
                    setup.append(node)
    constants = []
    for name in ('WINDOW_TITLE', 'SW_RESTORE', '_HWND_CACHE'):
        nodes = [n for n in tree.body if isinstance(n, ast.Assign)
                 and any(isinstance(t, ast.Name) and t.id == name for t in n.targets)]
        if len(nodes) != 1:
            raise AssertionError(f'常量必须唯一：{name}')
        constants.extend(nodes)
    functions = []
    for name in HELPERS:
        nodes = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name]
        if len(nodes) != 1:
            raise AssertionError(f'函数必须唯一：{name}')
        functions.extend(nodes)
    if not any(isinstance(n.targets[0], ast.Name)
               and n.targets[0].id == '_ENUM_WINDOWS_PROC' for n in setup):
        raise AssertionError('未找到真实 ctypes 回调声明')
    exec(compile(ast.Module(body=setup + constants + functions, type_ignores=[]),
                 str(MAIN), 'exec'), env)
    return env


class FakeUser32:
    def __init__(self):
        self.windows = {}
        self.enum_ok = True
        for name in API_NAMES - {'OpenProcess', 'QueryFullProcessImageNameW', 'CloseHandle'}:
            method = getattr(self, '_' + name, None)
            setattr(self, name, Mock(side_effect=method) if method else Mock(return_value=1))
        self.FindWindowW = Mock(side_effect=lambda _cls, title: next(
            (h for h, w in self.windows.items() if w.title == title), 0))
        self.IsWindowVisible = Mock(side_effect=lambda h: self.windows[h].visible)
        self.IsIconic = Mock(side_effect=lambda h: self.windows[h].minimized)

    def add(self, hwnd, pid, title, **overrides):
        fields = dict(pid=pid, title=title, cls='WindowsForms10.Window.8.app.0.test',
                      root=hwnd, owner_root=hwnd, style=0, visible=True,
                      minimized=False, thread_id=123)
        fields.update(overrides)
        self.windows[hwnd] = SimpleNamespace(**fields)
        return hwnd

    def _IsWindow(self, hwnd):
        return int(hwnd in self.windows)

    def _GetAncestor(self, hwnd, flag):
        return self.windows[hwnd].root if flag == 2 else self.windows[hwnd].owner_root

    def _GetWindowLongW(self, hwnd, index):
        if index != -16:
            raise AssertionError('只能读取 GWL_STYLE')
        return self.windows[hwnd].style

    @staticmethod
    def _copy(text, buffer, count):
        buffer.value = text[:count - 1]
        return len(buffer.value)

    def _GetClassNameW(self, hwnd, buffer, count):
        return self._copy(self.windows[hwnd].cls, buffer, count)

    def _GetWindowTextW(self, hwnd, buffer, count):
        return self._copy(self.windows[hwnd].title, buffer, count)

    def _GetWindowThreadProcessId(self, hwnd, pointer):
        window = self.windows[hwnd]
        ctypes.cast(pointer, ctypes.POINTER(ctypes.wintypes.DWORD))[0] = window.pid
        return window.thread_id

    def _EnumWindows(self, callback, lparam):
        for hwnd in list(self.windows):
            if not callback(hwnd, lparam):
                return 0
        return int(self.enum_ok)


class FakeKernel32:
    def __init__(self):
        self.images = {}
        self.query_ok = True
        self.query_error = False
        self.OpenProcess = Mock(side_effect=self._open)
        self.QueryFullProcessImageNameW = Mock(side_effect=self._query)
        self.CloseHandle = Mock(return_value=1)

    def _open(self, access, inherit, pid):
        return pid + 100000 if pid in self.images else 0

    def _query(self, handle, flags, buffer, size):
        if self.query_error:
            raise OSError('模拟进程查询异常')
        if not self.query_ok:
            return 0
        buffer.value = self.images[handle - 100000]
        ctypes.cast(size, ctypes.POINTER(ctypes.wintypes.DWORD))[0] = len(buffer.value)
        return 1


class WindowIdentityTests(unittest.TestCase):
    PID = 9876
    HWND = 0x123456789  # 超过 32 位，真实 ctypes callback 不得截断。

    def setUp(self):
        self.user = FakeUser32()
        self.kernel = FakeKernel32()
        self.env = load_helpers(self.user, self.kernel, self.PID)
        self.title = self.env['WINDOW_TITLE']
        self.now = 0.0
        self.env['time'] = SimpleNamespace(time=lambda: self.now, sleep=self.advance)

    def advance(self, seconds):
        self.now += seconds

    def add_main(self, hwnd=None, pid=None, **fields):
        return self.user.add(hwnd or self.HWND, self.PID if pid is None else pid,
                             self.title, **fields)

    def call(self, name, *args):
        return self.env[name](*args)

    def native(self, hwnd, created=True):
        handle = Mock()
        handle.ToInt64.return_value = hwnd
        native = SimpleNamespace(IsHandleCreated=created, Handle=handle)
        self.env['webview'].windows = [SimpleNamespace(native=native)]
        return handle

    def assert_not_activated(self):
        self.user.ShowWindow.assert_not_called()
        self.user.SetForegroundWindow.assert_not_called()

    def test_real_prototypes_and_pointer_sized_callback(self):
        self.assertEqual(self.user.EnumWindows.argtypes,
                         [self.env['_ENUM_WINDOWS_PROC'], ctypes.c_ssize_t])
        self.assertEqual(self.user.GetAncestor.restype, ctypes.c_void_p)
        self.assertEqual(self.user.GetWindowThreadProcessId.argtypes,
                         [ctypes.c_void_p, ctypes.POINTER(ctypes.wintypes.DWORD)])
        self.assertEqual(self.kernel.OpenProcess.argtypes,
                         [ctypes.wintypes.DWORD, ctypes.c_int, ctypes.wintypes.DWORD])
        self.add_main()
        self.assertEqual(self.call('_find_client_window', self.title, self.PID), self.HWND)
        callback = self.user.EnumWindows.call_args.args[0]
        self.assertIsInstance(callback, self.env['_ENUM_WINDOWS_PROC'])

    def test_same_title_shell_proxy_is_rejected(self):
        shell = self.add_main(101, pid=444, cls='Windows.Internal.Shell.TabProxyWindow')
        self.add_main()
        self.assertEqual(self.user.FindWindowW(None, self.title), shell)
        self.assertIsNone(self.call('_client_window_pid', shell, self.title))
        self.assertEqual(self.call('_get_main_hwnd'), self.HWND)
        self.assertEqual(self.call('_find_client_window', self.title, 444), None)

    def test_other_pid_winforms_is_rejected(self):
        self.add_main(102, pid=444)
        self.assertIsNone(self.call('_get_main_hwnd'))
        self.add_main()
        self.assertEqual(self.call('_find_client_window', self.title, self.PID), self.HWND)

    def test_native_handle_wrong_process_falls_back(self):
        wrong = self.add_main(102, pid=444)
        self.native(wrong)
        self.assertIsNone(self.call('_get_main_hwnd'))
        self.add_main()
        self.assertEqual(self.call('_get_main_hwnd'), self.HWND)
        self.assertEqual(self.env['_HWND_CACHE'], self.HWND)

    def test_native_shell_proxy_is_rejected(self):
        self.native(self.add_main(103, cls='Windows.Internal.Shell.TabProxyWindow'))
        self.assertIsNone(self.call('_get_main_hwnd'))

    def test_native_uncreated_handle_is_not_read(self):
        handle = self.native(999, created=False)
        self.add_main()
        self.assertEqual(self.call('_get_main_hwnd'), self.HWND)
        handle.ToInt64.assert_not_called()

    def test_valid_native_handle_and_cache_avoid_enumeration(self):
        self.native(self.add_main())
        self.assertEqual(self.call('_get_main_hwnd'), self.HWND)
        self.env['webview'].windows = []
        self.assertEqual(self.call('_get_main_hwnd'), self.HWND)
        self.user.EnumWindows.assert_not_called()

    def test_cache_reused_by_other_process_is_invalidated(self):
        self.add_main()
        self.assertEqual(self.call('_get_main_hwnd'), self.HWND)
        self.user.windows[self.HWND].pid = 444
        self.assertIsNone(self.call('_get_main_hwnd'))
        self.assertIsNone(self.env['_HWND_CACHE'])
        self.add_main(104)
        self.assertEqual(self.call('_get_main_hwnd'), 104)

    def test_destroyed_cache_is_invalidated(self):
        self.add_main()
        self.assertEqual(self.call('_get_main_hwnd'), self.HWND)
        del self.user.windows[self.HWND]
        self.assertIsNone(self.call('_get_main_hwnd'))
        self.assertIsNone(self.env['_HWND_CACHE'])

    def test_owned_child_and_ws_child_windows_are_rejected(self):
        for fields in ({'root': 998}, {'owner_root': 998}, {'style': 0x40000000}):
            with self.subTest(fields=fields):
                self.add_main(**fields)
                self.assertIsNone(self.call('_client_window_pid', self.HWND, self.title))
                self.assertIsNone(self.call('_get_main_hwnd'))

    def test_invisible_minimized_main_still_matches(self):
        self.add_main(visible=False, minimized=True, style=0x20000000)
        self.assertEqual(self.call('_client_window_pid', self.HWND, self.title), self.PID)
        self.assertEqual(self.call('_get_main_hwnd'), self.HWND)
        self.user.IsWindowVisible.assert_not_called()
        self.user.IsIconic.assert_not_called()
        self.assert_not_activated()

    def test_multiple_same_pid_candidates_fail_closed(self):
        self.add_main()
        self.add_main(105)
        self.assertIsNone(self.call('_find_client_window', self.title, self.PID))
        self.assertIsNone(self.call('_get_main_hwnd'))
        self.assertIsNone(self.env['_HWND_CACHE'])

    def test_exact_title_and_class_are_required(self):
        for fields in ({'title': self.title + 'x'}, {'title': self.title[:-1]},
                       {'title': 'x' + self.title}, {'cls': ''},
                       {'cls': 'WindowsForms10.Window'}, {'cls': 'Chrome_WidgetWin_1'}):
            with self.subTest(fields=fields):
                window_fields = {'pid': self.PID, 'title': self.title, **fields}
                self.user.add(self.HWND, **window_fields)
                self.assertIsNone(self.call('_client_window_pid', self.HWND, self.title))

    def test_invalid_handle_or_pid_fails_closed(self):
        for hwnd in (None, 0, 999):
            self.assertIsNone(self.call('_client_window_pid', hwnd, self.title))
        for fields in ({'pid': 0}, {'thread_id': 0}):
            self.add_main(**fields)
            self.assertIsNone(self.call('_client_window_pid', self.HWND, self.title))

    def test_failed_enumeration_does_not_return_partial_match(self):
        self.add_main()
        self.user.enum_ok = False
        self.assertIsNone(self.call('_find_client_window', self.title, self.PID))

    def test_identity_changed_during_enumeration_is_rejected(self):
        self.add_main()
        real_pid = self.user.GetWindowThreadProcessId.side_effect
        def change_pid(hwnd, pointer):
            result = real_pid(hwnd, pointer)
            self.user.windows[hwnd].pid = 444
            return result
        self.user.GetWindowThreadProcessId.side_effect = change_pid
        self.assertIsNone(self.call('_find_client_window', self.title, self.PID))

    def test_image_query_uses_readonly_access_and_closes_handle(self):
        self.kernel.images[444] = sys.executable
        self.assertEqual(self.call('_process_image_path', 444), sys.executable)
        self.kernel.OpenProcess.assert_called_once_with(0x1000, False, 444)
        self.kernel.CloseHandle.assert_called_once_with(100444)

    def test_image_query_denied_does_not_close_null_handle(self):
        self.assertIsNone(self.call('_process_image_path', 444))
        self.kernel.CloseHandle.assert_not_called()

    def test_image_query_failure_and_exception_close_handle(self):
        self.kernel.images[444] = sys.executable
        for raises in (False, True):
            with self.subTest(raises=raises):
                self.kernel.query_ok = False
                self.kernel.query_error = raises
                self.kernel.CloseHandle.reset_mock()
                self.assertIsNone(self.call('_process_image_path', 444))
                self.kernel.CloseHandle.assert_called_once_with(100444)

    def test_empty_process_image_is_rejected(self):
        self.kernel.images[444] = ''
        self.assertIsNone(self.call('_process_image_path', 444))
        self.kernel.CloseHandle.assert_called_once_with(100444)

    def test_old_instance_activation_requires_same_image(self):
        self.add_main(106, pid=444)
        self.kernel.images[444] = str(Path(sys.executable).with_name('unrelated.exe'))
        self.assertFalse(self.call('_activate_existing_window', self.title, 0.5))
        self.assert_not_activated()
        self.kernel.images[444] = sys.executable
        self.assertTrue(self.call('_activate_existing_window', self.title, 0.5))
        self.user.ShowWindow.assert_called_once_with(106, self.env['SW_RESTORE'])
        self.user.SetForegroundWindow.assert_called_once_with(106)

    def test_old_instance_unknown_image_never_activates(self):
        self.add_main(106, pid=444)
        self.assertFalse(self.call('_activate_existing_window', self.title, 0.5))
        self.assert_not_activated()

    def test_old_instance_image_path_is_normalized(self):
        self.add_main(106, pid=444)
        path = Path(sys.executable)
        self.kernel.images[444] = str(path.parent / 'unused' / '..' / path.name)
        self.assertEqual(self.call('_find_client_window', self.title, None), 106)

    def test_old_instance_same_image_multiple_candidates_fail_closed(self):
        self.add_main(106, pid=444)
        self.add_main(107, pid=555)
        self.kernel.images.update({444: sys.executable, 555: sys.executable})
        self.assertFalse(self.call('_activate_existing_window', self.title, 0.5))
        self.assert_not_activated()

    def test_old_instance_ignores_same_title_other_images_and_shell(self):
        self.add_main(101, pid=333, cls='Windows.Internal.Shell.TabProxyWindow')
        self.add_main(102, pid=444)
        self.add_main(103, pid=555)
        self.kernel.images.update({333: sys.executable, 444: sys.executable + '.other',
                                   555: sys.executable})
        self.assertTrue(self.call('_activate_existing_window', self.title, 0.5))
        self.user.SetForegroundWindow.assert_called_once_with(103)

    def test_old_instance_image_rechecked_before_activation(self):
        self.add_main(106, pid=444)
        self.kernel.images[444] = sys.executable
        original_query = self.kernel.QueryFullProcessImageNameW.side_effect
        def change_image(*args):
            result = original_query(*args)
            self.kernel.images[444] = sys.executable + '.reused'
            return result
        self.kernel.QueryFullProcessImageNameW.side_effect = change_image
        self.assertFalse(self.call('_activate_existing_window', self.title, 0.5))
        self.assert_not_activated()

    def test_old_instance_pid_rechecked_before_activation(self):
        self.add_main(106, pid=444)
        self.kernel.images[444] = sys.executable
        original_query = self.kernel.QueryFullProcessImageNameW.side_effect
        def change_pid(*args):
            result = original_query(*args)
            if self.kernel.QueryFullProcessImageNameW.call_count == 2:
                self.user.windows[106].pid = 999
            return result
        self.kernel.QueryFullProcessImageNameW.side_effect = change_pid
        self.assertFalse(self.call('_activate_existing_window', self.title, 0.5))
        self.assert_not_activated()


if __name__ == '__main__':
    unittest.main(verbosity=2)

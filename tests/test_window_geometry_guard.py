"""Reproduce stale native geometry corrections without a GUI or timing sleeps."""
import ast
import ctypes
import ctypes.wintypes
from pathlib import Path
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

MAIN = Path(__file__).resolve().parents[1] / 'source/main.py'


class DeferredEvent:
    def __init__(self):
        self.stopped = False
        self.delays = []

    def set(self):
        self.stopped = True

    def is_set(self):
        return self.stopped

    def wait(self, delay):
        self.delays.append(delay)
        return self.stopped


class GeometryGuardTests(unittest.TestCase):
    def setUp(self):
        tree = ast.parse(MAIN.read_text('utf-8'))
        names = {'_cancel_geometry_guard', '_spawn_geometry_guard',
                 '_maximize_to_workarea', '_restore_normal_geometry', '_restore_for_drag'}
        functions = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in names]
        self.assertEqual({n.name for n in functions}, names)
        self.threads = []
        fake_threading = SimpleNamespace(Event=DeferredEvent,
            Thread=lambda target, daemon: SimpleNamespace(start=lambda: self.threads.append(target)))
        self.user = SimpleNamespace(IsIconic=Mock(return_value=False),
                                    MonitorFromWindow=Mock(return_value=2),
                                    GetWindowRect=Mock(side_effect=self.rect))
        fake_ctypes = SimpleNamespace(**vars(ctypes))
        fake_ctypes.windll = SimpleNamespace(user32=self.user)
        self.env = {'threading': fake_threading, 'ctypes': fake_ctypes,
                    '_GEOMETRY_GUARD_LOCK': threading.Lock(), '_GEOMETRY_GUARD_STOP': None,
                    '_NATIVE_CHROME': None, '_NORMAL_GEOMETRY': None, '_get_main_hwnd': Mock(return_value=None),
                    '_is_workarea_maximized': Mock(return_value=False), '_apply_geometry': Mock()}
        exec(compile(ast.Module(body=functions, type_ignores=[]), str(MAIN), 'exec'), self.env)
        api = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'WindowApi')
        methods = [n for n in api.body if isinstance(n, ast.FunctionDef)
                   and n.name in {'window_minimize', 'window_start_drag', 'resize_from_edge'}]
        cls = ast.ClassDef(name='WindowApi', bases=[], keywords=[], body=methods, decorator_list=[])
        exec(compile(ast.fix_missing_locations(ast.Module(body=[cls], type_ignores=[])), str(MAIN), 'exec'), self.env)

    @staticmethod
    def rect(hwnd, pointer):
        pointer._obj.left, pointer._obj.top = 0, 0
        pointer._obj.right, pointer._obj.bottom = 100, 100
        return True

    def spawn(self, target=(10, 20, 1000, 700), monitor=2):
        self.env['_spawn_geometry_guard'](101, *target, monitor)
        return self.threads[-1], self.env['_GEOMETRY_GUARD_STOP']

    def test_superseded_guard_cannot_restore_previous_size_or_clear_new_guard(self):
        old, old_event = self.spawn((0, 0, 1920, 1040))
        current, current_event = self.spawn((200, 100, 1180, 760))
        self.assertTrue(old_event.is_set())
        old()
        self.env['_apply_geometry'].assert_not_called()
        self.assertIs(self.env['_GEOMETRY_GUARD_STOP'], current_event)
        current()
        self.assertEqual(self.env['_apply_geometry'].call_count, 3)
        self.env['_apply_geometry'].assert_called_with(101, 200, 100, 1180, 760)
        self.assertIsNone(self.env['_GEOMETRY_GUARD_STOP'])

    def test_new_action_cancels_all_pending_corrections(self):
        run, stopped = self.spawn()
        self.env['_cancel_geometry_guard']()
        run()
        self.assertTrue(stopped.is_set())
        self.env['_apply_geometry'].assert_not_called()
        self.user.IsIconic.assert_not_called()

    def test_cancel_during_monitor_query_does_not_move_window(self):
        run, _ = self.spawn()
        def monitor(*args):
            self.env['_cancel_geometry_guard']()
            return 99
        self.user.MonitorFromWindow.side_effect = monitor
        run()
        self.env['_apply_geometry'].assert_not_called()

    def test_cancel_during_rect_query_does_not_resize_window(self):
        run, _ = self.spawn()
        def rect(*args):
            self.rect(*args)
            self.env['_cancel_geometry_guard']()
            return True
        self.user.GetWindowRect.side_effect = rect
        run()
        self.env['_apply_geometry'].assert_not_called()

    def test_active_guard_still_corrects_wrong_monitor(self):
        run, stopped = self.spawn()
        self.user.MonitorFromWindow.return_value = 99
        run()
        self.assertEqual(stopped.delays, [0.12, 0.18, 0.35])
        self.assertEqual(self.env['_apply_geometry'].call_count, 3)
        self.env['_apply_geometry'].assert_called_with(101, 10, 20, 1000, 700, frame_changed=True)

    def test_correct_geometry_does_not_repaint(self):
        run, _ = self.spawn((0, 0, 100, 100))
        run()
        self.env['_apply_geometry'].assert_not_called()

    def test_minimized_window_is_never_pulled_back(self):
        run, _ = self.spawn()
        self.user.IsIconic.return_value = True
        run()
        self.env['_apply_geometry'].assert_not_called()

    def test_maximize_restore_and_normal_drag_cancel_before_native_action(self):
        for name in ('_maximize_to_workarea', '_restore_normal_geometry', '_restore_for_drag'):
            with self.subTest(name=name):
                run, stopped = self.spawn()
                self.env[name]()
                self.assertTrue(stopped.is_set())
                run()
        self.env['_apply_geometry'].assert_not_called()

    def test_minimize_drag_and_resize_cancel_pending_guard(self):
        minimize = Mock()
        self.env['webview'] = SimpleNamespace(windows=[SimpleNamespace(minimize=minimize)])
        api = self.env['WindowApi']()
        for action in (api.window_minimize, api.window_start_drag,
                       lambda: api.resize_from_edge('left', 0, 0, 100, 100)):
            with self.subTest(action=action):
                run, stopped = self.spawn()
                action()
                self.assertTrue(stopped.is_set())
                run()
        self.env['_apply_geometry'].assert_not_called()
        minimize.assert_called_once_with()


if __name__ == '__main__':
    unittest.main()

"""真实后端关闭流程回归：提取 AST，用可控线程/GUI替身，不启动客户端或 SSH。"""
import ast
import ctypes
import json
import os
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock


MAIN = Path(__file__).resolve().parents[1] / 'source/main.py'
CLOSE_FUNCTIONS = {
    '_close_update_state', '_clear_close_request_locked', '_clear_close_approval_locked',
    '_expire_close_approval', '_cancel_window_close', '_confirm_window_close',
    '_archive_exit_ready', '_archive_close_failed',
    '_expire_close_dispatch', '_finish_close_dispatch', '_dispatch_close_confirmation',
    'on_closing', '_set_app_identity', '_apply_window_icon', '_release_window_icons',
}
STATE_NAMES = {'_close_lock', '_close_pending', '_close_approved',
               '_CLOSE_DISPATCH_TIMEOUT', '_WINDOW_ICON_HANDLES'}


class ScheduledCall:
    def __init__(self, scheduler, kind, target, args):
        self.scheduler, self.kind = scheduler, kind
        self.target, self.args = target, args
        self.cancelled = False
        self.daemon = False

    def start(self):
        if self.scheduler.fail_start == self.kind:
            raise RuntimeError('模拟线程启动失败')
        getattr(self.scheduler, self.kind).append(self)

    def cancel(self):
        self.cancelled = True

    def run(self, force=False):
        if force or not self.cancelled:
            self.target(*self.args)


class Scheduler:
    def __init__(self):
        self.workers, self.timers = [], []
        self.fail_start = None

    def thread(self, target, args=(), daemon=None):
        task = ScheduledCall(self, 'workers', target, args)
        task.daemon = daemon
        return task

    def timer(self, delay, target, args=()):
        task = ScheduledCall(self, 'timers', target, args)
        task.delay = delay
        return task


def load_helpers(scheduler):
    tree = ast.parse(MAIN.read_text(encoding='utf-8'), filename=str(MAIN))
    nodes = [n for n in tree.body if
             (isinstance(n, ast.FunctionDef) and n.name in CLOSE_FUNCTIONS) or
             (isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id in STATE_NAMES
                                              for t in n.targets))]
    api = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'WindowApi')
    methods = [n for n in api.body if isinstance(n, ast.FunctionDef) and n.name in
               {'window_close', 'confirm_window_close', 'cancel_window_close'}]
    isolated_api = ast.ClassDef(name='WindowApi', bases=[], keywords=[],
                               body=methods, decorator_list=[])
    ast.copy_location(isolated_api, api)
    ast.fix_missing_locations(isolated_api)
    user32 = SimpleNamespace(MessageBoxW=Mock(return_value=7),
                             SendMessageW=Mock(return_value=0), DestroyIcon=Mock(return_value=1))
    shell32 = SimpleNamespace(ExtractIconExW=Mock(return_value=0),
                              SetCurrentProcessExplicitAppUserModelID=Mock(return_value=0))
    ctypes_copy = SimpleNamespace(**vars(ctypes))
    ctypes_copy.windll = SimpleNamespace(user32=user32, shell32=shell32)
    env = {'threading': SimpleNamespace(Lock=threading.Lock, Timer=scheduler.timer,
                                       Thread=scheduler.thread),
           'ctypes': ctypes_copy, 'json': json, 'os': os, 'Path': Path,
           'sys': SimpleNamespace(frozen=False, executable='test.exe'),
           'UI_PREVIEW': False, 'BASE_DIR': MAIN.parent,
           '_update_runtime': None, 'manager': SimpleNamespace(active_count=Mock(return_value=2)),
           '_shutdown_controller': None,
           'webview': SimpleNamespace(windows=[]), '_get_main_hwnd': Mock(return_value=123),
           'boot_log': Mock()}
    exec(compile(ast.Module(body=nodes + [isolated_api], type_ignores=[]), str(MAIN), 'exec'), env)
    return env


class CloseConfirmationTests(unittest.TestCase):
    def setUp(self):
        self.scheduler = Scheduler()
        self.env = load_helpers(self.scheduler)
        self.close_results = []
        self.window = SimpleNamespace(evaluate_js=Mock(return_value=True),
                                      destroy=Mock(side_effect=self.destroy))
        self.env['webview'].windows = [self.window]
        self.api = self.env['WindowApi']()
        self.message_box = self.env['ctypes'].windll.user32.MessageBoxW

    def destroy(self):
        self.close_results.append(self.env['on_closing']())

    def request(self, dispatch=True):
        self.assertFalse(self.env['on_closing']())
        token = self.env['_close_pending']['token']
        if dispatch:
            self.scheduler.workers[-1].run()
        return token

    def update_state(self, **state):
        self.env['_update_runtime'] = SimpleNamespace(status=Mock(return_value=state))

    def test_no_connections_closes_without_dialog(self):
        self.env['manager'].active_count.return_value = 0
        self.assertTrue(self.env['on_closing']())
        self.assertEqual(self.scheduler.workers, [])
        self.message_box.assert_not_called()

    def test_native_close_returns_before_any_gui_dispatch(self):
        token = self.request(dispatch=False)
        self.assertEqual(len(token), 48)
        self.window.evaluate_js.assert_not_called()
        self.window.destroy.assert_not_called()
        self.message_box.assert_not_called()
        self.assertTrue(self.scheduler.workers[0].daemon)

    def test_titlebar_button_requests_confirmation_without_destroying_first(self):
        self.api.window_close()
        self.window.destroy.assert_not_called()
        self.assertEqual(len(self.scheduler.workers), 1)

    def test_titlebar_button_closes_empty_window(self):
        self.env['manager'].active_count.return_value = 0
        self.api.window_close()
        self.assertEqual(self.close_results, [True])

    def test_dispatch_sends_backend_count_and_token(self):
        token = self.request()
        script = self.window.evaluate_js.call_args.args[0]
        payload = json.loads(script.split('.show(', 1)[1][:-2])
        self.assertEqual(payload, {'token': token, 'count': 2})
        self.assertTrue(self.scheduler.timers[0].cancelled)
        self.message_box.assert_not_called()

    def test_duplicate_native_and_titlebar_closes_have_one_dialog(self):
        token = self.request()
        self.assertFalse(self.env['on_closing']())
        self.api.window_close()
        self.assertEqual(self.env['_close_pending']['token'], token)
        self.assertEqual(len(self.scheduler.workers), 1)
        self.window.destroy.assert_not_called()

    def test_cancel_keeps_sessions_and_fresh_request_uses_new_token(self):
        token = self.request()
        self.assertEqual(self.api.cancel_window_close(token), {'ok': True})
        self.window.destroy.assert_not_called()
        self.assertNotEqual(self.request(), token)

    def test_confirm_closes_exactly_once_without_another_dialog(self):
        token = self.request()
        self.assertEqual(self.api.confirm_window_close(token), {'ok': True})
        self.assertEqual(self.close_results, [True])
        self.assertEqual(len(self.scheduler.workers), 1)
        self.assertFalse(self.api.confirm_window_close(token)['ok'])
        self.window.destroy.assert_called_once()
        self.assertIsNone(self.env['_close_approved'])

    def test_archive_defers_native_destruction_until_backend_ready(self):
        controller = SimpleNamespace(start=Mock(), state={'phase':'uploading'})
        self.env['_shutdown_controller'] = controller
        self.env['_server_loop'] = SimpleNamespace(call_soon_threadsafe=Mock())
        self.env['_show_archive_close'] = Mock()
        token = self.request()
        self.assertTrue(self.api.confirm_window_close(token)['archiving'])
        self.window.destroy.assert_not_called()
        self.assertFalse(self.env['on_closing']())
        self.assertFalse(self.api.cancel_window_close(token)['ok'])
        self.env['_confirm_window_close'](token, archived=True)
        self.window.destroy.assert_called_once()
        self.assertEqual(self.close_results, [True])

    def test_confirm_permission_is_consumed(self):
        self.api.confirm_window_close(self.request())
        self.assertFalse(self.env['on_closing']())
        self.assertEqual(len(self.scheduler.workers), 2)

    def test_archive_destroy_failure_and_dispatch_timeout_restore_retry(self):
        for fail_destroy in (True, False):
            with self.subTest(fail_destroy=fail_destroy):
                self.setUp()
                controller = SimpleNamespace(start=Mock(), exit_failed=Mock(), state={'phase':'uploading'})
                self.env['_shutdown_controller'] = controller
                self.env['_server_loop'] = SimpleNamespace(call_soon_threadsafe=Mock())
                self.env['_show_archive_close'] = Mock()
                token = self.request()
                self.api.confirm_window_close(token)
                controller.state.update(token=token, phase='ready')
                self.window.destroy.side_effect = RuntimeError('window failed') if fail_destroy else None
                self.env['_archive_exit_ready'](token)
                self.scheduler.workers[-1].run()
                if not fail_destroy:
                    self.scheduler.timers[-1].run()
                self.assertIsNone(self.env['_close_approved'])
                self.assertEqual(self.env['_close_pending']['token'], token)
                self.env['_server_loop'].call_soon_threadsafe.assert_called_with(controller.exit_failed, token)
                self.window.destroy.side_effect = self.destroy
                self.env['_archive_exit_ready'](token)
                self.scheduler.workers[-1].run()
                self.assertEqual(self.close_results, [True])

    def test_missing_or_invented_token_cannot_close_or_cancel(self):
        token = self.request()
        for bad in (None, '', 7, {}, token + 'x'):
            self.assertEqual(self.api.confirm_window_close(bad),
                             {'ok': False, 'reason': 'invalid_token'})
            self.assertFalse(self.api.cancel_window_close(bad)['ok'])
        self.assertEqual(self.env['_close_pending']['token'], token)
        self.window.destroy.assert_not_called()

    def test_old_confirmation_cannot_close_new_request(self):
        old = self.request()
        self.api.cancel_window_close(old)
        current = self.request()
        self.assertFalse(self.api.confirm_window_close(old)['ok'])
        self.assertEqual(self.env['_close_pending']['token'], current)
        self.window.destroy.assert_not_called()

    def test_update_preparing_blocks_even_with_zero_connections(self):
        self.update_state(preparing=True)
        self.env['manager'].active_count.return_value = 0
        self.assertFalse(self.env['on_closing']())
        self.assertEqual(self.scheduler.workers, [])

    def test_checking_and_downloading_still_allow_user_confirmation(self):
        for state in ('checking', 'downloading'):
            self.update_state(busy=True, preparing=False, state=state)
            token = self.request()
            self.assertEqual(self.api.confirm_window_close(token), {'ok': True})
        self.assertEqual(self.close_results, [True, True])

    def test_update_starts_while_dialog_is_open(self):
        token = self.request()
        self.update_state(preparing=True)
        self.assertEqual(self.api.confirm_window_close(token),
                         {'ok': False, 'reason': 'update_in_progress'})
        self.assertIsNone(self.env['_close_pending'])
        self.window.destroy.assert_not_called()

    def test_committed_update_can_exit_with_active_dialog(self):
        token = self.request()
        self.update_state(committed=True, preparing=True)
        self.assertTrue(self.env['on_closing']())
        self.assertIsNone(self.env['_close_pending'])
        self.assertFalse(self.api.confirm_window_close(token)['ok'])

    def test_failed_update_status_does_not_silently_close(self):
        self.env['_update_runtime'] = SimpleNamespace(status=Mock(side_effect=RuntimeError))
        self.assertFalse(self.env['on_closing']())
        self.assertEqual(self.scheduler.workers, [])

    def test_failed_active_count_does_not_silently_close(self):
        self.env['manager'].active_count.side_effect = RuntimeError
        self.assertFalse(self.env['on_closing']())
        self.assertEqual(self.scheduler.workers, [])

    def test_zero_connections_dismiss_pending_backend_request(self):
        token = self.request()
        self.env['manager'].active_count.return_value = 0
        self.assertTrue(self.env['on_closing']())
        self.assertFalse(self.api.confirm_window_close(token)['ok'])

    def test_dispatch_timeout_does_not_close_and_old_worker_is_ignored(self):
        old = self.request(dispatch=False)
        self.scheduler.timers[0].run()
        self.assertIsNone(self.env['_close_pending'])
        current = self.request(dispatch=False)
        self.scheduler.workers[0].run()
        self.window.evaluate_js.assert_not_called()
        self.assertEqual(self.env['_close_pending']['token'], current)
        self.assertFalse(self.api.confirm_window_close(old)['ok'])

    def test_late_ack_cannot_override_new_request_or_show_native_fallback(self):
        def delayed_failure(_):
            self.scheduler.timers[0].run()
            self.request(dispatch=False)
            return False
        self.window.evaluate_js.side_effect = delayed_failure
        old = self.request(dispatch=False)
        self.scheduler.workers[0].run()
        self.assertNotEqual(self.env['_close_pending']['token'], old)
        self.message_box.assert_not_called()

    def test_cancelled_watchdog_cannot_expire_shown_dialog(self):
        token = self.request()
        self.scheduler.timers[0].run(force=True)
        self.assertEqual(self.env['_close_pending']['token'], token)

    def test_ui_unavailable_uses_native_cancel_without_closing(self):
        self.window.evaluate_js.return_value = False
        self.request()
        self.assertIsNone(self.env['_close_pending'])
        self.message_box.assert_called_once()
        self.assertEqual(self.message_box.call_args.args[-1], 0x124)
        self.window.destroy.assert_not_called()

    def test_ui_exception_and_native_error_keep_window_open(self):
        self.window.evaluate_js.side_effect = RuntimeError
        self.message_box.side_effect = OSError
        self.request()
        self.window.destroy.assert_not_called()
        self.assertIsNone(self.env['_close_pending'])

    def test_native_fallback_yes_still_uses_one_shot_confirmation(self):
        self.window.evaluate_js.return_value = None
        self.message_box.return_value = 6
        token = self.request()
        self.assertEqual(self.close_results, [True])
        self.assertFalse(self.api.confirm_window_close(token)['ok'])

    def test_native_fallback_yes_rechecks_update_state(self):
        def update_during_prompt(*_):
            self.update_state(preparing=True)
            return 6
        self.window.evaluate_js.return_value = False
        self.message_box.side_effect = update_during_prompt
        self.request()
        self.window.destroy.assert_not_called()

    def test_dispatch_thread_or_timer_start_failure_keeps_window_open(self):
        for kind in ('timers', 'workers'):
            self.scheduler.fail_start = kind
            self.assertFalse(self.env['on_closing']())
            self.assertIsNone(self.env['_close_pending'])
        self.window.destroy.assert_not_called()

    def test_destroy_failure_clears_permission(self):
        token = self.request()
        self.window.destroy.side_effect = RuntimeError
        self.assertEqual(self.api.confirm_window_close(token),
                         {'ok': False, 'reason': 'close_failed'})
        self.assertIsNone(self.env['_close_approved'])
        self.assertFalse(self.env['on_closing']())

    def test_async_destroy_keeps_permission_until_closing_event(self):
        self.window.destroy.side_effect = None
        token = self.request()
        self.assertEqual(self.api.confirm_window_close(token), {'ok': True})
        self.assertTrue(self.env['on_closing']())
        self.assertIsNone(self.env['_close_approved'])

    def test_unconsumed_permission_expires(self):
        self.window.destroy.side_effect = None
        self.api.confirm_window_close(self.request())
        self.scheduler.timers[-1].run()
        self.assertIsNone(self.env['_close_approved'])
        self.assertFalse(self.env['on_closing']())

    def test_approval_timer_failure_cannot_destroy(self):
        token = self.request()
        self.scheduler.fail_start = 'timers'
        self.assertFalse(self.api.confirm_window_close(token)['ok'])
        self.window.destroy.assert_not_called()
        self.assertIsNone(self.env['_close_approved'])

    def test_late_approval_expiry_cannot_clear_new_permission(self):
        first = self.request()
        self.api.confirm_window_close(first)
        old_timer = self.scheduler.timers[-1]
        second = self.request()
        self.window.destroy.side_effect = None
        self.api.confirm_window_close(second)
        old_timer.run(force=True)
        self.assertEqual(self.env['_close_approved']['token'], second)


class WindowIconTests(unittest.TestCase):
    def setUp(self):
        self.env = load_helpers(Scheduler())
        self.env['os'] = SimpleNamespace(name='nt')
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.env['BASE_DIR'] = self.base
        self.shell = self.env['ctypes'].windll.shell32
        self.user = self.env['ctypes'].windll.user32

    def icon(self, frozen=False, handles=(0x123456789, 0x987654321)):
        path = self.base / ('client.exe' if frozen else 'assets/app-icon.ico')
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'isolated icon test')
        self.env['sys'] = SimpleNamespace(frozen=frozen, executable=str(path))
        def extract(_path, index, large, small, count):
            self.assertEqual((index, count), (0, 1))
            ctypes.cast(large, ctypes.POINTER(ctypes.c_void_p))[0] = handles[0]
            ctypes.cast(small, ctypes.POINTER(ctypes.c_void_p))[0] = handles[1]
            return 1
        self.shell.ExtractIconExW.side_effect = extract
        return path

    def test_frozen_reads_embedded_exe_icon_and_uses_pointer_sized_handles(self):
        path = self.icon(frozen=True)
        self.env['_apply_window_icon']()
        self.assertEqual(self.shell.ExtractIconExW.call_args.args[0], str(path))
        self.assertEqual(self.user.SendMessageW.call_args_list[0].args,
                         (123, 0x80, 1, 0x123456789))
        self.assertEqual(self.user.SendMessageW.call_args_list[1].args,
                         (123, 0x80, 0, 0x987654321))
        self.assertEqual(self.user.SendMessageW.argtypes,
                         [ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_ssize_t])

    def test_development_uses_source_asset(self):
        path = self.icon()
        self.env['_apply_window_icon']()
        self.assertEqual(self.shell.ExtractIconExW.call_args.args[0], str(path))

    def test_handles_retained_until_close_then_freed_once(self):
        self.icon()
        self.env['_apply_window_icon']()
        self.env['_apply_window_icon']()
        self.shell.ExtractIconExW.assert_called_once()
        self.user.DestroyIcon.assert_not_called()
        self.env['_release_window_icons']()
        self.assertEqual({c.args[0] for c in self.user.DestroyIcon.call_args_list},
                         {0x123456789, 0x987654321})
        self.assertEqual(self.env['_WINDOW_ICON_HANDLES'], set())
        self.env['_release_window_icons']()
        self.assertEqual(self.user.DestroyIcon.call_count, 2)

    def test_single_icon_handle_is_reused_and_freed_once(self):
        self.icon(handles=(0x123456789, 0))
        self.env['_apply_window_icon']()
        self.assertEqual(self.user.SendMessageW.call_args.args[-1], 0x123456789)
        self.env['_release_window_icons']()
        self.user.DestroyIcon.assert_called_once_with(0x123456789)

    def test_missing_icon_or_window_is_nonfatal(self):
        self.env['_apply_window_icon']()
        self.shell.ExtractIconExW.assert_not_called()
        self.icon()
        self.env['_get_main_hwnd'].return_value = None
        self.env['_apply_window_icon']()
        self.shell.ExtractIconExW.assert_not_called()

    def test_preview_and_production_have_separate_app_identity(self):
        self.env['_set_app_identity']()
        self.shell.SetCurrentProcessExplicitAppUserModelID.assert_called_with('NASFAETools.NASSSHClient')
        self.env['UI_PREVIEW'] = True
        self.env['_set_app_identity']()
        self.shell.SetCurrentProcessExplicitAppUserModelID.assert_called_with('NASFAETools.NASSSHClient.Preview')

    def test_non_windows_skips_native_calls(self):
        self.env['os'] = SimpleNamespace(name='posix')
        self.env['_set_app_identity']()
        self.env['_apply_window_icon']()
        self.shell.SetCurrentProcessExplicitAppUserModelID.assert_not_called()
        self.shell.ExtractIconExW.assert_not_called()


if __name__ == '__main__':
    unittest.main(verbosity=2)

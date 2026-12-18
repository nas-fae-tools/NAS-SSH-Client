"""Optional launcher lifetime must not bypass checks of required client processes."""
import ctypes
import os
from pathlib import Path
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'source'))
import updater as u


class ProcessChainTests(unittest.TestCase):
    def setUp(self):
        self.w = object.__new__(u._Windows)
        self.target = Path(os.path.abspath('ugreen-NAS-SSH-Client-v2.43.exe'))
        self.helper = Path(os.path.abspath('ugreen-NAS-SSH-Updater.exe'))
        self.parents = {10: 20, 20: 30, 30: 0, 40: 50, 50: 10}
        self.records = [{'pid': 10, 'created': 300}, {'pid': 20, 'created': 200}]
        self.w.parents = mock.Mock(side_effect=lambda: dict(self.parents))
        self.w.open = mock.Mock(side_effect=lambda pid: pid)
        self.w.identity = mock.Mock(side_effect=lambda h: {10: 300, 20: 200, 30: 100, 50: 400}[h])
        self.w.image = mock.Mock(side_effect=lambda h: self.helper if h == 50 else self.target)
        self.w.exited = mock.Mock(return_value=False)
        self.w.close = mock.Mock()
        self.current = mock.patch.object(u.os, 'getpid', return_value=10)
        self.current.start()
        self.addCleanup(self.current.stop)

    def native_failure(self, code=87):
        def open_pid(pid):
            if pid == 30:
                raise u._ProcessError('无法捕获进程句柄', pid, code)
            return pid
        self.w.open.side_effect = open_pid

    def old(self):
        with mock.patch.object(u.os, 'getpid', return_value=40), \
                mock.patch.object(u.sys, 'executable', str(self.helper)):
            return self.w.capture_old(self.records, self.target)

    def test_live_external_launcher_is_excluded(self):
        self.w.image.side_effect = lambda h: Path('explorer.exe') if h == 30 else self.target
        self.assertEqual(self.w.capture_current(self.target), self.records)
        self.assertCountEqual(self.w.close.call_args_list, [mock.call(h) for h in (10, 20, 30)])

    def test_exited_launcher_and_same_file_ancestor_need_no_wait(self):
        self.w.exited.side_effect = lambda h: h == 30
        self.assertEqual(self.w.capture_current(self.target), self.records)
        self.w.image.assert_any_call(20)
        self.assertNotIn(mock.call(30), self.w.image.call_args_list)
        self.assertEqual(self.old(), [10, 20])

    def test_missing_parent_confirmed_by_complete_fresh_snapshot(self):
        del self.parents[30]
        self.native_failure()
        self.assertEqual(self.w.capture_current(self.target), self.records)
        self.assertEqual(self.old(), [10, 20])
        self.assertEqual(self.w.parents.call_count, 4)

    def test_parent_disappears_between_snapshot_and_open(self):
        first = dict(self.parents)
        del self.parents[30]
        self.w.parents.side_effect = [first, dict(self.parents)]
        self.native_failure()
        self.assertEqual(self.w.capture_current(self.target), self.records)

    def test_missing_parent_but_fresh_snapshot_has_pid_is_blocked(self):
        self.native_failure()
        with self.assertRaisesRegex(u.UpdateError, '子 PID 20，父 PID 30.*Windows 错误码 87'):
            self.w.capture_current(self.target)

    def test_missing_parent_with_changed_or_missing_child_is_blocked(self):
        self.native_failure()
        for fresh in ({10: 20, 20: 99}, {10: 20}):
            self.w.parents.side_effect = [dict(self.parents), fresh]
            with self.assertRaisesRegex(u.UpdateError, 'Windows 错误码 87'):
                self.w.capture_current(self.target)

    def test_access_denied_is_blocked_even_if_snapshot_lacks_parent(self):
        del self.parents[30]
        self.native_failure(5)
        with self.assertRaisesRegex(u.UpdateError, 'Windows 错误码 5'):
            self.w.capture_current(self.target)
        self.assertEqual(self.w.parents.call_count, 1)
        with self.assertRaisesRegex(u.UpdateError, 'Windows 错误码 5'):
            self.old()
        self.w.close.assert_any_call(10)
        self.w.close.assert_any_call(20)

    def test_ordinary_untyped_error_cannot_be_treated_as_missing(self):
        self.w.open.side_effect = lambda pid: (_ for _ in ()).throw(u.UpdateError('cannot open'))
        with self.assertRaises(u.UpdateError):
            self.w._parent_record(self.records[-1], self.parents)

    def test_reused_outer_pid_is_not_a_parent_even_for_same_image(self):
        self.w.identity.side_effect = lambda h: 999 if h == 30 else {10: 300, 20: 200, 50: 400}[h]
        self.assertEqual(self.w.capture_current(self.target), self.records)
        self.assertEqual(self.old(), [10, 20])
        self.assertNotIn(mock.call(30), self.w.image.call_args_list)

    def test_live_unrecorded_same_image_parent_blocks_helper(self):
        with self.assertRaisesRegex(u.UpdateError, '遗漏'):
            self.old()
        self.w.close.assert_any_call(30)
        self.w.close.assert_any_call(10)
        self.w.close.assert_any_call(20)

    def test_required_process_pid_reuse_is_never_optional(self):
        self.records[0]['created'] = 299
        with self.assertRaisesRegex(u.UpdateError, '身份已变化'):
            self.old()
        self.w.close.assert_any_call(10)

    def test_required_process_already_exited_is_blocked(self):
        self.w.exited.side_effect = lambda h: h == 10
        with self.assertRaisesRegex(u.UpdateError, '身份已变化'):
            self.old()

    def test_required_process_open_failure_is_blocked(self):
        self.w.open.side_effect = lambda pid: (_ for _ in ()).throw(u._ProcessError('open', pid, 87)) if pid == 20 else pid
        with self.assertRaisesRegex(u.UpdateError, 'Windows 错误码 87'):
            self.old()
        self.w.close.assert_any_call(10)

    def test_parent_exits_during_image_lookup(self):
        self.w.exited.side_effect = [False, True]
        self.w.image.side_effect = u.UpdateError('image vanished')
        self.assertIsNone(self.w._parent_record(self.records[-1], self.parents))
        self.w.close.assert_called_once_with(30)

    def test_image_failure_of_live_parent_is_blocked(self):
        self.w.image.side_effect = u.UpdateError('image denied')
        with self.assertRaisesRegex(u.UpdateError, '外层父进程检查.*image denied'):
            self.w._parent_record(self.records[-1], self.parents)
        self.w.close.assert_called_once_with(30)

    def test_self_image_and_incomplete_snapshot_still_block(self):
        self.w.image.side_effect = lambda h: self.helper
        with self.assertRaisesRegex(u.UpdateError, '当前运行'):
            self.w.capture_current(self.target)
        self.w.image.side_effect = lambda h: self.target
        del self.parents[10]
        with self.assertRaisesRegex(u.UpdateError, '快照缺少'):
            self.w.capture_current(self.target)

    def test_parent_chain_cycle_is_rejected(self):
        self.parents[20] = 10
        self.w.identity.side_effect = lambda h: 200
        with self.assertRaisesRegex(u.UpdateError, '循环'):
            self.w.capture_current(self.target)

    def test_partial_native_snapshot_is_not_evidence_of_exit(self):
        w = object.__new__(u._Windows)
        w.k = mock.Mock()
        w.k.CreateToolhelp32Snapshot.return_value = 99
        def first(snapshot, entry):
            entry._obj.th32ProcessID = 10
            entry._obj.th32ParentProcessID = 20
            return True
        w.k.Process32FirstW.side_effect = first
        w.k.Process32NextW.return_value = False
        w.close = mock.Mock()
        with mock.patch.object(u.ctypes, 'get_last_error', return_value=5, create=True):
            with self.assertRaisesRegex(u.UpdateError, '快照不完整'):
                w.parents()
        w.close.assert_called_once_with(99)

    def test_native_open_error_preserves_pid_and_error(self):
        w = object.__new__(u._Windows)
        w.k = mock.Mock()
        w.k.OpenProcess.return_value = None
        with mock.patch.object(u.ctypes, 'get_last_error', return_value=5, create=True):
            with self.assertRaises(u._ProcessError) as caught:
                w.open(36932)
        self.assertEqual((caught.exception.pid, caught.exception.winerror), (36932, 5))


if __name__ == '__main__':
    unittest.main()

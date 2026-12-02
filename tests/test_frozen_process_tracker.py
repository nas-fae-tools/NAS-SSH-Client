"""Process capture races must not weaken ownership checks for live processes."""
import threading
import unittest
from unittest import mock

from verify_frozen_update import TreeTracker


class ProcessCaptureTests(unittest.TestCase):
    def tracker(self, exited):
        tracker = object.__new__(TreeTracker)
        tracker.lock = threading.RLock()
        tracker.records = {(10, 1): {'pid': 10, 'created': 1, 'handle': 100}}
        tracker.w = mock.Mock()
        tracker.w.parents.return_value = {10: 0, 11: 10}
        tracker.w.k.OpenProcess.return_value = 101
        tracker.w.identity.return_value = 2
        tracker.w.exited.side_effect = lambda handle: handle == 101 and exited
        tracker.w.image.side_effect = OSError('Process exited during image lookup')
        return tracker

    def test_exited_child_is_ignored_and_its_handle_is_closed(self):
        tracker = self.tracker(True)
        tracker.tick()
        self.assertEqual(set(tracker.records), {(10, 1)})
        tracker.w.close.assert_called_once_with(101)

    def test_live_child_capture_failure_is_not_ignored(self):
        tracker = self.tracker(False)
        with self.assertRaises(OSError):
            tracker.tick()
        self.assertEqual(set(tracker.records), {(10, 1)})
        tracker.w.close.assert_called_once_with(101)

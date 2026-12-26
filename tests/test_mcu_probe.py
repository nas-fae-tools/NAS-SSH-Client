import datetime as dt
import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'source'))
spec = importlib.util.spec_from_file_location('mcu_probe', ROOT / 'source/remote/mcu_probe.py')
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)
from ssh_core import Session


class McuTests(unittest.TestCase):
    now = dt.datetime(2026, 12, 6, 12, 0).timestamp()
    uptime = 7200
    line = 'mcu_dhx300plus 4-0015: mcu_ver:'

    def test_latest_event_can_be_lower_version(self):
        value = probe.observation('[5.1] ' + self.line + '15\n[7.1] ' + self.line + '13', 'dmesg', self.now, self.uptime, True)
        self.assertEqual(value['version'], 13)

    def test_current_boot_syslog_and_rotation_order(self):
        text = 'Dec  5 14:00:00 nas kernel: [5.1] ' + self.line + '15\nDec  6 10:00:07 nas kernel: [7.1] ' + self.line + '13'
        self.assertEqual(probe.observation(text, 'syslog.1', self.now, self.uptime)['version'], 13)

    def test_old_boot_is_never_current(self):
        self.assertIsNone(probe.observation('Dec  5 14:00:00 nas kernel: [5.1] ' + self.line + '15', 'syslog', self.now, self.uptime))

    def test_iso_timezone_and_malformed_data(self):
        timestamp = dt.datetime.fromtimestamp(self.now - 600).astimezone().isoformat()
        self.assertEqual(probe.observation(timestamp + ' nas kernel: ' + self.line + '15', 'syslog', self.now, self.uptime)['version'], 15)
        for line in ['no timestamp ' + self.line + '15', '[5] another_driver: mcu_ver:15', '[5] ' + self.line + 'not available']:
            self.assertIsNone(probe.observation(line, 'syslog', self.now, self.uptime))

    def test_new_year_syslog(self):
        now = dt.datetime(2027, 1, 1, 0, 10).timestamp()
        value = probe.observation('Dec 31 23:59:59 nas kernel: ' + self.line + '15', 'syslog', now, 7200)
        self.assertEqual(value['version'], 15)

    def test_kernel_cannot_use_future_monotonic_time(self):
        self.assertIsNone(probe.observation('[999999] ' + self.line + '15', 'dmesg', self.now, self.uptime, True))


class DeviceMcuTests(unittest.IsolatedAsyncioTestCase):
    async def device(self, model, mounts="", ups=""):
        from unittest.mock import AsyncMock
        from types import SimpleNamespace
        s = Session('fixture', 'NAS', 'offline-nas', 22, 'tester', 'fixture', None, None)
        s.conn = SimpleNamespace(is_closed=lambda: False)
        sections = {0:'Linux 6.1.0',1:'FIXTURE-SN',5:model,12:'nas',14:'Model name: Fixture CPU',17:mounts,23:ups,26:'OS_VERSION=1.22.1'}
        raw = ''.join('__NSSH38_%d__\n%s\n' % (i, sections.get(i, '')) for i in range(29))
        async def capture(cmd, timeout=25):
            if '__NSSH38_0__' in cmd:
                return raw
            if 'mcu_probe.py' in cmd:
                return '{"version":15,"source":"dmesg","observed_at":"2026-12-06T10:00:05+08:00"}'
            return ''
        s._sudo_capture = AsyncMock(side_effect=capture)
        return await s.get_device_info(), s

    async def test_vault_views_do_not_duplicate_storage_totals(self):
        mounts = """Filesystem Type Size Used Avail Use% Mounted on
/dev/data btrfs 1000 600 400 60% /volume1
/dev/data btrfs 1000 600 400 60% /mnt/@ugvault
/dev/data btrfs 1000 600 400 60% /mnt/@ugvault/hidden folder
/dev/usb ext4 500 25 475 5% /mnt/@usb
/dev/ext ext4 100 30 70 30% /mnt/@ugvault-backup
/dev/sys ext4 300 20 280 7% /overlay"""
        data, _ = await self.device('fixture', mounts)
        self.assertEqual([m['mount'] for m in data['disk_storage_mounts']],
                         ['/volume1', '/mnt/@usb', '/mnt/@ugvault-backup'])
        self.assertEqual((data['disk_storage_total'], data['disk_storage_used']), (1600, 655))
        self.assertEqual(data['disk_system_total'], 300)

    async def test_ups_zero_is_distinct_from_missing_or_null(self):
        import json
        for battery, expected in [(0, '0'), (None, ''), (9.5, '9.5'), ('10 %', '10 %')]:
            with self.subTest(battery=battery):
                ups = json.dumps({'usb_ups_connected': True, 'ups_info': {'battery_capacity': battery}})
                data, _ = await self.device('fixture', ups=ups)
                self.assertTrue(data['ups_connected'])
                self.assertEqual(data['ups_battery'], expected)

    async def test_only_target_model_probes_mcu(self):
        data, s = await self.device('DH4300Plus')
        self.assertEqual(data['mcu_version'], 15)
        self.assertTrue(any('mcu_probe.py' in c.args[0] for c in s._sudo_capture.call_args_list))
        data, s = await self.device('DXP8800 Plus')
        self.assertNotIn('mcu_version', data)
        self.assertFalse(any('mcu_probe.py' in c.args[0] for c in s._sudo_capture.call_args_list))


if __name__ == '__main__':
    unittest.main()

"""Negative cases for the no-catalog recovery path (no block device operations)."""
import json
import sqlite3
import unittest
from contextlib import closing
from test_bcache_multi_volume import PoolRecoveryTest, r


class DeviceOnlyTest(PoolRecoveryTest):
    def setUp(self):
        super().setUp()
        self.fs = ['12345678-1234-1234-1234-123456789001','12345678-1234-1234-1234-123456789002']
        for i, lv in enumerate(self.volumes):
            lv['lv_tags'] = 'rw+' + (self.fs[i//3] if i%3 else 'cache-vg')
        self.mock('run', lambda cmd,*args: self.fs[0 if 'volume1' in args[-1] else 1] if cmd=='blkid' else '100' if cmd=='blockdev' else self.fail(cmd))

    def clear_catalog(self):
        r.DB.unlink()

    def test_empty_missing_and_partial_catalog(self):
        with closing(sqlite3.connect(r.DB)) as con, con:
            con.execute('DELETE FROM cache_volume')
        self.assertEqual([i['target'] for i in r.inventory()], ['/volume3','/volume4'])
        self.assertTrue(all(i['ready'] and i['device_only'] for i in r.inventory()))
        self.clear_catalog()
        for create_empty in (False, True):
            if create_empty:
                r.DB.touch()
            matched=r.inventory()
            self.assertTrue(all(i['ready'] and i['private_target'] and i['device_only'] for i in matched))
            self.assertTrue(all(i['target'] == '' for i in matched))
            self.assertNotEqual(matched[0]['id'], matched[1]['id'])
            self.assertEqual(r.DB.exists(), create_empty)

    def test_stale_or_competing_config_never_overridden(self):
        with closing(sqlite3.connect(r.DB)) as con, con:
            con.execute("UPDATE cache_volume SET lv_uuid='obsolete' WHERE volume_id=1")
        self.assertFalse(any(i['ready'] and i.get('origin','').endswith('/volume1') for i in r.inventory()))
        self.clear_catalog(); self.volumes[2]['lv_tags']='rw+'+self.fs[1]
        self.assertFalse(any(i['ready'] for i in r.inventory()))

    def test_superblock_and_active_device_rejections(self):
        self.clear_catalog(); self.mock('superblock',lambda path,role: dict(self.superblock(path,role),**{'cset.uuid':'other'}) if path.endswith('bdata') else self.superblock(path,role))
        self.assertFalse(any(i['ready'] for i in r.inventory()))
        self.mock('superblock',self.superblock);self.mock('check_start_resources',lambda _:r.require(False,'设备正在使用'))
        self.assertFalse(any(i['ready'] for i in r.inventory()))

    def test_history_must_be_verified_and_current_link_present(self):
        self.clear_catalog(); self.volumes[0]['lv_tags'] += ',rw+old';self.mock('archived_predecessors',lambda *args:False)
        self.assertFalse(r.inventory()[0]['ready']); self.mock('archived_predecessors',lambda *args:True)
        self.assertTrue(r.inventory()[0]['ready']);self.volumes[0]['lv_tags']='rw+old';self.assertFalse(r.inventory()[0]['ready'])

if __name__ == '__main__':
    unittest.main()

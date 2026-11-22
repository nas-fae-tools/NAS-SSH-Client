"""Only simulated devices. Exercise pool sharing and recovery target isolation."""
import importlib.util
import sqlite3
import sys
import tempfile
import types
import unittest
from contextlib import ExitStack, closing
from pathlib import Path
from unittest.mock import patch

helper = Path(__file__).resolve().parents[1] / 'source/remote/bcache_recovery.py'
spec = importlib.util.spec_from_file_location('bcache_recovery', helper)
r = importlib.util.module_from_spec(spec)
with patch.dict(sys.modules, {'fcntl': types.ModuleType('fcntl')} if sys.platform == 'win32' else {}):
    spec.loader.exec_module(r)


class PoolRecoveryTest(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        directory = self.stack.enter_context(tempfile.TemporaryDirectory())
        db = Path(directory).resolve() / 'storage.db'
        self.mock('DB', db)
        self.volumes = []
        self.csets = ['set-one', 'set-two']
        with closing(sqlite3.connect(db)) as con, con:
            con.executescript('''
                CREATE TABLE volume(id,vg_name,lv_name,lv_uuid,mnt_point);
                CREATE TABLE cache_pool(id,vg_name,vg_uuid,cache_version);
                CREATE TABLE cache_volume(id,name,vg_name,lv_uuid,lv_name,cache_pool_id,volume_id,cache_version,mode);
                INSERT INTO cache_pool VALUES(20,'pool_bcache','cache-vg','bcache-v1');
            ''')
            for i in (1,2):
                name = f'volume{i}'
                con.execute('INSERT INTO volume VALUES(?,?,?,?,?)', (i,'pool',name,f'origin{i}',f'/volume{i+2}'))
                con.execute('INSERT INTO cache_volume VALUES(?,?,?,?,?,?,?,?,?)',
                            (10+i,name,'pool_bcache',f'cache{i}',name+'_bdata',20,i,'bcache-v1','writeback'))
                for vg, suffix, uid in [('pool','','origin'), ('pool_bcache','_bmeta','header'), ('pool_bcache','_bdata','cache')]:
                    self.volumes.append(dict(lv_path=f'/dev/{vg}/{name}{suffix}', vg_name=vg,
                        vg_uuid='cache-vg' if suffix else 'origin-vg', lv_name=name+suffix, lv_uuid=uid+str(i)))
        self.mock('devices', lambda: self.volumes)
        self.mock('major_minor', lambda path: next('253:'+str(i) for i,v in enumerate(self.volumes) if v['lv_path']==path))
        self.mock('online_cache', lambda *_: None)
        self.mock('superblock', self.superblock)
        self.mock('run', lambda cmd,*args: '100' if cmd=='blockdev' else self.fail(cmd))
        self.mock('check_start_resources', lambda plan: None)

    def mock(self, name, obj):
        self.stack.enter_context(patch.object(r,name,obj))

    def superblock(self, path, role):
        idx = 0 if 'volume1' in path else 1
        return {'dev.uuid':path, 'cset.uuid':self.csets[idx], 'dev.data.cache_state':'2 [dirty]',
                'dev.data.cache_mode':'1 [writeback]'}

    def test_distinct_offline_sets_can_recover_independently(self):
        a,b = r.inventory()
        self.assertTrue(a['ready'] and b['ready'])
        self.assertNotEqual(a['id'],b['id'])
        self.assertNotEqual(a['revision'],b['revision'])
        self.assertEqual(a['pool_volumes'],2)
        self.assertTrue(set(a['plan']['nums']).isdisjoint(b['plan']['nums']))

    def test_truly_shared_set_never_gets_a_mutating_plan(self):
        self.csets[1] = self.csets[0]
        for start in [True,False]:
            for row in r.inventory(for_start=start):
                self.assertFalse(row['ready'])
                self.assertNotIn('revision', row)
                with self.assertRaisesRegex(ValueError,'同一缓存组'):
                    r.plan_for(row['id'], for_start=start)

    def test_active_sibling_does_not_hide_independent_recovery(self):
        def online(nums, target, mode):
            if target=='/volume3':
                return dict(status='online',cset=self.csets[0],device='/dev/bcache7',dirty='2G',clean=False)
        self.mock('online_cache', online)
        a,b = r.inventory()
        with self.assertRaisesRegex(ValueError,'缓存正在使用'):
            r.plan_for(a['id'])
        self.assertTrue(b['ready'])
        self.csets[1] = self.csets[0]
        a,b = r.inventory()
        self.assertEqual(a['status'],'online')
        self.assertFalse(b['ready'])
        self.assertNotIn('plan',b)


if __name__=='__main__':
    unittest.main()

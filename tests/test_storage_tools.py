"""Storage business regressions. Real Session methods, disposable SSH transcripts."""
import asyncio
import ast
import json
from pathlib import Path
import sys
import time
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "source"))
from ssh_core import Session
from tools_safety import StorageTools, _busy, _context, tool_operation


def response(out="", rc=0, err=""):
    return SimpleNamespace(stdout=out, stderr=err, returncode=rc)


def session():
    s = Session("fixture", "NAS", "offline-nas", 22, "tester", "fixture", None, None)
    s.conn = SimpleNamespace(run=AsyncMock(return_value=response()), is_closed=lambda: False)
    return s


USAGE = """Device size: 100.00GiB
Device unallocated: 0.00B
Data,single: Size:90.00GiB, Used:45.00GiB
Metadata,DUP: Size:2.00GiB, Used:1.00GiB
"""
SNAP = {"vg_name": "vg", "lv_name": "snap", "lv_uuid": "snap-uuid", "origin": "data", "origin_uuid": "origin-uuid", "lv_attr": "swi-a-s---", "devices": "/dev/loop7(0)", "data_percent": "2.00"}
ORIGIN = {"vg_name": "vg", "lv_name": "data", "lv_uuid": "origin-uuid", "origin": "", "lv_attr": "owi-a-----"}
OWNER = {"vg": "vg", "snap": "snap", "lv_uuid": "snap-uuid", "pv_uuid": "pv-uuid", "loop": "/dev/loop7", "image": "/overlay/snap.img", "image_identity": "1:2:1000"}


class ParsingTests(unittest.TestCase):
    def test_standard_capitalization(self):
        d = StorageTools._btrfs_usage(USAGE)
        self.assertEqual(d["data"]["pct"], 50)
        self.assertEqual(d["metadata"]["pct"], 50)

    def test_multiple_profiles_and_whitespace(self):
        d = StorageTools._btrfs_usage(USAGE + "Data, RAID1: size: 10.00GiB, used: 5.00GiB\n")
        self.assertEqual(d["data"]["size"], 100 * 1024**3)
        self.assertEqual(len(d["data"]["profiles"]), 2)

    def test_zero_is_not_unknown_or_filesystem_full(self):
        d = StorageTools._btrfs_usage(USAGE)
        self.assertEqual(d["unalloc"], 0)
        self.assertEqual(d["health"], "advise")
        self.assertIn("不等于", d["warnings"][0])

    def test_unknown_is_not_healthy(self):
        self.assertEqual(StorageTools._btrfs_usage("permission denied")["health"], "unknown")

    def test_bytes_and_invalid_size(self):
        self.assertEqual(StorageTools._btrfs_parse_size("10B"), 10)
        self.assertEqual(StorageTools._btrfs_parse_size("1.5 KiB"), 1536)
        self.assertIsNone(StorageTools._btrfs_parse_size("error"))

    def test_actual_exports_multiline(self):
        rows = StorageTools._parse_exports("/volume1/share\n\t192.168.1.0/24(sync,wdelay,sec=sys,rw)\n/volume2/a <world>(ro,sync)\n")
        self.assertEqual(rows[0]["path"], "/volume1/share")
        self.assertEqual(rows[1]["client"], "*")

    def test_exports_unknown_format_fails(self):
        with self.assertRaises(RuntimeError): StorageTools._parse_exports("ERROR: cannot read exports")

    def test_active_balance_nonzero_exit_is_not_failure(self):
        running = "Balance on '/volume1' is running\n0 out of about 861 chunks balanced (4597 considered), 100% left"
        for rc in (0, 1):
            result = StorageTools._balance_state(rc, running)
            self.assertTrue(result["ok"])
            self.assertEqual(result["state"], "running")
            self.assertEqual(result["progress"], {"done": 0, "total": 861, "pct": 0})
        paused = StorageTools._balance_state(1, running.replace("running", "paused").replace("100%", "58%"))
        self.assertEqual((paused["state"], paused["progress"]["pct"]), ("paused", 42))
        empty = StorageTools._balance_state(1, "Balance on '/volume1' is running\n0 out of about 0 chunks balanced (0 considered), -nan% left")
        self.assertTrue(empty["ok"])
        self.assertIsNone(empty["progress"])
        for code, text in [(2, running), (1, "ERROR: read failed\n" + running), (1, running + "\npermission denied")]:
            self.assertFalse(StorageTools._balance_state(code, text)["ok"])

    def test_no_balance_is_exact(self):
        self.assertEqual(StorageTools._balance_state(1, "No balance found on '/volume1'")["state"], "none")
        self.assertFalse(StorageTools._balance_state(1, "sudo: permission denied")["ok"])
        self.assertFalse(StorageTools._balance_state(1, "ERROR: not btrfs\nNo balance found on x")["ok"])


class ToolTests(unittest.IsolatedAsyncioTestCase):
    async def asyncTearDown(self):
        _busy.clear()

    async def test_precheck_failure_never_cleans(self):
        s = session(); s._sudo_run = AsyncMock(side_effect=RuntimeError("SSH failed"))
        r = await s.snapshot_create("vg", "data", "10G", expected_uuid="origin-uuid")
        self.assertFalse(r["ok"])
        self.assertEqual(s._sudo_run.await_count, 1)
        self.assertTrue(s._sudo_run.call_args.args[0].startswith("lvs "))

    async def test_missing_snapshot_never_removes_fallback_image(self):
        s = session(); s._lv_info = AsyncMock(return_value=None); s._sudo_run = AsyncMock()
        self.assertFalse((await s.snapshot_delete("vg"))["ok"])
        s._sudo_run.assert_not_awaited()

    async def test_loop_exact_path(self):
        s = session(); s._tool_run = AsyncMock(return_value=json.dumps({"loopdevices": [{"name": "/dev/loop1", "back-file": "/overlay/snap.img.old"}, {"name": "/dev/loop7", "back-file": "/overlay/snap.img"}]}))
        self.assertEqual(await s._find_loop_for_img("/overlay/snap.img"), "/dev/loop7")

    def create_fixture(self, fail="", low_space=False):
        s=session();created=False
        async def lv(vg,name):
            return ({**SNAP,"lv_name":"data-snap","origin":"data"} if created else None) if name=="data-snap" else {**ORIGIN,"lv_attr":"-wi-a-----"}
        async def run(command):
            nonlocal created
            if fail and command.startswith(fail): raise RuntimeError("fixture failure")
            if command.startswith("findmnt"): return json.dumps({"filesystems":[{"source":"/dev/sda1","fstype":"ext4","target":"/overlay"}]})
            if command.startswith("lsblk"):return "sda1\nsda\n"
            if command.startswith("df"):return "Avail\n"+str(1 if low_space else 100*1024**3)
            if command.startswith("losetup --find"):return "/dev/loop7\n"
            if command.startswith("lvcreate"):created=True
            return ""
        s._tool_run=AsyncMock(side_effect=run);s._sudo_run=AsyncMock(return_value=response())
        s._lv_info=AsyncMock(side_effect=lv);s._pv_info=AsyncMock(return_value={"pv_uuid":"pv-uuid","vg_name":"vg","pv_used":"0"})
        async def image(action,**kw):
            if action=="resolve":return {"parent":"/overlay","directory_id":"1:1","name":"snap.img"}
            if action=="allocate":
                if fail=="fallocate":raise OSError("fixture preallocation error")
                return {"image":OWNER["image"],"image_identity":OWNER["image_identity"],"directory_id":"1:1"}
            return {"ok":True}
        s._read_owner=AsyncMock(return_value=None);s._image_op=AsyncMock(side_effect=image);s._check_loop=AsyncMock()
        return s

    async def test_create_reserves_space_pins_new_pv_and_records_uuid(self):
        s=self.create_fixture();r=await s.snapshot_create("vg","data","10G",expected_uuid="origin-uuid")
        self.assertTrue(r["ok"],r)
        commands=[c.args[0] for c in s._tool_run.call_args_list]
        self.assertEqual(s._image_op.await_args_list[1].kwargs["size"],11 * 1024**3)
        self.assertIn("lvcreate -s -n data-snap -L 10G vg/data /dev/loop7",commands)
        self.assertTrue(any("snap-uuid" in c and "pv-uuid" in c for c in commands))

    async def test_snapshot_space_reserves_metadata_and_system_headroom(self):
        s = session()
        for free in (0, 1, 2 * 1024**3, 8_900_000_000, 11 * 1024**3):
            s._sudo_run = AsyncMock(return_value=response(f"Available\n{free}\n"))
            info = await s.snapshot_space()
            self.assertEqual(info["overlay_limit_bytes"], max(0, free - 2 * 1024**3))
        s._sudo_run = AsyncMock(return_value=response("Avail\n8.9G"))
        self.assertFalse((await s.snapshot_space())["ok"])

    async def test_missing_overlay_does_not_hide_lvm_topology(self):
        s = session()
        s._sudo_capture_rc = AsyncMock(return_value=(0, "vg|80G|20G"))
        s._sudo_capture = AsyncMock(return_value="")
        s._sudo_run = AsyncMock(side_effect=[response("vg|data|60G||-wi-a-----|"), response("", 1, "no such directory")])
        info = await s.get_lvm_info()
        self.assertTrue(info["ok"])
        self.assertIsNone(info["overlay_limit_bytes"])
        self.assertEqual(info["vgs"][0]["lvs"][0]["name"], "data")

    async def test_create_rechecks_resolved_path_without_writing_if_space_shrank(self):
        s = self.create_fixture()
        previous = s._tool_run.side_effect
        async def run(command):
            if command.startswith("df "):
                self.assertIn("/overlay", command)
                return "Avail\n" + str(12 * 1024**3 - 1)
            return await previous(command)
        s._tool_run.side_effect = run
        result = await s.snapshot_create("vg", "data", "10G", "/overlay/snap.img", expected_uuid="origin-uuid")
        self.assertFalse(result["ok"])
        self.assertIn("系统盘空间不足", result["msg"])
        s._sudo_run.assert_not_awaited()

    async def test_running_balance_prevents_duplicate_start(self):
        s = session()
        s._sudo_run = AsyncMock(return_value=response("Balance on '/volume1' is running", 1))
        result = await s.btrfs_balance_start("/volume1", 1)
        self.assertIn("已有 balance", result["msg"])
        self.assertEqual(s._sudo_run.await_count, 1)

    async def test_create_capacity_precheck_no_mutation(self):
        s=self.create_fixture(low_space=True);r=await s.snapshot_create("vg","data","10G",expected_uuid="origin-uuid")
        self.assertFalse(r["ok"]);s._sudo_run.assert_not_awaited()

    async def test_create_reservation_failure_never_reopens_or_removes_by_name(self):
        s=self.create_fixture(fail="fallocate");s._find_loop_for_img=AsyncMock(return_value="")
        r=await s.snapshot_create("vg","data","10G",expected_uuid="origin-uuid");self.assertFalse(r["ok"])
        commands=[c.args[0] for c in s._tool_run.call_args_list]
        self.assertIn("preallocation error",r["msg"])
        self.assertFalse(any(c.startswith(("losetup", "rm ", "vgextend")) for c in commands))
        self.assertFalse(any(c.startswith("lvremove") for c in commands))

    async def test_loop_ambiguous_fails(self):
        s = session(); s._tool_run = AsyncMock(return_value=json.dumps({"loopdevices": [{"name": "/dev/loop1", "back-file": "/a"}, {"name": "/dev/loop7", "back-file": "/a"}]}))
        with self.assertRaises(RuntimeError): await s._find_loop_for_img("/a")

    async def test_padded_loop_device_number_preserves_identity_checks(self):
        s = session()
        row = {'name': OWNER['loop'], 'back-file': OWNER['image'],
               'back-ino': 2, 'back-maj:min': '       0:1  '}
        s._image_op = AsyncMock()
        s._tool_run = AsyncMock(return_value=json.dumps({'loopdevices': [row]}))
        await s._check_loop(OWNER)
        s._image_op.assert_awaited_once_with('verify', **OWNER)
        s._image_op.reset_mock()
        for rows in ([dict(row, **{'back-maj:min': '       0:2  '})],
                     [dict(row, **{'back-ino': 3})],
                     [row, dict(row, name='/dev/loop8', **{'back-file': '/another/path'})]):
            s._tool_run.return_value = json.dumps({'loopdevices': rows})
            with self.assertRaisesRegex(RuntimeError, '不匹配'):
                await s._check_loop(OWNER)
        s._image_op.assert_not_awaited()

    async def test_mount_command_failure_is_unknown(self):
        s = session(); s._sudo_run = AsyncMock(return_value=response("", 1, "lsblk failed"))
        with self.assertRaises(RuntimeError): await s._is_lv_mounted("vg", "data")

    async def test_mount_nested_children(self):
        s = session(); s._tool_run = AsyncMock(return_value=json.dumps({"blockdevices": [{"name":"dm-1", "mountpoints":[None], "children":[{"name":"dm-2", "mountpoints":["/volume1"]}]}]}))
        self.assertEqual(await s._is_lv_mounted("vg", "data"), (True, "/volume1"))

    async def test_cleanup_requires_owner(self):
        s = session(); s._sudo_run = AsyncMock()
        with self.assertRaises(RuntimeError): await s._snapshot_cleanup("vg", "", "/overlay/snap.img")
        s._sudo_run.assert_not_awaited()

    def cleanup_fixture(self):
        s=session();s._read_owner=AsyncMock(return_value=OWNER);s._lv_info=AsyncMock(return_value=None)
        s._check_loop=AsyncMock();s._image_op=AsyncMock();s._find_loop_for_img=AsyncMock(return_value="")
        s._pv_info=AsyncMock(side_effect=[{"pv_uuid":"pv-uuid","vg_name":"vg","pv_used":"0"},
                                          {"pv_uuid":"pv-uuid","vg_name":"","pv_used":"0"}])
        s._tool_run=AsyncMock(return_value="")
        return s

    async def test_cleanup_checks_references_before_mutation(self):
        s = self.cleanup_fixture()
        s._pv_info=AsyncMock(return_value={"pv_uuid":"pv-uuid", "vg_name":"vg", "pv_used":"4096"})
        with self.assertRaises(RuntimeError): await s._snapshot_cleanup("vg", OWNER["loop"], OWNER["image"], owner=OWNER)
        s._tool_run.assert_not_awaited();s._image_op.assert_not_awaited()

    async def test_cleanup_rejects_replaced_image(self):
        s=self.cleanup_fixture();s._check_loop.side_effect=RuntimeError('other inode')
        with self.assertRaises(RuntimeError):await s._snapshot_cleanup("vg", OWNER["loop"], OWNER["image"], owner=OWNER)
        s._tool_run.assert_not_awaited();s._image_op.assert_not_awaited()

    async def test_cleanup_stops_on_vgreduce_failure(self):
        s=self.cleanup_fixture();s._tool_run.side_effect=RuntimeError('still in use')
        with self.assertRaises(RuntimeError):await s._snapshot_cleanup("vg",OWNER["loop"],OWNER["image"],owner=OWNER)
        s._tool_run.assert_awaited_once_with('vgreduce vg /dev/loop7');s._image_op.assert_not_awaited()

    async def test_cleanup_happy_path_identity_checked_each_stage(self):
        s=self.cleanup_fixture()
        await s._snapshot_cleanup("vg",OWNER["loop"],OWNER["image"],"snap",owner=OWNER)
        commands=[c.args[0] for c in s._tool_run.call_args_list]
        self.assertEqual([c.split()[0] for c in commands],["vgreduce","pvremove","losetup","python3"])
        self.assertEqual(s._check_loop.await_count,3)
        s._image_op.assert_awaited_once_with('remove', **OWNER)

    async def test_legacy_delete_preserves_unowned_resources(self):
        s=session();s._lv_info=AsyncMock(side_effect=[SNAP,None]);s._snapshot_owner=AsyncMock(return_value=None);s._tool_run=AsyncMock(return_value="")
        key=s._snapshot_binding('vg','snap','snap-uuid','data','origin-uuid',None)
        r=await s.snapshot_delete("vg","snap",binding=key)
        self.assertTrue(r["ok"],r);self.assertTrue(r["warning"])
        s._tool_run.assert_awaited_once();self.assertTrue(s._tool_run.await_args.args[0].endswith("&& lvremove -y vg/snap"))

    async def test_binding_rejects_reused_snapshot_origin_owner_and_crossed_loop(self):
        key = StorageTools._snapshot_binding('vg','snap','snap-uuid','data','origin-uuid',OWNER)
        for info, owner in [({**SNAP,'lv_uuid':'replacement'},OWNER),({**SNAP,'origin_uuid':'other'},OWNER),
                            (SNAP,None),(SNAP,{**OWNER,'image':'/overlay/snap-1.img'}),
                            ({**SNAP,'devices':'/dev/loop8(0)'},OWNER),
                            ({**SNAP,'devices':'/dev/loop7(0),/dev/loop8(0)'},OWNER)]:
            s=session();s._lv_info=AsyncMock(return_value=info);s._read_owner=AsyncMock(return_value=owner)
            s._tool_run=AsyncMock();s._validate_owner=AsyncMock()
            self.assertFalse((await s.snapshot_delete('vg','snap',binding=key))['ok'])
            s._tool_run.assert_not_awaited();s._validate_owner.assert_not_awaited()

    async def test_cleanup_never_accepts_another_record_or_a_recreated_snapshot(self):
        for record,existing in [(None,None),({**OWNER,'loop':'/dev/loop2'}, None),(OWNER,SNAP)]:
            s=self.cleanup_fixture();s._read_owner.return_value=record;s._lv_info.return_value=existing
            with self.assertRaises(RuntimeError): await s._snapshot_cleanup('vg',OWNER['loop'],OWNER['image'],owner=OWNER)
            s._image_op.assert_not_awaited();s._tool_run.assert_not_awaited()

    async def test_unmounted_volume_same_vg_and_unsupported_storage_never_allocate(self):
        for mount,backing,fs in [('/', 'sda1', 'ext4'),('/volume2','vg-data','ext4'),('/volume2','sda1','btrfs')]:
            s=self.create_fixture();s._image_op=AsyncMock(return_value={'parent':'/volume2','name':'snap.img','directory_id':'1:2'})
            s._tool_run=AsyncMock(side_effect=[json.dumps({'filesystems':[{'source':'/dev/sda1','fstype':fs,'target':mount}]}),backing])
            result=await s.snapshot_create('vg','data',img_path='/volume2',expected_uuid='origin-uuid')
            self.assertFalse(result['ok']);s._image_op.assert_awaited_once_with('resolve',path='/volume2')

    async def test_loop_requires_matching_device_inode_and_unique_mapping(self):
        row={'name':'/dev/loop7','back-ino':2,'back-maj:min':'0:1','back-file':OWNER['image']}
        s=session();s._image_op=AsyncMock()
        for rows in [[{**row,'back-ino':3}],[{**row,'back-maj:min':'0:2'}],[row,{**row,'name':'/dev/loop8'}]]:
            s._tool_run=AsyncMock(return_value=json.dumps({'loopdevices':rows}))
            with self.assertRaises(RuntimeError):await s._check_loop(OWNER)
        s._image_op.assert_not_awaited()
        s._tool_run=AsyncMock(return_value=json.dumps({'loopdevices':[row]}))
        await s._check_loop(OWNER);s._image_op.assert_awaited_once_with('verify', **OWNER)

    async def test_restore_rejects_unknown_origin(self):
        s=session();s._lv_info=AsyncMock(side_effect=[SNAP,None]);s._sudo_run=AsyncMock()
        self.assertFalse((await s.snapshot_restore("vg","snap"))["ok"]);s._sudo_run.assert_not_awaited()

    async def test_restore_mount_error_never_launches(self):
        s=session();s._lv_info=AsyncMock(side_effect=[SNAP,ORIGIN]);s._is_lv_mounted=AsyncMock(side_effect=RuntimeError("mount unknown"));s._sudo_run=AsyncMock()
        self.assertFalse((await s.snapshot_restore("vg","snap"))["ok"]);s._sudo_run.assert_not_awaited()

    async def test_restore_rejects_full_snapshot(self):
        s=session();s._lv_info=AsyncMock(return_value={**SNAP,"data_percent":"100.00"});s._sudo_run=AsyncMock()
        self.assertFalse((await s.snapshot_restore("vg","snap"))["ok"]);s._sudo_run.assert_not_awaited()

    async def test_merging_snapshot_is_not_deleted_or_restarted(self):
        s=session();s._lv_info=AsyncMock(return_value={**SNAP,"lv_attr":"Swi-a-s---"});s._sudo_run=AsyncMock()
        self.assertFalse((await s.snapshot_delete("vg","snap"))["ok"])
        self.assertFalse((await s.snapshot_restore("vg","snap"))["ok"])
        s._sudo_run.assert_not_awaited()

    async def test_balance_pending_launch_is_not_submitted_twice(self):
        s=session();s.balance_jobs["/volume1"]={"id":"pending","root":"/tmp/pending","token":s.tool_token}
        s._sudo_run=AsyncMock(side_effect=[response("No balance found on '/volume1'",1),response("pending")])
        self.assertFalse((await s.btrfs_balance_start("/volume1",10))["ok"])
        self.assertEqual(s._sudo_run.await_count,2)

    async def test_restore_unknown_dm_never_cleans(self):
        s=session();s._lv_info=AsyncMock(return_value=ORIGIN);s._tool_run=AsyncMock(return_value="0 100 error");s._snapshot_cleanup=AsyncMock()
        job={"started_at":time.time(),"vg":"vg","origin":"data","origin_uuid":"origin-uuid","device":"vg-data","snap":"snap","owner":OWNER,"root":"/tmp/test","task":{}}
        await s._watch_restore_merge(job)
        self.assertEqual(job["status"],"error");s._snapshot_cleanup.assert_not_awaited()

    async def test_restore_requires_command_success_and_snapshot_absence(self):
        s=session();s._lv_info=AsyncMock(side_effect=[ORIGIN,SNAP]);s._tool_run=AsyncMock(side_effect=["0 100 linear","0"]);s._snapshot_cleanup=AsyncMock()
        job={"started_at":time.time(),"vg":"vg","origin":"data","origin_uuid":"origin-uuid","device":"vg-data","snap":"snap","owner":OWNER,"root":"/tmp/test","task":{}}
        await s._watch_restore_merge(job)
        self.assertEqual(job["status"],"error");s._snapshot_cleanup.assert_not_awaited()

    async def test_restore_confirmed_completion(self):
        s=session();s._lv_info=AsyncMock(side_effect=[ORIGIN,None]);s._tool_run=AsyncMock(side_effect=["0 100 linear","0"]);s._snapshot_cleanup=AsyncMock()
        job={"started_at":time.time(),"vg":"vg","origin":"data","origin_uuid":"origin-uuid","device":"vg-data","snap":"snap","owner":OWNER,"root":"/tmp/test","task":{}}
        await s._watch_restore_merge(job)
        self.assertEqual(job["status"],"done");s._snapshot_cleanup.assert_awaited_once()

    async def test_duplicate_mutation_rejected_across_sessions(self):
        a,b=session(),session();gate=asyncio.Event();started=asyncio.Event()
        @tool_operation(mutating=True)
        async def op(self):started.set();await gate.wait();return {"ok":True}
        task=asyncio.create_task(op(a));await started.wait()
        self.assertTrue((await op(b))["busy"]);gate.set();self.assertTrue((await task)["ok"])

    async def test_connection_change_prevents_next_command(self):
        s=session();old=s.conn
        @tool_operation(mutating=True)
        async def op(self):
            await self._sudo_run("first");self.conn=SimpleNamespace(run=AsyncMock());await self._sudo_run("second");return {"ok":True}
        self.assertFalse((await op(s))["ok"]);self.assertEqual(old.run.await_count,1);s.conn.run.assert_not_awaited()

    async def test_timeout_is_unknown(self):
        s=session()
        @tool_operation(mutating=True,timeout=.01)
        async def op(self):await asyncio.sleep(1)
        result=await op(s)
        self.assertFalse(result["ok"]);self.assertEqual(result["task"]["status"],"unknown")

    async def test_snapshot_cow_tracks_lvs_without_full_probe(self):
        s = session()
        def output(pct, snap=''):
            return response(f"vg|data|60G||-wi-a-----||origin-id|\nvg|s1|6G|data|swi-a-s---|{pct}|snap-id|{snap}\n")
        s._sudo_run = AsyncMock(side_effect=[output('0.00'), output('0.00', '12.34'), output('67.89'),
                                                output(''), output('100.00'), response('', 1, 'lvs failed')])
        for value in ['0.00', '12.34', '67.89', None, '100.00']:
            result = await s.snapshot_usage()
            self.assertTrue(result['ok'])
            self.assertEqual([(r['lv_uuid'], r['data_percent']) for r in result['snaps']], [('snap-id', value)])
        self.assertFalse((await s.snapshot_usage())['ok'])
        self.assertEqual(s._sudo_run.await_count, 6)
        for call in s._sudo_run.await_args_list:
            self.assertIn('lvs --noheadings', call.args[0])
            self.assertIn('snap_percent', call.args[0])

    async def test_legacy_lvs_data_percent_and_full_probe_agree(self):
        s = session()
        s._sudo_capture_rc = AsyncMock(return_value=(0, 'vg|100G|40G'))
        s._sudo_capture = AsyncMock(return_value='')
        s._is_lv_mounted = AsyncMock(return_value=(True, []))
        s.snapshot_space = AsyncMock(return_value={'ok':True, 'overlay_free':'8G', 'overlay_limit_bytes':6000000000})
        legacy = [response('',1,'Unrecognised field: snap_percent'),
                  response('vg|data|60G||-wi-a-----||origin-id\nvg|s1|6G|data|swi-a-s---|21.85|snap-id')]
        s._read_owner = AsyncMock(return_value=None)
        s._sudo_run = AsyncMock(side_effect=legacy * 2)
        probe = await s.get_lvm_info()
        live = await s.snapshot_usage()
        self.assertTrue(probe['ok'], probe)
        self.assertEqual(probe['snaps'][0]['data_percent'], '21.85')
        self.assertEqual(live['snaps'][0]['data_percent'], '21.85')
        self.assertEqual(live['snaps'][0]['lv_uuid'], probe['snaps'][0]['lv_uuid'])
        self.assertEqual(s._is_lv_mounted.await_count, 1)

    async def test_balance_rejects_coerced_values_and_changed_mount(self):
        s = session()
        s._sudo_run = AsyncMock(return_value=response("No balance found on '/volume1'", 1))
        for value in (True, '', None, -1, 101, 1.9, '5'):
            self.assertFalse((await s.btrfs_balance_start('/volume1', value))['ok'])
        s._sudo_run.assert_not_awaited()
        s._btrfs_volume_pairs = AsyncMock(return_value=[('/dev/dm-2','/volume1')])
        self.assertFalse((await s.btrfs_balance_start('/volume1', 0, device='/dev/dm-1'))['ok'])
        self.assertEqual(s._sudo_run.await_count, 1)

    async def test_balance_cancel_does_not_forget_pending_launcher(self):
        s = session()
        s.balance_jobs['/volume1'] = {'id':'job','root':'/tmp/job','token':s.tool_token,'device':'/dev/dm-1'}
        s._sudo_run = AsyncMock(side_effect=[response("No balance found on '/volume1'",1), response('pending')])
        result = await s.btrfs_balance_cancel('/volume1','job')
        self.assertFalse(result['ok'])
        self.assertEqual(result['state'], 'starting')
        self.assertEqual(s.balance_jobs['/volume1']['id'], 'job')
        self.assertEqual(s._sudo_run.await_count, 2)

    async def test_balance_cancel_checks_original_job_device_and_exit(self):
        for task, device, exit_code in [('other', '1', 'pending'), ('job','2','pending'), ('job','1','0'), ('job','1','pending')]:
            s = session()
            s.balance_jobs['/volume1'] = {'id':'job','root':'/tmp/job','token':s.tool_token,'device':'/dev/dm-1'}
            running = response("Balance on '/volume1' is running\n0 out of about 861 chunks balanced (0 considered), 100% left",1)
            s._sudo_run = AsyncMock(side_effect=[running, response(exit_code), response()])
            s._btrfs_volume_pairs = AsyncMock(return_value=[('/dev/dm-'+device,'/volume1')])
            result = await s.btrfs_balance_cancel('/volume1', task)
            if task != 'job' or device != '1' or exit_code != 'pending':
                self.assertFalse(result['ok'])
                self.assertEqual(s._sudo_run.await_count, 2)
            else:
                self.assertEqual(result['state'], 'cancelling')
                self.assertIn('btrfs balance cancel', s._sudo_run.await_args.args[0])
                s._sudo_run = AsyncMock(side_effect=[response("No balance found on '/volume1'",1), response('1'), response('balance canceled')])
                self.assertEqual((await s.btrfs_balance_status('/volume1'))['state'], 'cancelled')

    async def test_cancel_preserves_authentication_failure(self):
        s=session();s._sudo_run=AsyncMock(return_value=response("",1,"sudo: permission denied"))
        r=await s.btrfs_balance_cancel("/volume1")
        self.assertFalse(r["ok"]);self.assertEqual(s._sudo_run.await_count,1)

    async def test_status_never_reads_stale_log_on_error(self):
        s=session();s.balance_jobs["/volume1"]={"id":"old","root":"/tmp/old","token":s.tool_token};s._sudo_run=AsyncMock(return_value=response("",1,"not a btrfs filesystem"))
        self.assertFalse((await s.btrfs_balance_status("/volume1"))["ok"]);self.assertEqual(s._sudo_run.await_count,1)

    async def test_done_requires_current_job_exit_code(self):
        s=session();s.balance_jobs["/volume1"]={"id":"current","root":"/tmp/current","token":s.tool_token}
        s._sudo_run=AsyncMock(side_effect=[response("No balance found on '/volume1'",1),response("0"),response("Done, had to relocate 3 out of 9 chunks")])
        result=await s.btrfs_balance_status("/volume1")
        self.assertEqual(result["state"],"done");self.assertEqual(result["task_id"],"current")

    async def test_start_refuses_unknown_status(self):
        s=session();s._sudo_run=AsyncMock(return_value=response("",1,"permission denied"))
        self.assertFalse((await s.btrfs_balance_start("/volume1",10))["ok"]);self.assertEqual(s._sudo_run.await_count,1)

    async def test_all_unreadable_overview_is_unknown(self):
        s=session();s._btrfs_volume_pairs=AsyncMock(return_value=[("/dev/dm-1","/volume1")]);s._sudo_run=AsyncMock(return_value=response("",1,"unavailable"))
        result=await s.get_btrfs_overview()
        self.assertEqual(result["volumes"][0]["health"],"unknown")

    def volume_fixture(self,count=100,cg="1:name=systemd:/system.slice/demo.service",missing=False):
        s=session()
        async def run(cmd):
            if cmd.startswith("command -v fuser"):return response("" if missing else "/usr/bin/fuser",127 if missing else 0)
            if cmd.startswith("findmnt -J"):return response(json.dumps({"filesystems":[{"target":"/volume1","source":"/dev/dm-1","maj:min":"253:1"}]}))
            if "LC_ALL=C fuser -m" in cmd:return response(" ".join(str(1000+i) for i in range(count)),0 if count else 1)
            if cmd.startswith("for p in "):
                ids=cmd.split(";",1)[0].removeprefix("for p in ").split()
                return response("".join(f"PID:{p}\ndemo\nCGROUP\n{cg}\nEND\n" for p in ids))
            return response()
        s._sudo_run=AsyncMock(side_effect=run)
        return s

    async def test_scan_all_100_cgroup_v1_pids(self):
        result=await self.volume_fixture().volume_occupants("/volume1")
        self.assertTrue(result["ok"]);self.assertTrue(result["complete"])
        self.assertEqual(result["total"],100);self.assertEqual(result["services"][0]["count"],100)

    async def test_scan_missing_home_warning_does_not_hide_results(self):
        for count in (0, 3):
            s = self.volume_fixture(count)
            run = s._sudo_run.side_effect
            async def warned(cmd):
                result = await run(cmd)
                result.stderr = 'Could not chdir to home directory /home/test: No such file or directory\n' + result.stderr
                return result
            s._sudo_run.side_effect = warned
            result = await s.volume_occupants('/volume1')
            self.assertTrue(result['ok'], result)
            self.assertEqual(result['total'], count)
            self.assertTrue(result['complete'])

    async def test_denied_home_prefix_and_fuser_access_flags(self):
        startup = ('Could not chdir to home directory /home/user120: Permission denied\r\n'
                   'bash: /home/user120/.bashrc: Permission denied\r\n'
                   '/bin/bash: /home/user120/.bashrc: Permission denied\r\n')
        for channel in ('stdout','stderr'):
            for count in (0, 33):
                s = self.volume_fixture(count)
                run = s._sudo_run.side_effect
                async def wrapped(cmd):
                    r = await run(cmd)
                    if count and 'fuser -m' in cmd:
                        r.stderr = '/volume1:           ecececcccceccccceeeecccecccecceeeee\n'
                    setattr(r,channel,startup+getattr(r,channel))
                    return r
                s._sudo_run.side_effect = wrapped
                result = await s.volume_occupants('/volume1')
                self.assertTrue(result['ok'] and result['complete'],result)
                self.assertEqual(result['inspected'],count)
        for error in ('/bin/bash: /root/.bashrc: Permission denied','sudo: permission denied',
                      'fuser: /volume1: Permission denied','/volume10: ece','fuser: Input/output error'):
            s = self.volume_fixture(1)
            original = s._sudo_run.side_effect
            async def failed(cmd):
                r = await original(cmd)
                if 'fuser -m' in cmd:r.stderr = startup + error
                return r
            s._sudo_run.side_effect = failed
            result=await s.volume_occupants('/volume1')
            self.assertFalse(result['ok'],result)
            self.assertIn(error,result['msg']);self.assertNotIn('Could not chdir',result['msg'])

    async def test_missing_home_warning_keeps_real_fuser_errors(self):
        for rc, error in [(1, 'fuser: Permission denied'), (2, ''), (1, 'fuser: cannot open /proc/1')]:
            s = self.volume_fixture(0)
            run = s._sudo_run.side_effect
            async def failed(cmd):
                if 'LC_ALL=C fuser -m' in cmd:
                    return response('', rc, 'Could not chdir to home directory /home/test: No such file or directory\n' + error)
                return await run(cmd)
            s._sudo_run.side_effect = failed
            result = await s.volume_occupants('/volume1')
            self.assertFalse(result['ok'], result)

    async def test_missing_home_on_stdout_with_cr_does_not_become_a_pid(self):
        s = self.volume_fixture(3)
        run = s._sudo_run.side_effect
        async def warned(cmd):
            result = await run(cmd)
            if 'LC_ALL=C fuser -m' in cmd:
                result.stdout = 'Could not chdir to home directory /home/test001: No such file or directory\r\r\n' + result.stdout
            return result
        s._sudo_run.side_effect = warned
        result = await s.volume_occupants('/volume1')
        self.assertTrue(result['ok'], result)
        self.assertEqual(result['services'][0]['pids'], [1000, 1001, 1002])

    async def test_scan_v2_and_docker(self):
        result=await self.volume_fixture(1,"0::/system.slice/docker-"+"a"*64+".scope").volume_occupants("/volume1")
        self.assertEqual(len(result["containers"]),1);self.assertEqual(result["services"],[])

    async def test_missing_fuser_is_failure(self):
        result=await self.volume_fixture(missing=True).volume_occupants("/volume1")
        self.assertFalse(result["ok"])

    async def test_scan_limit_is_explicit(self):
        result=await self.volume_fixture(4100).volume_occupants("/volume1")
        self.assertTrue(result["truncated"]);self.assertFalse(result["complete"]);self.assertEqual(result["total"],4100)

    async def test_unreadable_process_marks_incomplete(self):
        result=await self.volume_fixture(1,"").volume_occupants("/volume1")
        self.assertFalse(result["complete"])

    async def test_stop_rejects_changed_mount_and_expired_scan(self):
        s=self.volume_fixture(1);scan=await s.volume_occupants("/volume1");s._sudo_run.reset_mock()
        result=await s.volume_service_ctl("demo.service","stop","/volume2",scan["scan_id"])
        self.assertFalse(result["ok"])
        self.assertFalse(any("systemctl stop" in c.args[0] for c in s._sudo_run.call_args_list))

    async def test_stop_protected_unit(self):
        s=session();s._sudo_run=AsyncMock()
        self.assertFalse((await s.volume_service_ctl("ssh.service","stop"))["ok"]);s._sudo_run.assert_not_awaited()

    async def test_nfs_stop_is_scoped_and_records_recovery_first(self):
        s=session();entry={"path":"/volume1/share","client":"192.168.1.0/24","options":"rw,sync"}
        s.volume_scans["scan"]={"mount":"/volume1","device":"253:1","scanned_at":time.time(),"complete":True,"services":[],"sessions":[],"nfs":{"entries":[entry]}}
        s.volume_recovery=AsyncMock(return_value=[]);events=[]
        async def save(record):events.append(("save",dict(record)))
        async def run(cmd):events.append(("run",cmd));return "253:1" if cmd.startswith("findmnt") else ""
        s._save_recovery=save;s._tool_run=run
        self.assertTrue((await s.volume_service_ctl("nfs:exports","stop","/volume1","scan"))["ok"])
        commands=[value for kind,value in events if kind=="run"]
        self.assertIn("exportfs -u 192.168.1.0/24:/volume1/share",commands)
        self.assertFalse(any(" -ua" in cmd or " -ra" in cmd for cmd in commands))
        self.assertEqual(events[1][0],"save")

    async def test_failed_recovery_keeps_record(self):
        s=session();s.volume_recovery=AsyncMock(return_value=[{"unit":"demo.service"}]);s._tool_run=AsyncMock(side_effect=RuntimeError("start failed"))
        self.assertFalse((await s.volume_service_ctl("demo.service","start"))["ok"])
        self.assertFalse(any(c.args[0].startswith("rm ") for c in s._tool_run.call_args_list))

    async def test_api_business_envelope_and_token(self):
        from aiohttp import web
        tree=ast.parse((ROOT/'source/main.py').read_text('utf-8-sig'))
        selected=[n for n in tree.body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef)) and n.name in ('_tool_session','json_tool','json_err','api_snapshot_delete')]
        s=session();s.snapshot_delete=AsyncMock(return_value={"ok":False,"msg":"failed","steps":["kept"]})
        ns={"web":web,"get_session":lambda sid:s}
        exec(compile(ast.Module(body=selected,type_ignores=[]),'<tool-api>','exec'),ns)
        r=await ns['api_snapshot_delete'](SimpleNamespace(query={"sid":"fixture","vg":"vg","snap":"snap","token":s.tool_token}))
        data=json.loads(r.text);self.assertFalse(data['ok']);self.assertEqual(data['data']['steps'],['kept'])
        s.snapshot_delete.reset_mock()
        r=await ns['api_snapshot_delete'](SimpleNamespace(query={"sid":"fixture","vg":"vg","snap":"snap","token":"old"}))
        self.assertEqual(r.status,409);s.snapshot_delete.assert_not_awaited()


if __name__ == '__main__': unittest.main()

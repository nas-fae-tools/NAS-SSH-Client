"""Run with python -m unittest discover -s tests -p test_wake_tool.py."""
import asyncio
import hashlib
import os
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch, mock_open
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'source'))
import wake_tool as tool
from remote import wake_monitor as remote

STAMP = '2026-12-15 18:06:36.903 '
MSG = '[abc-0001] [sdb] 确认唤醒 | 文件管理（filemgr_serv.service） | 原因：加载缩略图'


class WakeReport(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.plain = self.root / 'wake.log'
        self.evidence = self.root / 'evidence.jsonl'
        for attr, value in [('ROOT', self.root), ('PROGRAM', self.root / 'program'), ('PID', self.root / 'pid')]:
            mock = patch.object(remote, attr, value)
            mock.start()
            self.addCleanup(mock.stop)

    def test_service_app_timeline_separate_from_wake_and_uid(self):
        automatic=['[服务启停] 已停止 · SMB 名称服务（nmbd.service） · systemd',
                   '[服务启停] 已启动 · avahi-daemon.service · systemd',
                   '[应用中心] 已停止 · 网盘工具（com.ugreen.netdisk） · 应用状态']
        changes=['[服务启停] systemctl stop nmbd.service · 命令记录，结果以系统状态为准',
                 '[应用中心] 已停用 · 网盘工具 · 操作日志']
        lines=[]
        for category,origin,text in zip(('service','service','app','service','app'),('systemd','systemd','app_serv','sudo','log_serv'),automatic+changes):
            if text in automatic:self.assertIsNone(remote.entry(STAMP+text,{}))
            else:self.assertEqual(remote.entry(STAMP+text,{})['kind'],category)
            lines.append(json.dumps(dict(time='2026-12-16T13:21:13.256+08:00',kind=category,message=text,
                                        data={'source':origin,'command':'never returned','trigger_uid':'1004'})))
        lines.append(json.dumps(dict(time='2026-12-16T13:21:13.256+08:00',kind='service',message=changes[0],data={'source':'systemd'})))
        prefix='13:21:13.256 · 首笔前 31.6 秒 · '
        lines.append(json.dumps(dict(time='2026-12-16T13:22:02.067+08:00',kind='event',message=MSG,
                    data={'nearby_changes':[prefix+v for v in automatic+changes]+[None],'id':'abcdef1234-0001'})))
        self.evidence.write_text('\n'.join(lines)+'\n',encoding='utf8')
        page=remote.page('evidence',0,'');rows=page['rows']
        self.assertEqual([r['kind'] for r in rows],['wake','app','service'])
        self.assertEqual(rows[0]['nearby'],[prefix+v for v in changes])
        self.assertEqual((page['total'],page['skipped']),(3,0))
        self.assertNotIn('avahi-daemon',str(rows))
        self.assertTrue(all(not r['user'] for r in rows))
        self.assertNotIn('never returned',str(rows))
        self.assertFalse(rows[1]['disk'] or rows[2]['disk'])
        self.assertEqual(remote.entry(STAMP+'监控已启动',{})['kind'],'run')

    def test_automatic_changes_excluded_before_counting_and_paging(self):
        auto='[服务启停] 已启动 · avahi-daemon.service · systemd'
        broadcast='[应用中心] 已运行 · 音乐 · 应用状态'
        messages=[]
        for i in range(208):
            messages.extend([auto, f'[服务启停] systemctl restart unit{i}.service · 命令记录，结果以系统状态为准',broadcast])
        self.plain.write_bytes(''.join(STAMP+v+'\n' for v in messages).encode())
        self.evidence.write_bytes(''.join(json.dumps(dict(time='2026-12-16T14:17:38+08:00',kind='app' if v==broadcast else 'service',message=v))+'\n' for v in messages).encode())
        for source in ('evidence','plain'):
            snapshot=remote.page(source,0,'','index')
            self.assertEqual((snapshot['total'],snapshot['pages'],snapshot['skipped']),(208,3,0))
            pages=[remote.page(source,offset,snapshot['identity'],'page')['rows'] for offset in snapshot['offsets']]
            self.assertEqual(list(map(len,pages)),[100,100,8])
            self.assertEqual([r['text'].split()[2] for page in pages for r in page],[f'unit{i}.service' for i in reversed(range(208))])
        self.plain.write_bytes((STAMP+auto+'\n'+STAMP+broadcast+'\n').encode())
        empty=remote.page('plain',0,'')
        self.assertEqual((empty['total'],empty['offsets'],empty['skipped']),(0,[],0))

    def test_names(self):
        for content, expected in [('甲:x:1004:1::/:/sh\n','甲'), ('甲:x:1004:1::/:/sh\n乙:x:1004:1::/:/sh\n',''), ('甲|乙:x:1004:1::/:/sh\n','')]:
            with patch('builtins.open', mock_open(read_data=content)):
                self.assertEqual(remote.local_names().get('1004'),expected)

    def test_history_name_source(self):
        names = {'1004':'新名字'}
        val = STAMP+MSG+' | UID 1004'
        self.assertEqual(remote.entry(val+'（原名字）', names)['user'], 'UID 1004（原名字）')
        self.assertEqual(remote.entry(val, names)['user'], 'UID 1004（新名字，当前映射）')
        self.assertEqual(remote.entry(val, {})['user'], 'UID 1004')
        self.assertEqual(remote.entry(val, names, {'trigger_uid':'1005'})['user'], '')
        self.assertEqual(remote.entry(STAMP+MSG, names, {'trigger_uid':'1004', 'trigger_username':'甲'})['user'], 'UID 1004（甲）')
        self.assertEqual(remote.entry(val.replace('确认唤醒','静默后 I/O'), names)['user'],'')
        for clue in ['同期会话 UID 1004','候选 UID 1004','请求 UID 1004','业务 UID 线索 1004']:
            row=remote.entry(STAMP+MSG+' | '+clue, names, {'context':{'candidate_uid':'1004'}})
            self.assertEqual(row['user'],'')
            self.assertNotIn('1004',row['text'])

    def test_plain_only_after_uninstall_paging_and_replacement(self):
        self.plain.write_text(''.join(STAMP+MSG+f' {i}\n' for i in range(230)),encoding='utf8')
        info=remote.probe(None,'test')
        self.assertFalse(info['installed'])
        self.assertTrue(info['sizes']['plain'])
        page=remote.page('plain',0,'')
        self.assertEqual(len(page['rows']),100)
        rows=page['rows'][:]
        cursor,identity=page['cursor'],page['identity']
        while page['cursor']:
            page=remote.page('plain',page['cursor'],page['identity'])
            rows.extend(page['rows'])
        self.assertEqual([int(r['text'].split()[-1]) for r in rows],list(range(229,-1,-1)))
        with self.assertRaises(ValueError):remote.page('plain',cursor,'00-ff')
        self.plain.write_text('short',encoding='utf8')
        with self.assertRaises(ValueError):remote.page('plain',cursor,identity)

    def test_evidence_only_with_bad_tail_and_private_fields(self):
        rec = {'time':'2026-12-15T18:06:36.903322+08:00','kind':'event','message':MSG,'data':{
            'trigger_uid':'1004','trigger_username':'张三','samples':['never returned'],
            'attribution':[{'unit':'filemgr_serv.service','processes':[{'pid':41,'comm':'filemgr_serv','exe':'never returned'}]}]}}
        self.evidence.write_text(json.dumps(rec)+'\n{"kind":"io","data":2}\n{bad',encoding='utf8')
        data=remote.page('evidence',0,'')
        self.assertEqual(data['skipped'],1)
        self.assertEqual(len(data['rows']),1)
        self.assertEqual(data['rows'][0]['user'],'UID 1004（张三）')
        self.assertEqual(data['rows'][0]['time'],STAMP.strip())
        self.assertNotIn('never returned',str(data))
        self.assertIn('PID 41',str(data))

    def test_existing_unknown_program_and_changed_run(self):
        remote.PROGRAM.write_text('user file')
        self.assertTrue(remote.probe(None,'unknown')['conflict'])
        params=dict(action='start',assets=tool.catalog(),arch='x86_64',run='123-5')
        with patch.object(remote.os,'uname',return_value=SimpleNamespace(machine='x86_64'),create=True):
            with self.assertRaisesRegex(ValueError,'运行实例'):remote.change(params,tool.catalog()["x86_64"],"x86_64")
            params.update(action='install',run='')
            with self.assertRaisesRegex(ValueError,'未覆盖'):remote.change(params,tool.catalog()["x86_64"],"x86_64")
        self.assertEqual(remote.PROGRAM.read_text(),'user file')

    def test_catalog_and_upgrade_proof(self):
        for arch,spec in tool.catalog().items():
            known = spec['known']
            self.assertEqual(len(known),len(set(known.values())))
            self.assertEqual(known[tool.BUILD],hashlib.sha256(tool.payload(arch)).hexdigest())
            for build,digest in tool.HISTORY[arch].items():
                self.assertLess(remote.version_key(build), remote.version_key(tool.BUILD))
                cmd,body=tool.command('upgrade',dict(arch=arch,expected=digest))
                self.assertIn(digest,cmd)
                self.assertGreater(len(body),spec['size'])
            for mismatch in ('',spec['sha'],'f'*64):
                with self.assertRaises(ValueError):
                    tool.command('upgrade',dict(arch=arch,expected=mismatch))
        self.assertGreater(remote.version_key('2026.12.16.10'),remote.version_key('2026.12.16.2'))

    def test_unknown_and_newer_are_never_executed(self):
        spec=tool.catalog()['x86_64']
        file=remote.PROGRAM
        for content,state in [(b'unrelated','unknown'),(b'WAKE_IO_BUILD=2030.1.1.1;SCHEMA=2;','newer_hint'),
                               (b'WAKE_IO_BUILD=2026.12.16.1;SCHEMA=1;','unknown')]:
            file.write_bytes(content)
            # Emulate Linux executable permissions on the Windows build host.
            values=list(file.stat());values[0]=0o100700;values[4]=0
            with patch.object(type(file),'lstat',return_value=os.stat_result(values)),patch.object(remote,'invoke') as run:
                self.assertEqual(remote.identify(file,spec)[0],state)
                with self.assertRaises(ValueError):remote.verify_build(file,spec)
                run.assert_not_called()
            self.assertEqual(file.read_bytes(),content)

    def test_stale_upgrade_rejected_before_upload(self):
        spec=tool.catalog()['x86_64']
        info=dict(can_upgrade=True,digest='b'*64,run='12-101')
        params=dict(action='upgrade',arch='x86_64',expected='a'*64,run=info['run'])
        with patch.object(remote,'probe',return_value=info),patch.object(remote,'receive') as recv:
            with self.assertRaisesRegex(ValueError,'校验值'):remote.change(params,spec,'x86_64')
            params['run']='22-202'
            with self.assertRaisesRegex(ValueError,'运行实例'):remote.change(params,spec,'x86_64')
            recv.assert_not_called()

    def test_remaining_time_never_renews(self):
        args=['wake_io','start','-out',str(self.root),'-duration','48h','-on-full','stop','-max-mb','1024']
        self.assertEqual(remote.resume_deadline(args,8000),172808000)
        self.assertEqual(remote.resume_deadline(args+['-paths'],8000),0)
        args[5]='13000ms'
        self.assertEqual(remote.resume_deadline(args,8000),21000)
        with patch.object(remote.time,'time',return_value=40),patch.object(remote,'uptime_ms',return_value=9000):
            self.assertEqual(remote.resume_deadline(args+['-until-ms','41000'],8000),10000)

    def test_snapshot_page_boundaries_and_append(self):
        for n in (0, 1, 99, 100, 101, 200, 230):
            with self.subTest(n=n):
                self.plain.write_bytes(''.join(STAMP+'[id] [sdb] 进入待机 '+str(i)+'\n' for i in range(n)).encode())
                data=remote.page('plain',0,'','index')
                self.assertEqual((data['total'],data['pages'],data['more']),(n,(n+99)//100,0))
                self.assertEqual(len(data['offsets']),data['pages'])
                with self.plain.open('ab') as f:f.write((STAMP+'新增\n').encode())
                for i,offset in reversed(list(enumerate(data['offsets']))):
                    section=remote.page('plain',offset,data['identity'],'page')
                    expected=list(range(n-1,-1,-1))[i*100:(i+1)*100]
                    self.assertEqual([int(r['text'].split()[-1]) for r in section['rows']],expected)
                    self.assertTrue(all(r['disk']=='sdb' and r['text'].startswith('[id] 进入待机') for r in section['rows']))
                self.assertEqual(remote.page('plain',0,'')['total'],n+1)
        self.plain.write_bytes(b'x' * 50000)
        with self.assertRaises(ValueError):remote.page('plain',data['offsets'][-1],data['identity'],'page')

    def test_sparse_evidence_partial_blocks_and_samples(self):
        lines=[]
        for i in range(230):
            lines.extend([json.dumps(dict(time='2026-12-15T18:06:36+08:00',kind='state',message='[sda] 进入待机 '+str(i))),
                          '{"kind":"io","data":1}', 'bad', '', '{"kind": "io"}'])
        self.evidence.write_bytes(('\n'.join(lines)+'\n').encode())
        def read(mode,offset=0,identity=''):
            offsets,rows=[],[]
            count=skipped=0
            while True:
                part=remote.page('evidence',offset,identity,mode,count)
                self.assertLess(part['more'],offset or self.evidence.stat().st_size)
                offset,identity,count=part['more'],part['identity'],part['total']
                rows.extend(part['rows']);offsets.extend(part['offsets']);skipped+=part['skipped']
                if not offset:return offsets,rows,count,identity,skipped
        with patch.object(remote,'SCAN_BYTES',1031),patch.object(remote,'SCAN_RECORDS',23):
            offsets,rows,count,key,skipped=read('index')
            self.assertEqual((len(offsets),len(rows),count,skipped),(3,100,230,230))
            self.assertEqual([int(r['text'].split()[-1]) for pos in offsets for r in read('page',pos,key)[1]],list(range(229,-1,-1)))

    def test_standalone_options_never_replay_custom_flags(self):
        opts=remote.standalone_options
        self.assertEqual(opts(['./wake_io.x86'],5000),(172805000,'auto'))
        self.assertEqual(opts(['./wake_io.x86','sda,sdb','-out',str(self.root),'-duration','3h'],5000),(10805000,'sda,sdb'))
        self.assertEqual(opts(['wake_io','start','-disks=sdc','-duration=100h'],5000),(172805000,'sdc'))
        for args in (['-out','/other'], ['-paths'], ['-verbose'], ['-duration','2h','-duration','3h'], ['-disks','--bad']):
            self.assertEqual(opts(['wake_io']+args,5000),(0,''))

    def test_file_version_visible_without_execution(self):
        spec=tool.catalog()['x86_64']
        exe=self.root/'wake_io.x86';exe.write_bytes(tool.payload('x86_64'))
        with patch.object(remote,'invoke') as invoke:
            state=remote.probe(spec,'x86_64')
            self.assertEqual(state['manual_files'],[dict(name=exe.name,build=tool.BUILD,state='unknown')])
            self.assertFalse(state['can_migrate'])
            self.assertEqual(remote.identify(exe,spec)[0],'unknown')
            invoke.assert_not_called()

    def test_stale_manual_confirmation(self):
        arch='x86_64';spec=tool.catalog()[arch];old=spec['known']['2026.12.15.1']
        params=dict(arch=arch,run='51-78',expected=old,expected_disk=spec['sha'],resume='1')
        info=dict(run=params['run'],standalone='wake_io.x86',standalone_sha=old,disk_sha=old)
        with patch.object(remote,'probe',return_value=info),patch.object(remote,'receive') as upload,patch.object(remote,'invoke') as invoke:
            for action in ('migrate','stop_manual'):
                _,body=tool.command(action,params)
                self.assertEqual(bool(body),action=='migrate')
                with self.assertRaises(ValueError):tool.command(action,dict(params,expected='0'*64))
                with self.assertRaises(ValueError):tool.command(action,dict(params,expected_disk='0'*64))
                with self.assertRaisesRegex(ValueError,'独立版文件'):remote.change(dict(params,action=action),spec,arch)
            upload.assert_not_called();invoke.assert_not_called()

    def test_control_change_with_actor_and_target(self):
        op=dict(action='禁用用户',actor='管理甲',actor_uid='1100',target='用户乙',target_uid='1101',
                control_pid=512,broadcast_at='2026-12-15T18:06:20.500+08:00',audit_at='2026-12-15T18:06:32.100+08:00')
        data=dict(id='abcdef0123-0123',operation=op,first_activity='2026-12-15T18:06:21.396+08:00',
                  attribution=[dict(unit='vault_serv.service',first='2026-12-15T18:06:21.396+08:00',
                   first_sample={'read_bytes':3700},first_processes=[dict(comm='vault_serv',pid=4)],
                   read_bytes=99999,processes=[dict(comm='later',pid=10)])])
        row=remote.entry(STAMP+MSG,{},data)
        self.assertEqual((row['user'],row['target']),('操作人 UID 1100（管理甲）','目标 UID 1101（用户乙）'))
        self.assertEqual(row['burst'],'abcdef0123@'+data['first_activity'])
        self.assertIn('PID 512',row['control']);self.assertEqual(row['detail'][0]['read'],'3700')
        self.assertNotIn('later',str(row));self.assertEqual(row['detail'][0]['role'],'首轮')
        del op['actor_uid'];row=remote.entry(STAMP+MSG,{'1100':'管理甲'},data)
        self.assertEqual(row['user'],'操作人 UID 1100（管理甲，当前映射）')
        row=remote.entry(STAMP+MSG,{},dict(data,partial=True));self.assertNotIn('target',row)

    def test_review_guard_and_no_rewrite(self):
        spec=tool.catalog()['x86_64']
        with patch.object(remote.subprocess,'run') as run:
            with self.assertRaises(ValueError):remote.review_cases([],spec)
            run.assert_not_called()
        for args in ({'review':'1'},{'review':'1','source':'plain','mode':'page','cursor':'10','identity':'123'},{'review':'2'}):
            with self.assertRaises(ValueError):tool.command('report',args)
        rec=dict(time='2026-12-15T18:06:36+08:00',kind='event',message=MSG,data={'id':'abcdef0123-0010','status':'确认唤醒','samples':[]})
        original=(json.dumps(rec)+'\n').encode();self.evidence.write_bytes(original)
        snap=remote.page('evidence',0,'')
        manual='[应用中心] 已启用 · 音乐 · 操作日志'
        nearby=['[服务启停] 已停止 · nmbd.service · systemd',manual,'[应用中心] 已运行 · 音乐 · 应用状态']
        with patch.object(remote,'review_cases',return_value=[dict(id=rec['data']['id'],message=MSG,nearby_changes=nearby,operation=dict(action='禁用用户',actor='管理员',target='测试'))]):
            data=remote.page('evidence',snap['offsets'][0],snap['identity'],'page',0,True,spec)
            self.assertEqual(data['reviewed'],1);self.assertEqual(data['rows'][0]['user'],'操作人 管理员')
            self.assertEqual(data['rows'][0]['nearby'],[manual])
            self.assertNotIn('samples',str(data));self.assertEqual(self.evidence.read_bytes(),original)

    def test_mixed_schema_pages(self):
        rec=dict(time='2026-12-15T18:06:36+08:00',kind='event',message=MSG)
        newer=dict(rec,schema=1,message=MSG+' | UID 1033（张三）',data={'trigger_uid':'1033','trigger_username':'张三'})
        self.evidence.write_text(json.dumps(rec)+'\n'+json.dumps(newer)+'\n',encoding='utf8')
        rows=remote.page('evidence',0,'')['rows']
        self.assertEqual([r['user'] for r in rows],['UID 1033（张三）',''])

    def test_resources_and_arguments(self):
        for arch, (size, _, suffix, _) in tool.ASSETS.items():
            self.assertEqual(len(tool.payload(arch)),size)
            cmd,body=tool.command('install',{'arch':arch})
            self.assertIn('python3 -IB',cmd)
            self.assertNotIn(body[-100:],cmd)
        with self.assertRaises(ValueError):tool.command('install',{'arch':'mips'})
        for bad in [{'source':'/etc/passwd'},{'run':'$(bad)'},{'cursor':'-1'},{'identity':'../'}]:
            with self.assertRaises(ValueError):tool.command('report',bad)


class WakeRoutes(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        app=web.Application()
        self.calls=[]
        self.gate=asyncio.Event()
        self.seen=asyncio.Event()
        async def run(cmd, **kwargs):
            self.calls.append(cmd)
            self.seen.set()
            await self.gate.wait()
            return SimpleNamespace(returncode=0, stdout='{"ok":true,"arch":"x86_64"}')
        self.s=SimpleNamespace(status='connected',tool_token='A1',conn=SimpleNamespace(run=run),password='mock',host='mock',port=22)
        self.lookup={'a':self.s}
        def get(sid):
            if sid not in self.lookup: raise web.HTTPNotFound()
            return self.lookup[sid]
        tool.install(app,get)
        self.client=TestClient(TestServer(app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)

    async def test_stale_and_invalid_routes(self):
        self.assertEqual((await self.client.post('/api/wake/start?sid=a&token=old')).status,409)
        self.assertEqual((await self.client.get('/api/wake/start?sid=a&token=A1')).status,404)
        self.assertEqual((await self.client.get('/api/wake/info?sid=b&token=A1')).status,404)
        self.assertFalse(self.calls)
        self.gate.set()
        res=await self.client.get('/api/wake/info?sid=a&token=A1')
        self.assertTrue((await res.json())['ok'])
        self.assertEqual(res.headers['Cache-Control'],'no-store')

    async def test_reconnect_in_flight(self):
        pending=asyncio.create_task(self.client.get('/api/wake/report?sid=a&token=A1'))
        await asyncio.wait_for(self.seen.wait(),3)
        self.s.tool_token='A2'
        self.gate.set()
        self.assertEqual((await pending).status,409)

    async def test_removed_in_flight(self):
        pending=asyncio.create_task(self.client.get('/api/wake/info?sid=a&token=A1'))
        await asyncio.wait_for(self.seen.wait(),3)
        self.lookup.clear()
        self.gate.set()
        self.assertEqual((await pending).status,404)

class WakePower(unittest.TestCase):
    key='a'*64
    def test_sleep_times_from_nas_clock_and_last_complete_event(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);log=root/'storage_serv_diskidle.slog'
            now=int(time.mktime(time.strptime('2026-12-16 14:00:00','%Y-%m-%d %H:%M:%S')))
            def line(name,stamp,state='standby'):
                return f'storage_serv[16]: INFO 2026-12-16 {stamp} disk /dev/{name} status is {state}\n'
            log.write_bytes((line('sdh','13:59:33')+'x'*135000+'\n'+line('sda','13:15:00')+
                line('sda','13:20:00','wakeup')+line('sda','13:24:37.156958')+
                line('sdb','13:50:05.2')+line('sdb','13:59:50','wakeup')+
                line('sdc','13:51:20')+line('sdd','12:59:59')+line('sde','14:00:01')+
                line('sdf','13:55:00')+line('sdg','99:00:00')+line('sdaa','13:59:52.3')+
                line('sda','13:59:59','wakeup').rstrip()).encode())
            disks=[]
            for name in ['sda','sdb','sdc','sdd','sde','sdf','sdg','sdh','sdaa']:
                node=root/name;node.touch();created=now-(5 if name=='sdf' else 7200);os.utime(node,(created,created))
                disks.append(dict(name=name,state='awake' if name=='sdc' else 'sleep',sample_ms=now*1000))
            with patch.object(remote,'IDLE_LOG',log),patch.object(remote,'DEVICES',root), \
                 patch.object(remote.time,'time_ns',return_value=now*10**9),patch.object(remote,'uptime_ms',return_value=3600000):
                remote.attach_sleep_times(disks)
            self.assertEqual(disks[0]['sleep_at'],'2026-12-16 13:24:37')
            self.assertEqual(disks[0]['sleep_ms'],(now-2123)*1000+156)
            self.assertEqual(disks[1]['last_wake_ms'],(now-10)*1000)
            self.assertEqual(disks[-1]['sleep_ms'],(now-8)*1000+300)
            self.assertTrue(all('sleep_ms' not in x for x in disks[1:-1]))

    def test_sleep_time_optional_and_no_extra_disk_query(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);(root/'sda').mkdir()
            with patch.object(remote,'BLOCK',root),patch.object(remote,'disk_key',return_value=self.key), \
                 patch.object(remote,'sys_text',return_value='1'),patch.object(remote,'hdparm_path',return_value='/sbin/hdparm'), \
                 patch.object(remote,'disk_command',return_value='sleep') as cmd,patch.object(remote,'uptime_ms',return_value=300000):
                for log in (root/'missing',root):
                    with patch.object(remote,'IDLE_LOG',log):
                        disk=remote.disk_status()[0]
                        self.assertEqual(disk['state'],'sleep');self.assertFalse(disk['can_sleep'])
                        self.assertGreater(disk['sample_ms'],0);self.assertNotIn('sleep_ms',disk)
                self.assertEqual([call.args[2] for call in cmd.call_args_list],['-C','-C'])
                cmd.return_value='awake'
                with patch.object(remote,'regular') as read_log,patch.object(remote,'sleep_blocker',return_value=''):
                    self.assertTrue(remote.disk_status()[0]['can_sleep']);read_log.assert_not_called()

    def test_state_parse(self):
        for state,expected in [('active/idle','awake'),('active','awake'),('standby','sleep'),('sleeping','sleep'),('unknown','unknown'),('UNKNOWN','unknown')]:
            self.assertEqual(remote.power_state('/dev/sda:\n drive state is:  '+state+'\n'),expected)
        for reply in ('', 'standby failed', 'drive state is: not standby', 'drive state is: unknown error',
                      'drive state is: awake\ndrive state is: unknown', 'drive state is: standby\ndrive state is: unknown'):
            with self.assertRaises(ValueError):remote.power_state(reply)

    def test_unknown_status_eligibility(self):
        with tempfile.TemporaryDirectory() as tmp:
            block=Path(tmp);(block/'sda').mkdir()
            with patch.object(remote,'BLOCK',block),patch.object(remote,'disk_key',return_value=self.key) as key, \
                 patch.object(remote,'sys_text',return_value='1'),patch.object(remote,'hdparm_path',return_value='/sbin/hdparm') as binary, \
                 patch.object(remote,'disk_command',return_value='unknown') as cmd,patch.object(remote,'sleep_blocker',return_value='') as blocker:
                disk=remote.disk_status()[0];self.assertGreater(disk.pop('sample_ms'),0)
                self.assertEqual(disk,dict(name='sda',state='unknown',key=self.key,reason='',can_sleep=True))
                for problem in ('系统或交换盘','阵列维护中或已降级','有读写或状态不明','设备关系不可用'):
                    blocker.return_value=problem
                    disk=remote.disk_status()[0];self.assertFalse(disk['can_sleep']);self.assertEqual(disk['reason'],problem)
                blocker.return_value=''
                for failure in (ValueError(),OSError(),remote.subprocess.TimeoutExpired('hdparm',2)):
                    cmd.side_effect=failure
                    disk=remote.disk_status()[0];self.assertFalse(disk['can_sleep']);self.assertTrue(disk['reason'])
                self.assertTrue(all(call.args[2]=='-C' for call in cmd.call_args_list))
                cmd.reset_mock();key.return_value='';self.assertFalse(remote.disk_status()[0]['can_sleep'])
                key.return_value=self.key;binary.return_value='';self.assertFalse(remote.disk_status()[0]['can_sleep']);cmd.assert_not_called()

    def test_unknown_target_contract(self):
        item='sda:'+self.key;selected=item+':unknown,sdb:'+self.key
        script,body=tool.command('standby',dict(arch='x86_64',targets=selected))
        self.assertIn(selected,script);self.assertEqual(body,'')
        for suffix in (':',':force',':UNKNOWN',':unknown:unknown',':unknown,sda:'+self.key,':unknown;id'):
            with self.assertRaises(ValueError):tool.command('standby',dict(arch='x86_64',targets=item+suffix))
            with self.assertRaises(ValueError):remote.standby_disks(dict(targets=item+suffix))

    def test_unknown_is_per_target_and_still_rechecked(self):
        targets=','.join('sd'+c+':'+self.key+('' if c=='b' else ':unknown') for c in 'abcdefg')
        answers=['unknown','sent','sleep','unknown','sleep','unknown','unknown','sent','unknown',
                 'unknown','sent',OSError(),ValueError('invalid status')]
        with patch.object(remote,'disk_key',return_value=self.key),patch.object(remote.time,'sleep'), \
             patch.object(remote,'sleep_blocker',side_effect=['','阵列维护中','','']),patch.object(remote,'disk_command',side_effect=answers) as cmd:
            result=remote.standby_disks(dict(targets=targets))
            self.assertEqual([x.args[0].name for x in cmd.call_args_list if x.args[2]=='-y'],['sda','sde','sdf'])
            for note in ('sda 已确认休眠','sdb 状态未知，已跳过','sdc 已休眠','sdd 阵列维护中，已跳过',
                         'sde 已发送休眠指令，未能确认休眠','sdf 已发送休眠指令，未能确认休眠','sdg 操作未确认'):
                self.assertIn(note,result)

    def test_explicit_unknown_pinned_command(self):
        def response(text,rc=0):return SimpleNamespace(stdout=text.encode(),returncode=rc)
        sample='/dev/sda:\n drive state is:  unknown\n'
        with patch.object(remote,'hdparm_path',return_value='/usr/sbin/hdparm'),patch.object(remote,'disk_key',return_value=self.key), \
             patch.object(remote,'sys_text',return_value='8:0'),patch.object(remote.os,'open',return_value=101),patch.object(remote.os,'close'), \
             patch.object(remote.os,'O_NONBLOCK',0,create=True),patch.object(remote.os,'O_NOFOLLOW',0,create=True), \
             patch.object(remote.os,'fstat',return_value=SimpleNamespace(st_mode=remote.stat.S_IFBLK,st_rdev=1)), \
             patch.object(remote.os,'major',return_value=8,create=True),patch.object(remote.os,'minor',return_value=0,create=True), \
             patch.object(remote.time,'sleep'),patch.object(remote,'sleep_blocker',return_value='') as blocker,patch.object(remote.subprocess,'run') as run:
            args=dict(targets='sda:'+self.key+':unknown')
            run.side_effect=[response(sample),response(''),response(' drive state is: standby\n')]
            self.assertEqual(remote.standby_disks(args),'sda 已确认休眠')
            self.assertEqual([call.args[0][1] for call in run.call_args_list],['-C','-y','-C'])
            self.assertEqual(blocker.call_count,2)
            for error in (response(''),response('drive state is: not standby'),response(sample,1),OSError()):
                run.reset_mock();run.side_effect=[error];self.assertIn('未确认',remote.standby_disks(args));self.assertEqual(run.call_count,1)
            run.reset_mock();run.side_effect=[response(sample)];blocker.side_effect=['','有读写或状态不明']
            self.assertIn('未确认',remote.standby_disks(args));self.assertEqual(run.call_count,1)

    def test_target_validation(self):
        for name in ('sda1','nvme0n1','md1','../sda','/dev/sda','sda;pwd','sda:s','sda,sdb'):
            with self.assertRaises(ValueError):tool.command('standby',dict(arch='x86_64',targets=name+':'+self.key))
        for value in ('','sda:123',('sda:'+self.key+',')*2,'sda:'+self.key+',sda:'+self.key):
            with self.assertRaises(ValueError):remote.standby_disks(dict(targets=value))
        with patch.object(remote,'disk_key',side_effect=[self.key,'b'*64]),patch.object(remote,'disk_command') as cmd:
            with self.assertRaisesRegex(ValueError,'已更换'):remote.standby_disks(dict(targets='sda:'+self.key+',sdb:'+self.key))
            cmd.assert_not_called()

    def test_standby_batch_checks_each_result(self):
        with patch.object(remote,'disk_key',return_value=self.key),patch.object(remote,'sleep_blocker',side_effect=['','阵列维护中','']),patch.object(remote.time,'sleep'),patch.object(remote,'disk_command',side_effect=['awake','sent','sleep','sleep','unknown','awake','awake','sent','awake',OSError()]) as cmd:
            result=remote.standby_disks(dict(targets=','.join('sd'+c+':'+self.key for c in 'abcdef')))
            self.assertEqual([c.args[0].name for c in cmd.call_args_list if c.args[2]=='-y'],['sda','sde'])
            for text in ('sda 已确认休眠','sdb 已休眠','sdc 状态未知','sdd 阵列维护中','sde 仍处于唤醒状态','sdf 操作未确认'):self.assertIn(text,result)

    def test_no_shell_and_pinned_device(self):
        with patch.object(remote,'hdparm_path',return_value='/usr/sbin/hdparm'),patch.object(remote,'disk_key',return_value=self.key),patch.object(remote,'sys_text',return_value='8:0'),patch.object(remote.os,'open',return_value=101),patch.object(remote.os,'close'),patch.object(remote.os,'O_NONBLOCK',0,create=True),patch.object(remote.os,'O_NOFOLLOW',0,create=True),patch.object(remote.os,'fstat',return_value=SimpleNamespace(st_mode=remote.stat.S_IFBLK,st_rdev=1)),patch.object(remote.os,'major',return_value=8,create=True),patch.object(remote.os,'minor',return_value=0,create=True),patch.object(remote,'sleep_blocker',return_value='') as blocker,patch.object(remote.subprocess,'run',return_value=SimpleNamespace(returncode=0)) as run:
            self.assertEqual(remote.disk_command(Path('sda'),self.key,'-y'),'sent')
            self.assertEqual(run.call_args.args[0],['/usr/sbin/hdparm','-y','/proc/self/fd/101'])
            self.assertEqual(run.call_args.kwargs['pass_fds'],(101,));self.assertFalse(run.call_args.kwargs.get('shell'))
            blocker.return_value='阵列维护中'
            with self.assertRaises(ValueError):remote.disk_command(Path('sda'),self.key,'-y')
            with self.assertRaises(ValueError):remote.disk_command(Path('sda'),self.key,'-Y')
            self.assertEqual(run.call_count,1)

    def test_busy_md_system_and_swap(self):
        with tempfile.TemporaryDirectory() as root:
            dev=Path(root)/'sda';node=dev/'sda2'/'holders'/'md1';(node/'holders').mkdir(parents=True);(dev/'holders').mkdir();(node/'md').mkdir()
            for f,v in [(dev/'dev','8:0'),(dev/'stat','0 '*12),(dev/'sda2'/'partition','2'),(dev/'sda2'/'dev','8:2'),(node/'dev','9:1'),(node/'md'/'sync_action','check'),(node/'md'/'degraded','0')]:f.write_text(v)
            fake={'mountinfo':'31 1 0:8 / / rw','swaps':'Filename Type'};old=remote.sys_text
            with patch.object(remote,'sys_text',side_effect=lambda p:fake[p.name] if p.name in fake else old(p)):
                self.assertIn('维护',remote.sleep_blocker(dev));(node/'md'/'sync_action').write_text('idle');self.assertEqual(remote.sleep_blocker(dev),'')
                (dev/'stat').write_text('0 '*8+'1 0');self.assertIn('读写',remote.sleep_blocker(dev));fake['mountinfo']='31 1 9:1 / / rw';self.assertIn('系统',remote.sleep_blocker(dev))
                fake['mountinfo']='31 1 0:8 / / rw';fake['swaps']+='\n/dev/sda2 partition';self.assertIn('交换',remote.sleep_blocker(dev))

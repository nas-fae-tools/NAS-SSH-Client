"""Real loopback HTTP/WS + SessionManager; only SSH network transport is substituted."""
import ast
import asyncio
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from aiohttp import web, WSMsgType
from aiohttp.test_utils import TestClient, TestServer

SOURCE = Path(__file__).resolve().parents[1] / 'source'
sys.path.insert(0, str(SOURCE))
import ssh_core
import term_snapshot as ts


class Reader:
    def __init__(self):
        self.queue = asyncio.Queue()

    async def read(self, size):
        return await self.queue.get()


class Writer:
    def __init__(self, reader):
        self.reader, self.channel, self.closed = reader, self, False

    def close(self):
        if not self.closed:
            self.closed = True
            self.reader.queue.put_nowait(b'')

    def is_closing(self):
        return self.closed

    def write(self, data):
        self.reader.queue.put_nowait(data)


class RecordingLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / 'records'
        self.manager = ssh_core.SessionManager()
        self.sockets = []

        async def connect(session):
            if session.host == 'unreachable':
                raise OSError('fixture connection failed')
            session.status = 'connected'

        async def shell(session, rows, cols):
            if session.stdin is None:
                session.stdout = Reader()
                session.stdin = Writer(session.stdout)
            return session.stdout, session.stdin

        self.connect_patch = patch.object(ssh_core.Session, 'connect', connect)
        self.shell_patch = patch.object(ssh_core.Session, 'ensure_shell', shell)
        self.connect_patch.start(); self.shell_patch.start()
        names = {'ws_terminal', '_finalize_recorder', '_consume_background_result',
                 '_cancel_session_background', '_reconnect_session', 'api_session_stop',
                 'api_session_delete', 'api_session_reconnect', 'api_session_edit_info',
                 'api_session_create', 'api_session_duplicate', '_sftp_auto_setting'}
        tree = ast.parse((SOURCE / 'main.py').read_text('utf-8-sig'))
        nodes = [n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name in names]
        self.assertEqual(len(nodes), len(names))
        def get_session(sid):
            session = self.manager.get(sid)
            if session is None:
                raise web.HTTPNotFound()
            return session
        self.env = dict(asyncio=asyncio, web=web, WSMsgType=WSMsgType, re=re, time=time,
            term_snapshot=ts, SNAP_ROOT=self.root, manager=self.manager, get_session=get_session,
            SETTINGS={}, parse_connection=ssh_core.parse_connection,
            boot_log=lambda *a: None, json_ok=lambda d: web.json_response({'ok':True,'data':d}),
            json_err=lambda m,code=400: web.json_response({'ok':False,'message':m},status=code))
        exec(compile(ast.Module(body=nodes,type_ignores=[]), str(SOURCE/'main.py'),'exec'),self.env)
        app=web.Application()
        app.router.add_post('/api/sessions', self.env['api_session_create'])
        app.router.add_post('/api/sessions/{sid}/duplicate', self.env['api_session_duplicate'])
        app.router.add_get('/ws/terminal',self.env['ws_terminal'])
        for suffix, fn in [('stop','api_session_stop'),('reconnect','api_session_reconnect'),('edit-info','api_session_edit_info')]:
            app.router.add_post('/api/sessions/{sid}/'+suffix,self.env[fn])
        app.router.add_delete('/api/sessions/{sid}',self.env['api_session_delete'])
        self.client=TestClient(TestServer(app)); await self.client.start_server()

    async def asyncTearDown(self):
        await self.manager.close_all()
        for ws in self.sockets:
            await ws.close()
        await self.client.close()
        self.shell_patch.stop(); self.connect_patch.stop()
        self.tmp.cleanup()

    async def wait(self, fn):
        for _ in range(150):
            if fn(): return
            await asyncio.sleep(.01)
        self.fail('Timed out waiting for terminal lifecycle')

    async def create(self):
        s=self.manager.create('临时 NAS','192.0.2.22',22,'root','fixture-secret',None,None,light_mode=True)
        await s.connect()
        return s

    async def open(self, s):
        ws=await self.client.ws_connect('/ws/terminal?sid='+s.sid)
        self.sockets.append(ws)
        await self.wait(lambda:s.stdout is not None and s.recording is not None and s.recording._lock.locked())
        return ws

    async def output(self, s, ws, data):
        s.stdout.queue.put_nowait(data)
        msg=await ws.receive(timeout=2)
        self.assertEqual((msg.type,msg.data),(WSMsgType.BINARY,data))

    async def disconnect(self, s, ws):
        await ws.close()
        await self.wait(lambda:not s.recording._lock.locked())

    async def post(self,s,suffix,body=None):
        async with self.client.post(f'/api/sessions/{s.sid}/{suffix}',json=body or {}) as r:
            return await r.json()

    def paths(self):
        return list(self.root.glob('*/*.snap'))

    async def test_blank_name_keeps_ssh_display_and_stays_blank_through_duplicate_and_edit(self):
        result = await (await self.client.post('/api/sessions', json={
            'name':'  ', 'host':'192.0.2.22', 'port':42707, 'username':'root', 'light':True})).json()
        self.assertTrue(result['ok'])
        self.assertEqual(result['data']['name'], '192.0.2.22:42707')
        session = self.manager.get(result['data']['sid'])
        self.assertEqual(session.recording_label, '')
        duplicate = await self.post(session, 'duplicate')
        self.assertEqual(duplicate['data']['name'], session.name)
        self.assertEqual(self.manager.get(duplicate['data']['sid']).recording_label, '')
        ws = await self.open(session); await self.output(session, ws, b'UNCHANGED OUTPUT\n')
        path = session.recording.recorder.path
        session.recording.set_device_sn('SERIAL001', session.tool_token)
        self.assertEqual(ts.record_label(path), '')
        result = await self.post(session, 'edit-info', {'host':'192.0.2.99','port':2222,'username':'admin'})
        self.assertTrue(result['ok'])
        self.assertEqual(result['data']['name'], '192.0.2.99:2222')
        current = self.manager.get(session.sid)
        self.assertEqual(current.recording_label, '')
        await self.disconnect(session, ws)
        self.assertEqual(ts.record_label(path), '')
        saved = await (await self.client.post('/api/sessions', json={
            'name':'root@192.0.2.22', 'recordingName':'', 'host':'192.0.2.22',
            'port':22, 'username':'root', 'light':True})).json()
        self.assertEqual(saved['data']['name'], 'root@192.0.2.22')
        self.assertEqual(self.manager.get(saved['data']['sid']).recording_label, '')

    async def test_websocket_and_manual_reconnect_append_with_markers(self):
        s=await self.create(); ws=await self.open(s)
        await self.output(s,ws,b'BEFORE\n'); await self.disconnect(s,ws)
        path=self.paths()[0]; self.assertNotIn(s.recording.recorder.key,ts.Recorder.ACTIVE)
        ws=await self.open(s); await self.output(s,ws,b'AFTER-WS\n')
        self.assertTrue((await self.post(s,'stop'))['ok'])
        await self.disconnect(s,ws)
        self.assertTrue((await self.post(s,'reconnect'))['ok'])
        ws=await self.open(s); await self.output(s,ws,b'AFTER-SSH\n'); await self.disconnect(s,ws)
        self.assertEqual(self.paths(),[path])
        text=path.read_text('utf-8')
        self.assertEqual(text.count('重新连接'),2)
        self.assertEqual(text.count('连接中断'),3)
        self.assertLess(text.index('BEFORE'),text.index('重新连接'))
        self.assertLess(text.index('AFTER-WS'),text.index('AFTER-SSH'))
        self.assertRegex(text,r'连接中断 · \d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}')
        self.assertNotIn('fixture-secret',text)

    async def test_change_ip_port_and_user_transfers_record_identity(self):
        old=await self.create(); ws=await self.open(old); await self.output(old,ws,b'OLD-IP\n')
        path=old.recording.recorder.path
        result=await self.post(old,'edit-info',{'host':'192.0.2.99','port':2222,'username':'admin','password':'new-secret'})
        self.assertTrue(result['ok'])
        new=self.manager.get(old.sid)
        self.assertIsNot(old,new); self.assertIs(new.recording,old.recording)
        ws2=await self.open(new); await self.output(new,ws2,b'NEW-IP\n'); await self.disconnect(new,ws2)
        self.assertEqual(self.paths(),[path])
        text=path.read_text('utf-8')
        self.assertIn('root@192.0.2.22:22 → admin@192.0.2.99:2222',text)
        self.assertIn('OLD-IP',text); self.assertIn('NEW-IP',text); self.assertNotIn('new-secret',text)

    async def test_failed_edit_keeps_original_record_and_live_connection(self):
        s=await self.create(); ws=await self.open(s); await self.output(s,ws,b'FIRST\n')
        result=await self.post(s,'edit-info',{'host':'unreachable','port':2222,'username':'root'})
        self.assertFalse(result['ok']); self.assertIs(self.manager.get(s.sid),s)
        await self.output(s,ws,b'STILL-LIVE\n'); await self.disconnect(s,ws)
        text=self.paths()[0].read_text('utf-8')
        self.assertIn('STILL-LIVE',text); self.assertNotIn('重新连接',text)

    async def test_removing_card_then_reopening_creates_new_record(self):
        old=await self.create(); ws=await self.open(old); await self.output(old,ws,b'CLOSED-CARD\n')
        path=old.recording.recorder.path
        async with self.client.delete('/api/sessions/'+old.sid) as r: self.assertTrue((await r.json())['ok'])
        await self.disconnect(old,ws)
        self.assertTrue(old.recording.finished); self.assertNotIn(old.recording.recorder.key,ts.Recorder.PINNED)
        new=await self.create(); ws=await self.open(new); await self.output(new,ws,b'NEW-CARD\n'); await self.disconnect(new,ws)
        self.assertNotEqual(old.sid,new.sid); self.assertEqual(len(self.paths()),2)
        self.assertIn('会话已关闭',path.read_text('utf-8')); self.assertNotIn('NEW-CARD',path.read_text('utf-8'))

    async def test_two_cards_to_same_host_remain_independent(self):
        a,b=await self.create(),await self.create(); wa,wb=await self.open(a),await self.open(b)
        await self.output(a,wa,b'ONLY-A\n'); await self.output(b,wb,b'ONLY-B\n')
        await self.disconnect(a,wa); await self.disconnect(b,wb)
        self.assertEqual(len(self.paths()),2)
        self.assertNotIn('ONLY-B',a.recording.recorder.path.read_text('utf-8'))
        self.assertNotIn('ONLY-A',b.recording.recorder.path.read_text('utf-8'))

    async def test_new_bridge_waits_for_old_tail_and_never_reads_new_stream(self):
        s=await self.create(); oldws=await self.open(s); await self.output(s,oldws,b'OLD\n')
        oldreader=s.stdout; oldreader.queue.put_nowait(b'OLD-TAIL\n')
        newws=await self.client.ws_connect('/ws/terminal?sid='+s.sid); self.sockets.append(newws)
        await self.wait(lambda:s.stdout is not None and s.stdout is not oldreader)
        await self.output(s,newws,b'NEW-STREAM\n'); await self.disconnect(s,newws)
        self.assertEqual(len(self.paths()),1)
        text=self.paths()[0].read_text('utf-8')
        self.assertEqual(text.count('OLD-TAIL'),1); self.assertEqual(text.count('NEW-STREAM'),1)
        self.assertLess(text.index('OLD-TAIL'),text.index('重新连接'))
        self.assertLess(text.index('重新连接'),text.index('NEW-STREAM'))

    async def test_cleanup_protects_paused_card_until_it_is_closed(self):
        s=await self.create(); ws=await self.open(s); await self.output(s,ws,b'KEEP\n'); await self.disconnect(s,ws)
        path=s.recording.recorder.path; old=time.time()-40*86400; os.utime(path,(old,old))
        self.assertEqual(ts.cleanup(self.root,max_total=1)['removed'],0); self.assertTrue(path.exists())
        await self.manager.remove(s.sid)
        self.assertEqual(ts.cleanup(self.root,max_total=1)['removed'],1); self.assertFalse(path.exists())

    async def test_close_card_during_changed_address_connect_cannot_resurrect_it(self):
        s=await self.create(); ws=await self.open(s); await self.output(s,ws,b'BEFORE-CLOSE\n')
        entered, proceed = asyncio.Event(), asyncio.Event()
        async def slow_connect(new):
            entered.set(); await proceed.wait(); new.status='connected'
        with patch.object(ssh_core.Session,'connect',slow_connect):
            task=asyncio.create_task(self.manager.edit_and_reconnect(s.sid,'192.0.2.99',2222,'root',None))
            await entered.wait(); await self.manager.remove(s.sid); proceed.set()
            new,error=await task
        self.assertIsNone(new); self.assertIsNotNone(error); self.assertIsNone(self.manager.get(s.sid))
        await self.disconnect(s,ws)
        self.assertTrue(s.recording.finished); self.assertEqual(len(self.paths()),1)

    async def test_rapid_bridge_replacements_preserve_tail_and_only_last_writer(self):
        s=await self.create(); ws=await self.open(s); await self.output(s,ws,b'FIRST\n')
        original=s.stdout; original.queue.put_nowait(b'FINAL-OLD-BYTES\n')
        for _ in range(4):
            ws=await self.client.ws_connect('/ws/terminal?sid='+s.sid); self.sockets.append(ws)
        await self.wait(lambda:s.stdout is not None and s.stdout is not original)
        await asyncio.sleep(.05)
        await self.output(s,ws,b'LATEST-ONLY\n'); await self.disconnect(s,ws)
        text=self.paths()[0].read_text('utf-8')
        self.assertEqual(len(self.paths()),1); self.assertEqual(text.count('FINAL-OLD-BYTES'),1)
        self.assertEqual(text.count('LATEST-ONLY'),1)

    async def test_overflow_stays_one_file_after_reconnect(self):
        s=await self.create(); ws=await self.open(s)
        with patch.object(ts,'MAX_SEG_BYTES',10):
            await self.output(s,ws,b'X'*20); await self.disconnect(s,ws)
            path=self.paths()[0]; before=path.read_bytes()
            ws=await self.open(s); await self.output(s,ws,b'Y'*20); await self.disconnect(s,ws)
        self.assertEqual(self.paths(),[path]); self.assertEqual(path.read_bytes(),before)

    async def test_reconnect_during_normal_cleanup_waits_without_cancelling_tail(self):
        s=await self.create(); ws=await self.open(s); await self.output(s,ws,b'BEFORE\n')
        entered, proceed = asyncio.Event(), asyncio.Event()
        original=self.env['_finalize_recorder']
        async def slow_finalize(rec,reader):
            entered.set(); await proceed.wait(); await original(rec,reader)
            rec.write(b'FINALIZED-TAIL\n')
        self.env['_finalize_recorder']=slow_finalize
        s.stdout.queue.put_nowait(b''); await asyncio.wait_for(entered.wait(),2)
        newws=await self.client.ws_connect('/ws/terminal?sid='+s.sid); self.sockets.append(newws)
        await asyncio.sleep(.05)
        self.assertTrue(s.recording._closing); self.assertFalse(s.recording._owner.cancelling())
        self.env['_finalize_recorder']=original; proceed.set()
        await self.wait(lambda:s.stdout is not None and not s.recording._closing)
        await self.output(s,newws,b'AFTER\n'); await self.disconnect(s,newws)
        text=self.paths()[0].read_text('utf-8')
        self.assertEqual(text.count('FINALIZED-TAIL'),1)
        self.assertLess(text.index('FINALIZED-TAIL'),text.index('重新连接'))

    async def test_failed_cleanup_does_not_underestimate_remaining_bytes(self):
        paths=[]
        for i in range(3):
            rec=ts.Recorder(self.root,str(i),'cleanup'); rec.write(b'12345'); rec.close()
            os.utime(rec.path,(time.time()-100+i,time.time()-100+i)); paths.append(rec.path)
        unlink=Path.unlink
        def guarded(path,*args,**kwargs):
            if path == paths[0]: raise PermissionError('fixture locked file')
            return unlink(path,*args,**kwargs)
        with patch.object(Path,'unlink',guarded): result=ts.cleanup(self.root,max_total=5)
        self.assertEqual(result['removed'],2); self.assertEqual(self.paths(),[paths[0]])

    async def test_excluded_new_address_does_not_get_recorded_or_split_record(self):
        s=await self.create(); ws=await self.open(s); await self.output(s,ws,b'ALLOWED\n'); await self.disconnect(s,ws)
        path=s.recording.recorder.path; before=path.read_bytes(); ts.set_exclude_ips(self.root,['192.0.2.99'])
        result=await self.post(s,'edit-info',{'host':'192.0.2.99','port':2222,'username':'root'})
        self.assertTrue(result['ok']); new=self.manager.get(s.sid); ws=await self.open(new)
        await self.output(new,ws,b'EXCLUDED\n'); await self.disconnect(new,ws)
        self.assertEqual(path.read_bytes(),before); self.assertEqual(len(self.paths()),1)


if __name__ == '__main__':
    unittest.main()

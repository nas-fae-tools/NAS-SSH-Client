import asyncio
import base64
import importlib.util
import json
import os
from pathlib import Path
import shlex
import signal
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import AsyncMock, Mock, patch
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

SOURCE = Path(__file__).resolve().parents[1] / 'source'
sys.path.insert(0, str(SOURCE))
import background_tasks as api
spec = importlib.util.spec_from_file_location('task_agent', SOURCE / 'remote/background_jobs.py')
agent = importlib.util.module_from_spec(spec)
spec.loader.exec_module(agent)
ID = 'a' * 32


class AgentTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.patches = [patch.object(agent, 'root_directory', return_value=self.root),
                        patch.object(agent, 'WORK_DIRECTORY', str(self.root)),
                        patch.object(agent, 'boot_id', return_value='boot-fixture'),
                        patch.object(agent.os, 'geteuid', return_value=101, create=True)]
        for item in self.patches: item.start()
        self.directory = self.root / ID
        self.directory.mkdir()
        agent.atomic(self.directory / 'task.json', {'id': ID, 'created': 1, 'name': 'fixture', 'command': 'echo fixture', 'cwd': str(self.root)})

    def tearDown(self):
        for item in reversed(self.patches): item.stop()
        self.temporary.cleanup()

    def running(self):
        agent.atomic(self.directory / 'run.json', {'pid': 9876, 'ticks': 111, 'boot': 'boot-fixture'})
        return {'pid': 9876, 'ticks': 111, 'state': 'S', 'uid': 101, 'pgid': 9876, 'session': 9876,
                'command': 'python3 -I ' + str(self.directory / 'agent.py') + ' --worker'}

    def test_running_completed_failed_and_stopped_state(self):
        info = self.running()
        with patch.object(agent, 'process', return_value=info):
            self.assertEqual(agent.describe(self.directory)['state'], 'running')
        with patch.object(agent, 'process', return_value=None):
            self.assertEqual(agent.describe(self.directory)['state'], 'unknown')
            agent.atomic(self.directory / 'exit.json', {'state':'completed', 'exit_code':0})
            self.assertEqual(agent.describe(self.directory)['exit_code'], 0)
            agent.atomic(self.directory / 'exit.json', {'state':'failed', 'exit_code':7})
            self.assertEqual(agent.describe(self.directory)['state'], 'failed')
            agent.atomic(self.directory / 'stop.json', {'force':True})
            (self.directory / 'exit.json').unlink()
            self.assertEqual(agent.describe(self.directory)['state'], 'stopped')

    def test_pid_reuse_wrong_owner_group_or_boot_never_signals(self):
        original = self.running()
        for changes in ({'ticks':112}, {'uid':0}, {'pgid':1}, {'session':1}, {'command':'unrelated'}, {'state':'Z'}):
            with self.subTest(changes=changes), patch.object(agent, 'process', return_value=dict(original, **changes)), patch.object(agent.os, 'killpg', create=True) as kill:
                agent.stop_task({'id':ID})
                kill.assert_not_called()
        with patch.object(agent, 'boot_id', return_value='new-boot'), patch.object(agent.os, 'killpg', create=True) as kill:
            agent.stop_task({'id':ID});kill.assert_not_called()

    def test_stop_targets_only_verified_group_and_rechecks_identity(self):
        info = self.running()
        with patch.object(agent, 'process', return_value=info), patch.object(agent.os, 'killpg', create=True) as kill:
            agent.stop_task({'id':ID})
            kill.assert_called_once_with(9876, signal.SIGTERM)
        with patch.object(agent, 'process', side_effect=[info,None,None,None]), patch.object(agent.os, 'killpg', create=True) as kill:
            agent.stop_task({'id':ID});kill.assert_not_called()

    def test_log_is_bounded_and_preserves_utf8(self):
        (self.directory / 'output.log').write_bytes(b'x' * 70000 + '\n中文日志'.encode())
        result = agent.task_log({'id':ID})
        self.assertTrue(result['truncated'])
        self.assertLessEqual(len(result['text'].encode()), agent.MAX_LOG + 3)
        self.assertTrue(result['text'].endswith('中文日志'))

    def test_arbitrary_task_paths_rejected(self):
        for value in ('../other', '/tmp/task', '1', '', None):
            with self.subTest(value=value), self.assertRaises(ValueError): agent.job_directory(value)

    def test_launch_detaches_streams_and_idempotency_survives_new_request(self):
        request = {'id':'b'*32,'name':'fixture','command':'echo "a; $b"\necho done','cwd':'/volume1/ignored','log_path':str(self.root/'custom log.log')}
        with patch.object(agent, 'AGENT_SOURCE', api.AGENT, create=True), patch.object(agent.shutil, 'which', return_value='/usr/bin/nohup'), patch.object(agent.subprocess,'Popen') as launch, patch.object(agent.time,'sleep'):
            first = agent.start_task(request)
            second = agent.start_task(request)
            self.assertEqual(first['id'], second['id']);self.assertEqual(launch.call_count,1)
            args, options = launch.call_args
            self.assertEqual(args[0][0], '/usr/bin/nohup')
            self.assertEqual(args[0][-1], '--worker')
            self.assertTrue(options['start_new_session']);self.assertTrue(options['close_fds'])
            self.assertEqual(options['stdin'],subprocess.DEVNULL)
            self.assertEqual(options['stderr'],subprocess.STDOUT)
            self.assertEqual(options['cwd'],str(self.root.resolve()))
            self.assertEqual(first['cwd'],str(self.root.resolve()))
            self.assertNotIn(request['command'], args[0])
            self.assertEqual(first['log_path'],request['log_path'])
            self.assertTrue(Path(request['log_path']).is_file())
            with self.assertRaises(ValueError): agent.start_task(dict(request, command='different'))
            with self.assertRaises(ValueError): agent.start_task(dict(request, log_path=str(self.root/'different.log')))

    def test_missing_nohup_and_launch_failure_are_visible(self):
        for identifier, missing in [('c'*32,True),('d'*32,False)]:
            with patch.object(agent,'AGENT_SOURCE',api.AGENT,create=True), patch.object(agent.shutil,'which',return_value=None if missing else '/bin/nohup'), patch.object(agent.subprocess,'Popen',side_effect=OSError('fixture launch failure')):
                with self.assertRaises((ValueError,OSError)): agent.start_task({'id':identifier,'command':'fixture','cwd':str(self.root),'log_path':str(self.root/(identifier+'.log'))})
                self.assertEqual(agent.describe(self.root/identifier)['state'],'failed')

    def test_log_defaults_to_unique_tmp_file_without_shell_interpolation(self):
        real_open=os.open
        captured=[]
        def open_log(path, flags, mode):
            captured.append((path,flags,mode))
            return real_open(str(self.root/'default.log'),flags,mode)
        with patch.object(agent,'AGENT_SOURCE',api.AGENT,create=True),patch.object(agent.shutil,'which',return_value='/bin/nohup'),patch.object(agent.subprocess,'Popen'),patch.object(agent.time,'sleep'),patch.object(agent.Path,'is_dir',return_value=True),patch.object(agent.os.path,'isabs',return_value=True),patch.object(agent.os,'open',side_effect=open_log):
            result=agent.start_task({'id':'e'*32,'command':'echo fixture','cwd':str(self.root)})
        self.assertEqual(result['log_path'].replace('\\','/'),'/tmp/ugreen-ssh-task-'+'e'*32+'.log')
        self.assertEqual(captured[0][2],0o600)
        self.assertTrue(captured[0][1]&os.O_EXCL)

    def test_existing_log_is_never_overwritten_or_launched(self):
        log=self.root/'keep.log';log.write_text('keep-existing')
        with patch.object(agent,'AGENT_SOURCE',api.AGENT,create=True),patch.object(agent.shutil,'which',return_value='/bin/nohup'),patch.object(agent.subprocess,'Popen') as launch:
            with self.assertRaisesRegex(ValueError,'日志路径已存在'):
                agent.start_task({'id':'f'*32,'command':'echo fixture','cwd':str(self.root),'log_path':str(log)})
            launch.assert_not_called()
        self.assertEqual(log.read_text(),'keep-existing')

    def test_custom_log_read_and_legacy_log_path_are_preserved(self):
        self.assertEqual(agent.describe(self.directory)['log_path'],str(self.directory/'output.log'))
        log=self.root/'custom.log';log.write_text('new-output')
        meta=agent.read(self.directory/'task.json');meta['log_path']=str(log);agent.atomic(self.directory/'task.json',meta)
        self.assertEqual(agent.task_log({'id':ID})['text'],'new-output')
        self.assertEqual(agent.describe(self.directory)['log_path'],str(log))

    def test_log_path_validation_and_root_enforcement(self):
        for log in ('relative.log',str(self.root/'missing'/'file.log'),'a\0b'):
            with self.subTest(log=log),self.assertRaises(ValueError):
                agent.start_task({'id':'0'*32,'command':'echo fixture','cwd':str(self.root),'log_path':log})
        with patch.object(agent.sys,'platform','linux'),patch.object(agent.Path,'is_dir',return_value=True):
            with self.assertRaisesRegex(ValueError,'root'):agent.handle({'action':'list'})

    def test_work_directory_leaves_login_mount_before_entering_root(self):
        with patch.object(agent,'WORK_DIRECTORY','/root'),patch.object(agent.os,'chdir') as change:
            agent.enter_working_directory()
        self.assertEqual([call.args[0] for call in change.call_args_list],['/','/root'])

    def test_process_parser_handles_spaces_and_parentheses(self):
        proc = self.root/'proc';directory=proc/'9876';directory.mkdir(parents=True)
        fields=['S','1','9876','9876','0','-1']+['0']*13+['111']
        (directory/'stat').write_text('9876 (worker (with spaces)) '+' '.join(fields))
        (directory/'cmdline').write_bytes(b'python3\0agent.py\0--worker\0')
        with patch.object(agent,'PROC',proc):
            result=agent.process(9876)
            self.assertEqual(result['ticks'],111);self.assertEqual(result['pgid'],9876)
            self.assertEqual(result['command'],'python3 agent.py --worker')

    def test_existing_process_list_excludes_other_users_foreground_and_managed_groups(self):
        proc=self.root/'process-list';proc.mkdir()
        for number in range(1,7):(proc/str(number)).mkdir()
        samples=[None,
                 {'pid':20,'pgid':20,'uid':101,'tty':0,'foreground':-1,'ticks':20,'state':'S','command':'existing nohup'},
                 {'pid':30,'pgid':30,'uid':101,'tty':1,'foreground':30,'ticks':30,'state':'S','command':'foreground'},
                 {'pid':40,'pgid':40,'uid':0,'tty':0,'foreground':-1,'ticks':40,'state':'S','command':'other owner'},
                 {'pid':50,'pgid':50,'uid':101,'tty':0,'foreground':-1,'ticks':50,'state':'S','command':'managed'},
                 {'pid':60,'pgid':60,'uid':101,'tty':1,'foreground':70,'ticks':60,'state':'S','command':'background shell job'}]
        with patch.object(agent,'PROC',proc),patch.object(agent.os,'getpgrp',return_value=99,create=True),patch.object(agent,'process',side_effect=lambda number:samples[int(number)-1]):
            rows,truncated=agent.other_processes({50})
            self.assertEqual([row['pid'] for row in rows],[60,20]);self.assertFalse(truncated)

    def test_worker_records_real_child_output_and_exit_code(self):
        # Substitute Linux probes on Windows; execute a real child and persist
        # its output/exit journal. This is not real NAS/nohup integration.
        for rc in (0,7):
            meta=agent.read(self.directory/'task.json')
            meta['command']='print("worker-output-中文"); raise SystemExit('+str(rc)+')'
            agent.atomic(self.directory/'task.json',meta)
            code="""
import importlib.util,os,sys
from pathlib import Path
spec=importlib.util.spec_from_file_location('worker',sys.argv[1]);a=importlib.util.module_from_spec(spec);spec.loader.exec_module(a)
a.PROC=Path(sys.argv[3]);a.process=lambda pid:{'pid':os.getpid(),'ticks':11};a.boot_id=lambda:'fixture'
a.os.getpgrp=lambda:os.getpid();a.signal.SIGHUP=1;a.signal.signal=lambda *args:None;a.shutil.which=lambda _:sys.executable
a.WORK_DIRECTORY=str(Path(sys.argv[2]).parent)
a.worker(Path(sys.argv[2]))
"""
            proc=self.root/'empty-proc';proc.mkdir(exist_ok=True)
            env=dict(os.environ,PYTHONIOENCODING='utf-8')
            result=subprocess.run([sys.executable,'-c',code,str(SOURCE/'remote/background_jobs.py'),str(self.directory),str(proc)],capture_output=True,env=env,timeout=10)
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertIn('worker-output-中文',result.stdout.decode('utf-8'))
            end=agent.read(self.directory/'exit.json')
            self.assertEqual(end['exit_code'],rc)
            self.assertEqual(end['state'],'completed' if rc==0 else 'failed')


class CleanupTests(unittest.TestCase):
    setUp = AgentTests.setUp
    tearDown = AgentTests.tearDown
    # Use the real record functions on an isolated temporary registry.
    def fixture(self, identifier, **extra):
        directory=self.root/identifier;directory.mkdir(exist_ok=True)
        meta={'id':identifier,'created':200,'name':'fixture','command':'true','cwd':'/root','boot':'boot-fixture',**extra}
        agent.atomic(directory/'task.json',meta)
        agent.atomic(directory/'exit.json',{'state':'completed','exit_code':0})
        (directory/'agent.py').write_text('fixture')
        return directory

    def test_reboot_removes_only_old_records_and_keeps_every_log(self):
        old=self.fixture('b'*32,boot='previous-boot',log_path=str(self.root/'custom.log'))
        (self.root/'custom.log').write_text('custom-keep')
        (old/'output.log').write_text('legacy-keep')
        (old/'unrelated.txt').write_text('unrelated-keep')
        current=self.fixture('c'*32)
        # A legacy task gets its boot identity from run.json.
        legacy=self.fixture('d'*32,boot=None)
        agent.atomic(legacy/'run.json',{'boot':'previous-boot'})
        with patch.object(agent,'boot_started',return_value=100):agent.clean_previous_boot(self.root)
        self.assertFalse((old/'task.json').exists());self.assertFalse((legacy/'task.json').exists())
        self.assertTrue((current/'task.json').exists())
        self.assertEqual((self.root/'custom.log').read_text(),'custom-keep')
        self.assertEqual((old/'output.log').read_text(),'legacy-keep')
        self.assertTrue((old/'unrelated.txt').exists())
        self.assertEqual(agent.read(self.root/'.boot.json')['boot'],'boot-fixture')

    def test_legacy_creation_time_handles_failed_tasks_without_runner(self):
        old=self.fixture('b'*32,boot=None,created=90)
        current=self.fixture('c'*32,boot=None,created=110)
        with patch.object(agent,'boot_started',return_value=100):agent.clean_previous_boot(self.root)
        self.assertFalse((old/'task.json').exists());self.assertTrue((current/'task.json').exists())
        with patch.object(agent,'boot_started',side_effect=AssertionError('same boot must not rescan')):agent.clean_previous_boot(self.root)
        with patch.object(agent,'boot_id',return_value='next-boot'),patch.object(agent,'boot_started',return_value=300):agent.clean_previous_boot(self.root)
        self.assertFalse((current/'task.json').exists())

    def test_unrecognized_ids_mismatched_metadata_and_symlinks_are_preserved(self):
        unrelated=self.root/'user-data';unrelated.mkdir();(unrelated/'task.json').write_text('keep')
        mismatched=self.fixture('b'*32,id='c'*32,boot='old')
        linked=self.fixture('d'*32,boot='old')
        original=Path.is_symlink
        with patch.object(agent,'boot_started',return_value=0),patch.object(Path,'is_symlink',autospec=True,side_effect=lambda path:path==linked or original(path)):
            agent.clean_previous_boot(self.root)
        self.assertTrue((mismatched/'task.json').exists());self.assertTrue((linked/'task.json').exists())
        self.assertEqual((unrelated/'task.json').read_text(),'keep')

    def test_same_boot_reconnect_retains_finished_and_running_tasks(self):
        finished=self.fixture('b'*32)
        active=self.fixture('c'*32);(active/'exit.json').unlink()
        with patch.object(agent,'boot_started',return_value=0):
            agent.clean_previous_boot(self.root);agent.clean_previous_boot(self.root)
        self.assertTrue((finished/'task.json').exists());self.assertTrue((active/'task.json').exists())

    def test_manual_single_cleanup_removes_only_verified_default_log(self):
        log=self.root/'managed.log';log.write_text('managed')
        info=log.stat();directory=self.fixture('b'*32,log_path=str(log),log_identity={'device':info.st_dev,'inode':info.st_ino})
        with patch.object(agent,'default_log',return_value=str(log)),patch.object(agent.os,'geteuid',return_value=info.st_uid):
            result=agent.clear_tasks({'id':'b'*32})
        self.assertEqual(result['removed'],1);self.assertEqual(result['logs_removed'],1)
        self.assertFalse(log.exists());self.assertFalse(directory.exists())

    def test_manual_bulk_preserves_custom_logs_and_running_or_unknown_tasks(self):
        log=self.root/'custom.log';log.write_text('keep')
        done=self.fixture('b'*32,log_path=str(log))
        running=self.fixture('c'*32)
        agent.atomic(running/'run.json',{'pid':333,'ticks':5,'boot':'boot-fixture'})
        unknown=self.fixture('d'*32);(unknown/'exit.json').unlink()
        with patch.object(agent,'process',return_value={'state':'S','ticks':5}),patch.object(agent.os,'killpg',create=True) as kill:
            result=agent.clear_tasks({'completed':True});kill.assert_not_called()
        self.assertEqual(result['removed'],1);self.assertEqual(result['logs_kept'],1)
        self.assertTrue(log.exists());self.assertFalse((done/'task.json').exists())
        self.assertTrue((running/'task.json').exists());self.assertTrue((unknown/'task.json').exists())

    def test_replaced_default_log_and_legacy_output_are_never_deleted(self):
        log=self.root/'managed.log';log.write_text('replaced')
        self.fixture('b'*32,log_path=str(log),log_identity={'device':-1,'inode':-1})
        legacy=self.fixture('c'*32);(legacy/'output.log').write_text('legacy')
        with patch.object(agent,'default_log',return_value=str(log)):
            result=agent.clear_tasks({'completed':True})
        self.assertTrue(log.exists());self.assertTrue((legacy/'output.log').exists())
        self.assertEqual(result['logs_removed'],0)

    def test_cleanup_handles_failed_and_force_stopped_jobs_but_not_live_runner(self):
        for state,identifier in [('failed','b'*32),('stopped','c'*32)]:
            directory=self.fixture(identifier);agent.atomic(directory/'exit.json',{'state':state})
        killed=self.fixture('d'*32);(killed/'exit.json').unlink()
        agent.atomic(killed/'run.json',{'pid':333,'ticks':5,'boot':'boot-fixture'})
        agent.atomic(killed/'stop.json',{'force':True})
        with patch.object(agent,'process',return_value=None):result=agent.clear_tasks({'completed':True})
        self.assertEqual(result['removed'],3)

    def test_new_tasks_record_boot_and_log_identity(self):
        log=self.root/'new.log'
        with patch.object(agent,'AGENT_SOURCE',api.AGENT,create=True),patch.object(agent.shutil,'which',return_value='/bin/nohup'),patch.object(agent.subprocess,'Popen'),patch.object(agent.time,'sleep'):
            result=agent.start_task({'id':'b'*32,'command':'echo fixture','log_path':str(log)})
        self.assertEqual(result['boot'],'boot-fixture');self.assertEqual(result['log_identity']['inode'],log.stat().st_ino)


class PathPreparationTests(unittest.TestCase):
    def test_existing_single_path_is_quoted_as_one_literal_bash_argument(self):
        bash=Path('C:/Program Files/Git/bin/bash.exe')
        if not bash.exists():self.skipTest('Git Bash unavailable')
        for path in ('/volume1/UserFolder/ugreen/Online Document/影视/李钊&马瑞泽&苏格子&何雨桐&王嘉禾',
                     "/tmp/O'Brien (资料)&$(printf BAD)&`printf BAD`",'/tmp/a;name|literal'):
            with self.subTest(path=path):
                with patch.object(agent.os.path,'lexists',side_effect=lambda value:value==path):
                    prepared=agent.prepare_command('rm -rf '+path)
                self.assertTrue(prepared['changed'])
                command='capture() { printf "%s\\0" "$@"; }; '+prepared['command'].replace('rm ','capture ',1)
                result=subprocess.run([str(bash),'--noprofile','--norc','-c',command],capture_output=True,timeout=10)
                self.assertEqual(result.returncode,0,result.stderr)
                self.assertEqual(result.stdout.decode('utf-8').split('\0')[:-1],['-rf',path])

    def test_existing_quotes_globs_pipelines_multiline_and_multiple_paths_are_preserved(self):
        for command in ("rm -rf '/tmp/quoted & path'",'du -sh /volume1/* | sort -rh','du -sh * | sort -rh',
                        'rm -rf /tmp/a /tmp/b','ls /tmp/a | sort','echo start\nls /tmp/a',"cat '/tmp/a' '/tmp/b'",
                        r'rm /tmp/already\ escaped\ \&\ path',"rm /tmp/'quoted & path'"):
            with self.subTest(command=command):self.assertEqual(agent.prepare_command(command),{'command':command,'changed':False})

    def test_unverified_or_ambiguous_paths_are_blocked_without_running_shell(self):
        for command in ('rm -rf /volume1/Online Document/李钊&苏格子','du /tmp/a b | sort','rm /tmp/a /tmp/b with space&c'):
            with self.subTest(command=command),patch.object(agent.os.path,'lexists',return_value=False),patch.object(agent.subprocess,'Popen') as launch:
                with self.assertRaisesRegex(ValueError,'加引号'):agent.prepare_command(command)
                launch.assert_not_called()


class ApiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.connection=Mock();self.connection.is_closed.return_value=False
        self.connection.run=AsyncMock(return_value=types.SimpleNamespace(exit_status=0,stdout=json.dumps({'ok':True,'data':{'jobs':[],'processes':[]}}),stderr=''))
        async def run(command, **kwargs):
            payload=json.loads(base64.b64decode(shlex.split(command)[-1]))
            if payload['action']=='prepare':
                return types.SimpleNamespace(exit_status=0,stdout=json.dumps({'ok':True,'data':agent.prepare_command(payload['command'])}),stderr='')
            return self.connection.run.return_value
        self.connection.run.side_effect=run
        self.session=types.SimpleNamespace(status='connected',conn=self.connection,username='fixture',password='fixture-secret',tool_token='fixture-token')
        def get(sid):
            if sid!='fixture-sid': raise web.HTTPNotFound()
            return self.session
        app=web.Application();api.install(app,get)
        self.client=TestClient(TestServer(app));await self.client.start_server()
        self.headers={'X-SSH-Tasks':'1','X-Tool-Token':'fixture-token'}

    async def asyncTearDown(self): await self.client.close()

    async def post(self,**body):
        return await self.client.post('/api/background-tasks',headers=self.headers,json={'sid':'fixture-sid','id':ID,'command':'echo fixture',**body})

    def decoded_request(self):
        command=self.connection.run.call_args.args[0]
        parts=shlex.split(command)
        return command,json.loads(base64.b64decode(parts[-1]))

    def actions(self):
        return [json.loads(base64.b64decode(shlex.split(call.args[0])[-1]))['action'] for call in self.connection.run.call_args_list]

    async def test_open_lists_only_and_never_starts(self):
        response=await self.client.get('/api/background-tasks?sid=fixture-sid',headers=self.headers)
        self.assertEqual(response.status,200)
        self.assertEqual(self.decoded_request()[1],{'action':'list'})

    async def test_stale_list_token_never_reads_another_connection(self):
        response=await self.client.get('/api/background-tasks?sid=fixture-sid',headers={**self.headers,'X-Tool-Token':'previous-connection'})
        self.assertEqual(response.status,409)
        self.assertEqual((await response.json())['code'],'connection_changed')
        self.connection.run.assert_not_awaited()

    async def test_replaced_connection_discards_reply_even_if_token_is_unchanged(self):
        async def run(*args,**kwargs):
            self.session.conn=Mock()
            return types.SimpleNamespace(exit_status=0,stdout='{"ok":true,"data":{}}')
        self.connection.run.side_effect=run
        response=await self.post()
        self.assertEqual(response.status,409)
        self.assertEqual((await response.json())['code'],'connection_changed')

    async def test_shell_specials_and_multiline_are_encoded_as_data(self):
        command='printf "%s" \'a; $(echo literal)\'\r\necho end'
        self.assertEqual((await self.post(command=command)).status,200)
        remote,payload=self.decoded_request()
        self.assertNotIn('$(echo literal)',remote)
        self.assertEqual(payload['command'],command.replace('\r\n','\n'))
        self.assertEqual(payload['id'],ID)
        self.assertEqual(self.connection.run.call_args.kwargs['input'],'fixture-secret\n')

    async def test_sudo_root_is_mandatory_and_password_only_uses_stdin(self):
        await self.post(as_root=False)
        command,_=self.decoded_request()
        self.assertTrue(command.startswith("cd / && sudo -S -p '' -H -u root -- python3"))
        self.assertNotIn(self.session.password,command)
        self.assertEqual(self.connection.run.call_args.kwargs['input'],'fixture-secret\n')
        self.session.username='root';await self.post()
        self.assertTrue(self.decoded_request()[0].startswith('cd / && python3 -I'))
        self.assertIsNone(self.connection.run.call_args.kwargs['input'])
        self.session.username='fixture';self.session.password='';await self.post()
        self.assertTrue(self.decoded_request()[0].startswith('cd / && sudo -n -H -u root --'))

    async def test_request_cannot_change_the_fixed_root_working_directory(self):
        response=await self.post(cwd='/volume1/home/ignored')
        self.assertEqual(response.status,200)
        self.assertEqual(self.decoded_request()[1]['cwd'],'/root')

    async def test_deletion_only_preflights_before_confirmation_and_never_starts(self):
        response=await self.post(command='rm -rf /tmp/synthetic-never-executed',log_path='/tmp/test.log')
        self.assertEqual(response.status,409)
        challenge=await response.json();self.assertEqual(challenge['code'],'confirmation_required')
        self.assertEqual(self.actions(),['prepare'])
        response=await self.post(command='rm -rf /tmp/synthetic-never-executed',log_path='/tmp/test.log',confirmation=challenge['confirmation'])
        self.assertEqual(response.status,200);self.assertEqual(self.actions(),['prepare','prepare','start'])
        self.assertNotIn('confirmation',self.decoded_request()[1])

    async def test_confirmation_is_bound_to_all_fields_connection_and_expiry(self):
        command='find /tmp/synthetic-never-executed -delete'
        with patch.object(api.time,'time',return_value=1800000000):
            challenge=await (await self.post(command=command)).json()
            for changes in ({'command':command+'; echo changed'},{'name':'changed'},{'log_path':'/tmp/changed.log'},{'id':'b'*32}):
                response=await self.post(**dict({'command':command,'confirmation':challenge['confirmation']},**changes))
                self.assertEqual(response.status,409)
            self.session.tool_token='new-token';self.headers['X-Tool-Token']='new-token'
            self.assertEqual((await self.post(command=command,confirmation=challenge['confirmation'])).status,409)
            self.session.tool_token='fixture-token';self.headers['X-Tool-Token']='fixture-token'
        with patch.object(api.time,'time',return_value=1800000301):
            self.assertEqual((await self.post(command=command,confirmation=challenge['confirmation'])).status,409)
        self.assertTrue(all(action=='prepare' for action in self.actions()))

    async def test_log_path_is_validated_and_passed_as_data(self):
        log='/tmp/log with $(literal).log'
        self.assertEqual((await self.post(log_path=log)).status,200)
        command,payload=self.decoded_request();self.assertNotIn(log,command);self.assertEqual(payload['log_path'],log)
        self.assertEqual((await self.post(log_path='a\0b')).status,400)

    async def test_bad_origin_missing_header_and_stale_token_do_not_execute(self):
        for headers in ({},{**self.headers,'Origin':'https://evil.test'},{**self.headers,'X-Tool-Token':'old'}):
            response=await self.client.post('/api/background-tasks',headers=headers,json={'sid':'fixture-sid','id':ID,'command':'echo fixture'})
            self.assertIn(response.status,(403,409))
        self.connection.run.assert_not_awaited()

    async def test_missing_disconnected_or_invalid_session_does_not_execute(self):
        self.assertEqual((await self.post(sid='missing')).status,404)
        self.session.status='closed';self.assertEqual((await self.post()).status,409)
        self.session.status='connected'
        for values in ({'id':'../../etc'},{'command':''},{'command':'x'*16001},{'command':'a\0b'}):
            self.assertEqual((await self.post(**values)).status,400)
        self.connection.run.assert_not_awaited()

    async def test_remote_dependencies_invalid_response_and_timeout_are_errors(self):
        self.connection.run.side_effect=None
        for status,out,err,expected in [(127,'','python3: not found',502),(0,'invalid','',502),(0,json.dumps({'ok':False,'message':'fixture denied'}),'',400)]:
            self.connection.run.return_value=types.SimpleNamespace(exit_status=status,stdout=out,stderr=err)
            self.assertEqual((await self.post()).status,expected)
        self.connection.run.side_effect=asyncio.TimeoutError()
        response=await self.post();self.assertEqual(response.status,504)
        self.assertIn('可能已启动',(await response.json())['message'])

    async def test_connection_changed_discards_old_reply(self):
        async def run(*args,**kwargs):
            self.session.tool_token='new-token'
            return types.SimpleNamespace(exit_status=0,stdout='{"ok":true,"data":{}}')
        self.connection.run.side_effect=run
        self.assertEqual((await self.post()).status,409)

    async def test_log_read_and_stop_use_only_job_identifier(self):
        response=await self.client.get('/api/background-tasks/log?sid=fixture-sid&id='+ID,headers=self.headers)
        self.assertEqual(response.status,200);self.assertEqual(self.decoded_request()[1],{'action':'log','id':ID})
        response=await self.client.post('/api/background-tasks/stop',headers=self.headers,json={'sid':'fixture-sid','id':ID,'force':True,'pid':1})
        self.assertEqual(response.status,200);self.assertEqual(self.decoded_request()[1],{'action':'stop','id':ID,'force':True})

    async def test_path_preflight_returns_final_command_and_confirmation_binds_it(self):
        raw='rm -rf /volume1/Online Document/李钊&苏格子'
        final="rm -rf '/volume1/Online Document/李钊&苏格子'"
        with patch.object(agent.os.path,'lexists',side_effect=lambda value:value=='/volume1/Online Document/李钊&苏格子'):
            response=await self.post(command=raw)
        challenge=await response.json();self.assertEqual(response.status,409)
        self.assertEqual(challenge['normalized_command'],final);self.assertEqual(self.actions(),['prepare'])
        response=await self.post(command=final,confirmation=challenge['confirmation'])
        self.assertEqual(response.status,200);self.assertEqual(self.decoded_request()[1]['command'],final)
        response=await self.post(command=final+' /tmp/other',confirmation=challenge['confirmation'])
        self.assertEqual(response.status,409)

    async def test_clear_endpoint_validates_binding_and_passes_no_user_log_paths(self):
        url='/api/background-tasks/clear'
        for body in ({'id':ID},{'completed':True}):
            response=await self.client.post(url,headers=self.headers,json={'sid':'fixture-sid','log_path':'/etc/never-delete',**body})
            self.assertEqual(response.status,200)
            self.assertNotIn('log_path',self.decoded_request()[1]);self.assertEqual(self.decoded_request()[1]['action'],'clear')
        before=self.connection.run.await_count
        response=await self.client.post(url,headers={**self.headers,'X-Tool-Token':'old'},json={'sid':'fixture-sid','completed':True})
        self.assertEqual(response.status,409);self.assertEqual(self.connection.run.await_count,before)


class DeletionDetectionTests(unittest.TestCase):
    def test_common_deletion_wrappers_multiline_and_scripts(self):
        for command in ('rm -rf /tmp/fixture','sudo /bin/rm -f -- /tmp/fixture',"bash -c 'rm -rf /tmp/fixture'",'echo begin\nfind /tmp/fixture -type f -delete','find /tmp/fixture -exec rm {} +','rmdir /tmp/fixture','unlink /tmp/fixture','shred -u /tmp/fixture','rsync -a --delete /tmp/a/ /tmp/b/',"python3 -c 'import shutil; shutil.rmtree(\"/tmp/fixture\")'",'git clean -fd','wipefs -a /dev/fixture','r\\\nm -f /tmp/fixture'):
            with self.subTest(command=command):self.assertTrue(api.destructive_reason(command))

    def test_regular_commands_do_not_require_confirmation(self):
        for command in ('tail -f /var/log/syslog','tar -czf /tmp/logs.tar.gz /var/log','echo normal','printf "fixture\\n"','uname -a','systemctl status ssh','ls /tmp/firmware'):
            with self.subTest(command=command):self.assertEqual(api.destructive_reason(command),'')


if __name__=='__main__': unittest.main()

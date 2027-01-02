"""Architecture, corruption and actual shell transfer without an SFTP server."""
import asyncio
import ast
import hashlib
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'source'))
import btdu_tool
from ssh_core import Session


class TransferTests(unittest.TestCase):
    def test_pinned_official_elfs_match_architecture_and_hash(self):
        for arch in btdu_tool.ASSETS:
            info, data = btdu_tool.asset(arch)
            self.assertEqual(hashlib.sha256(data).hexdigest(), info['sha256'])
        self.assertEqual(btdu_tool.asset('arm64')[0]['architecture'], 'aarch64')
        with self.assertRaisesRegex(ValueError, '不支持'):
            btdu_tool.asset('armv7l')

    def test_corruption_rejected_before_transfer(self):
        with patch.object(Path, 'read_bytes', return_value=b'bad'):
            with self.assertRaisesRegex(ValueError, '校验失败'):
                btdu_tool.asset('x86_64')

    def test_real_shell_accepts_sudo_consumed_or_unconsumed_password_and_preserves_old_file_on_corruption(self):
        bash = 'C:/Program Files/Git/bin/bash.exe' if os.name == 'nt' else shutil.which('bash')
        if not bash or not Path(bash).is_file():
            self.skipTest('Bash unavailable')
        with tempfile.TemporaryDirectory(prefix='btdu-transfer-') as folder:
            root = Path(folder).as_posix()
            for arch in btdu_tool.ASSETS:
                info, data = btdu_tool.asset(arch)
                target = Path(folder) / info['filename']
                script, payload = btdu_tool.transfer({**info, 'path': target.as_posix()}, data)
                script = script.replace('cd /root', 'cd ' + shlex.quote(root)).replace('mktemp /root/', 'mktemp ' + root + '/')
                for header in ('', 'fixture-password\n'):
                    result = subprocess.run([bash, '-c', script], input=(header + payload).encode(), capture_output=True, timeout=30)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(target.read_bytes(), data)
                old = b'previous-executable'; target.write_bytes(old)
                result = subprocess.run([bash, '-c', script], input=(payload[:-24] + '\n').encode(), capture_output=True, timeout=30)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(target.read_bytes(), old)
                self.assertFalse(list(Path(folder).glob('.nas-btdu-upload.*')))

    def test_existing_directory_cannot_be_mistaken_for_an_installed_file(self):
        bash = 'C:/Program Files/Git/bin/bash.exe' if os.name == 'nt' else shutil.which('bash')
        if not bash or not Path(bash).is_file():
            self.skipTest('Bash unavailable')
        with tempfile.TemporaryDirectory(prefix='btdu-directory-') as folder:
            root = Path(folder).as_posix()
            info, data = btdu_tool.asset('x86_64')
            target = Path(folder) / info['filename']
            target.mkdir()
            script, payload = btdu_tool.transfer({**info, 'path': target.as_posix()}, data)
            script = script.replace('cd /root', 'cd ' + shlex.quote(root)).replace('mktemp /root/', 'mktemp ' + root + '/')
            result = subprocess.run([bash, '-c', script], input=payload.encode(), capture_output=True, timeout=30)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(list(target.iterdir()), [])
            self.assertFalse(list(Path(folder).glob('.nas-btdu-upload.*')))


class SessionTests(unittest.IsolatedAsyncioTestCase):
    def session(self, arch='x86_64'):
        s = Session('btdu-test', 'NAS', 'offline-nas', 22, 'tester', 'fixture-password', None, None)
        info, _ = btdu_tool.asset(arch)
        s.conn = SimpleNamespace(run=AsyncMock(return_value=SimpleNamespace(returncode=0, stdout=info['sha256'] + '\n', stderr='')))
        async def command(cmd):
            if cmd == 'uname -m': return arch
            if cmd.startswith('findmnt'): return json.dumps({'filesystems':[{'target':'/volume1','fstype':'btrfs'}]})
            return ''
        s._tool_run = AsyncMock(side_effect=command)
        s._sudo_run = AsyncMock(return_value=SimpleNamespace(returncode=0, stdout=json.dumps({'filesystems':[{'target':'/volume1','fstype':'btrfs'}]}), stderr=''))
        return s

    async def test_home_denied_only_strips_matching_shell_startup(self):
        startup = ('Could not chdir to home directory /home/test9: Permission denied\n'
                   'bash: /home/test9/.bashrc: Permission denied\n'
                   '/bin/bash: /home/test9/.bashrc: Permission denied\n')
        for channel in ('stdout','stderr'):
            s=self.session();r=s._sudo_run.return_value
            setattr(r,channel,startup+getattr(r,channel))
            self.assertEqual((await s.btdu_info())['mounts'],['/volume1'])
        for rc,error in [(0,'findmnt: Permission denied'),(0,'bash: /root/.bashrc: Permission denied'),
                         (1,'sudo: authentication failure'),(2,'')]:
            s=self.session();r=s._sudo_run.return_value
            r.returncode=rc;r.stderr=startup+error
            if rc:r.stdout=''
            result=await s.btdu_info()
            self.assertFalse(result['ok']);self.assertNotIn('Could not chdir',result['msg'])
            self.assertIn(error or '退出码 2',result['msg'])

    async def test_both_architectures_transfer_without_any_sftp_api(self):
        for arch in btdu_tool.ASSETS:
            s = self.session(arch)
            result = await s.btdu_install('/volume1')
            self.assertTrue(result['ok'], result)
            self.assertEqual(result['command'], '/root/btdu-static-' + arch + ' /volume1')
            command = s.conn.run.call_args.args[0]
            self.assertNotIn('fixture-password', command)
            self.assertIn('base64', command)
            self.assertTrue(s.conn.run.call_args.kwargs['input'].startswith('fixture-password\nNAS_BTDU_'))

    async def test_mount_injection_and_failed_transfer_never_report_success(self):
        s = self.session()
        self.assertFalse((await s.btdu_install('/volume1; reboot'))['ok'])
        s.conn.run.assert_not_awaited()
        s.conn.run.return_value = SimpleNamespace(returncode=1, stdout='', stderr='sudo denied')
        self.assertFalse((await s.btdu_install('/volume1'))['ok'])

    async def test_home_mounts_are_omitted_without_hiding_storage_volumes(self):
        s = self.session()
        s._sudo_run.return_value.stdout = json.dumps({'filesystems': [
            {'target': '/home', 'fstype': 'btrfs', 'children': [
                {'target': '/volume5', 'fstype': 'btrfs'},
                {'target': '/home/user', 'fstype': 'btrfs'}]},
            {'target': '/home/', 'fstype': 'btrfs'},
            {'target': '/volume5', 'fstype': 'btrfs'},
            {'target': '/volume5/home', 'fstype': 'btrfs'},
            {'target': '/volume6', 'fstype': 'ext4'}]})
        self.assertEqual((await s.btdu_info())['mounts'], ['/volume5', '/volume5/home'])

    async def test_stale_home_selection_is_rejected_before_upload(self):
        s = self.session()
        s._sudo_run.return_value.stdout = json.dumps({'filesystems': [
            {'target': '/home', 'fstype': 'btrfs'},
            {'target': '/volume5', 'fstype': 'btrfs'}]})
        result = await s.btdu_install('/home')
        self.assertFalse(result['ok'])
        s.conn.run.assert_not_awaited()

    async def test_verified_existing_tool_is_reused_without_upload(self):
        for arch in btdu_tool.ASSETS:
            s = self.session(arch)
            original = s._tool_run.side_effect
            digest = btdu_tool.asset(arch)[0]['sha256']
            async def existing(command):
                if command.startswith('if test -f '):
                    return digest + '  /root/btdu-static-' + arch + '\n'
                return await original(command)
            s._tool_run.side_effect = existing
            result = await s.btdu_install('/volume1')
            self.assertTrue(result['ok'], result)
            self.assertTrue(result['already_installed'])
            self.assertEqual(result['msg'], '已存在工具，无需重复注入')
            self.assertEqual(result['command'], '/root/btdu-static-' + arch + ' /volume1')
            s.conn.run.assert_not_awaited()

    async def test_mismatched_existing_tool_is_replaced_after_verification(self):
        s = self.session()
        original = s._tool_run.side_effect
        async def corrupted(command):
            if command.startswith('if test -f '):
                return 'bad-digest  /root/btdu-static-x86_64\n'
            return await original(command)
        s._tool_run.side_effect = corrupted
        result = await s.btdu_install('/volume1')
        self.assertTrue(result['ok'], result)
        self.assertFalse(result['already_installed'])
        s.conn.run.assert_awaited_once()

    async def test_reconnect_cannot_merge_old_transfer_result(self):
        s = self.session()
        async def reconnected(*args, **kwargs):
            s.tool_token = 'new-generation'
            return SimpleNamespace(returncode=0, stdout='', stderr='')
        s.conn.run.side_effect = reconnected
        result = await s.btdu_install('/volume1')
        self.assertFalse(result['ok'])
        self.assertIn('连接已改变', result['msg'])

    async def test_no_mounted_btrfs_still_allows_install_without_a_command(self):
        s = self.session()
        s._sudo_run.return_value = SimpleNamespace(returncode=1, stdout='', stderr='')
        info = await s.btdu_info()
        self.assertTrue(info['ok'])
        self.assertEqual(info['mounts'], [])
        result = await s.btdu_install('')
        self.assertTrue(result['ok'], result)
        self.assertTrue(result['installed'])
        self.assertEqual(result['command'], '')
        self.assertFalse((await s.btdu_install('/volume1'))['ok'])

    async def test_http_install_rejects_a_stale_connection_token(self):
        from aiohttp import web
        tree = ast.parse((Path(__file__).resolve().parents[1] / 'source/main.py').read_text('utf-8-sig'))
        selected = [n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                    and n.name in ('_tool_session', 'json_tool', 'json_err', 'api_btdu_install')]
        s = self.session()
        s.btdu_install = AsyncMock(return_value={'ok': True, 'installed': True})
        ns = {'web': web, 'get_session': lambda sid: s}
        exec(compile(ast.Module(body=selected, type_ignores=[]), '<btdu-api>', 'exec'), ns)
        response = await ns['api_btdu_install'](SimpleNamespace(query={'sid': s.sid, 'token': 'old', 'mount': '/volume1'}))
        self.assertEqual(response.status, 409)
        s.btdu_install.assert_not_awaited()
        response = await ns['api_btdu_install'](SimpleNamespace(query={'sid': s.sid, 'token': s.tool_token, 'mount': '/volume1'}))
        self.assertTrue(json.loads(response.text)['ok'])
        s.btdu_install.assert_awaited_once_with('/volume1')


if __name__ == '__main__': unittest.main()

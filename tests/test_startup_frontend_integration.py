"""真实 UpdateRuntime + UpdateClient + 完整前端；仅 loopback 临时签名源，不导入 main。"""
import argparse
import asyncio
import base64
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
BROWSER = ROOT / 'tests/startup_browser_regression.cjs'
LEGACY_SHA256 = '854db3ffdbdfe8977ea0fcdf29927ca672f225410295befaf68cdd00033bcc0b'


def extract_legacy(exe, output):
    """只读验证和提取指定 2.14 public，不运行 EXE 或归档 Python。"""
    from PyInstaller.archive.readers import CArchiveReader
    exe, output = Path(exe).resolve(), Path(output).resolve()
    original = exe.read_bytes()
    if hashlib.sha256(original).hexdigest() != LEGACY_SHA256:
        raise ValueError('历史 EXE SHA-256 与已核验 2.14 不一致')
    if output.exists() and any(output.iterdir()):
        raise ValueError('提取目标必须为空，禁止覆盖已有证据')
    archive = CArchiveReader(str(exe))
    files = {}
    for name in archive.toc:
        normalized = name.replace('\\', '/')
        if not normalized.startswith('public/'):
            continue
        relative = normalized.removeprefix('public/')
        target = (output / relative).resolve()
        if not target.is_relative_to(output) or target == output:
            raise ValueError('归档资源路径越界')
        data = archive.extract(name)
        if not isinstance(data, bytes):
            raise ValueError('归档资源不是字节')
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        files[relative] = hashlib.sha256(data).hexdigest()
    if not {'index.html', 'js/app.js'} <= files.keys():
        raise ValueError('归档缺少完整前端入口')
    if exe.read_bytes() != original:
        raise ValueError('历史 EXE 在提取时发生变化')
    (output / 'extraction.json').write_text(json.dumps({
        'exeSha256': LEGACY_SHA256, 'executedArchiveCode': False, 'files': files,
    }, ensure_ascii=False, indent=2), encoding='utf-8')


class StartupFrontendIntegrationTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.output = Path(os.environ.get('REGRESSION_OUTPUT_DIR') or
                          tempfile.mkdtemp(prefix='ssh-startup-integration-')) / 'integration'
        cls.output.mkdir(parents=True, exist_ok=True)
        cls.node = os.environ.get('NODE') or shutil.which('node')
        env = dict(os.environ, PYTHON=sys.executable)
        if cls.node:
            probe = subprocess.run([cls.node, str(BROWSER), '--probe', '--output-dir',
                                    str(cls.output / 'probe')], env=env,
                                   capture_output=True, text=True, encoding='utf-8', timeout=45)
            reason = probe.stdout + probe.stderr if probe.returncode else ''
        else:
            reason = '未找到 Node；请通过 PATH 或 NODE 指定已有 Node 22'
        if reason:
            (cls.output / 'prerequisites.json').write_text(json.dumps({
                'passed': False, 'reason': reason,
                'required': os.environ.get('SSH_CLIENT_REQUIRE_BROWSER') == '1',
            }, ensure_ascii=False, indent=2), encoding='utf-8')
            if os.environ.get('SSH_CLIENT_REQUIRE_BROWSER') == '1':
                raise AssertionError('CI 必须运行浏览器，不能 skip：' + reason)
            raise unittest.SkipTest('浏览器集成先决条件缺失（不是通过）：' + reason)

    async def test_real_runtime_signed_source_to_frontend(self):
        from aiohttp import web
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec, utils
        sys.path.insert(0, str(ROOT / 'source'))
        import update_runtime as runtime
        import updater

        report = {'passed': False, 'scope': '真实 Runtime/Client/status + 本地临时签名源 + 完整前端',
                  'requests': [], 'connections': [], 'violations': [], 'status': [], 'manifestGets': []}
        started = time.monotonic()
        clock = lambda: round((time.monotonic() - started) * 1000)
        key = ec.generate_private_key(ec.SECP256R1())
        public = base64.b64encode(key.public_key().public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)).decode()
        fields = ['product', 'version', 'package', 'size', 'sha256', 'notes']
        value = dict(product=updater.PRODUCT, version='2.16',
                     package='2.16/ugreen-NAS-SSH-Client-v2.16.exe', size=123,
                     sha256=hashlib.sha256(b'fixture-not-a-package').hexdigest(),
                     notes='仅用于本地启动更新回归；不提供包，不下载安装。')
        payload = json.dumps([value[k] for k in fields], ensure_ascii=False, separators=(',', ':')).encode()
        r, s = utils.decode_dss_signature(key.sign(payload, ec.ECDSA(hashes.SHA256())))
        value['sig'] = base64.b64encode(r.to_bytes(32, 'big') + s.to_bytes(32, 'big')).decode()
        # 验证生产公钥不会信任此 fixture；只向本次客户端显式注入临时公钥。
        updater.verify_manifest(value, public)
        with self.assertRaises(updater.UpdateError):
            updater.verify_manifest(value)
        real_client = updater.UpdateClient
        rt = None
        runner = None
        child = None
        temp = tempfile.TemporaryDirectory(prefix='ssh-startup-data-')
        original_connect = socket.socket.connect
        original_connect_ex = socket.socket.connect_ex

        def guard_connect(sock, address, original):
            if sock.family in (socket.AF_INET, socket.AF_INET6):
                host, port = address[:2]
                if not ipaddress.ip_address(host).is_loopback:
                    report['violations'].append(['非 loopback 连接', host, port])
                    raise AssertionError('禁止连接 loopback 以外地址')
                report['connections'].append([host, port])
            return original(sock, address)

        @web.middleware
        async def evidence(request, handler):
            entry = {'atMs': clock(), 'method': request.method, 'path': request.path}
            report['requests'].append(entry)
            if request.method != 'GET' or request.path.startswith('/api/update/') and request.path != '/api/update/status':
                report['violations'].append(entry)
                raise web.HTTPForbidden()
            response = await handler(request)
            if request.path == '/api/update/status':
                body = json.loads(response.body)
                report['status'].append({'atMs': clock(), 'response': body['data']})
                # 从首次浏览器真实 GET 后起算 runtime 的默认 3 秒启动延迟。
                if len(report['status']) == 1:
                    asyncio.get_running_loop().call_soon(rt.start)
            return response

        app = web.Application(middlewares=[evidence])

        async def manifest(request):
            report['manifestGets'].append(clock())
            await asyncio.sleep(1.5)
            return web.json_response(value)

        async def index(request):
            html = (ROOT / 'source/public/index.html').read_text(encoding='utf-8')
            return web.Response(text=html.replace('__THEME__', 'dark').replace('__SETTINGS__', '{}'),
                                content_type='text/html')

        async def fixture(request):
            data = {'/api/health': {'status': 'ok'}, '/api/version': {'short': '2.15.1', 'full': '2.15.1'},
                    '/api/sessions': [], '/api/saved': [], '/api/termsnap/list': {'hosts': []}}[request.path]
            return web.json_response({'ok': True, 'data': data})

        async def favicon(request):
            return web.Response(status=204)

        async def forbidden(request):
            report['violations'].append({'path': request.path, 'method': request.method})
            raise web.HTTPForbidden()

        # 先绑定随机 loopback 端口，再安装真实 Runtime；禁止改 status/startup 状态机。
        # 使用预绑定 socket 避免挑选空闲端口后的竞争。
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.bind(('127.0.0.1', 0))
        port = listener.getsockname()[1]
        origin = f'http://127.0.0.1:{port}'
        source = origin + '/fixture/'
        def make_client(**kwargs):
            self.assertEqual(kwargs['source'], source)
            kwargs.update(public_key=public, share_source=None)
            return real_client(**kwargs)

        try:
            with mock.patch.object(runtime.updater, 'UpdateClient', side_effect=make_client), \
                 mock.patch.object(runtime, 'boot_log', side_effect=lambda text: report.setdefault('logs', []).append(text)), \
                 mock.patch.object(socket.socket, 'connect', lambda sock, address: guard_connect(sock, address, original_connect)), \
                 mock.patch.object(socket.socket, 'connect_ex', lambda sock, address: guard_connect(sock, address, original_connect_ex)):
                rt = runtime.UpdateRuntime(SimpleNamespace(_sessions={}), temp.name,
                                           {'auto_update_check': True, 'lan_update_source': source},
                                           lambda: '2.15.1.20261023-1200',
                                           lambda: self.fail('禁止配置落盘'), lambda: self.fail('禁止重启'))
                self.assertEqual(type(rt.client), real_client)
                # evidence 保持最外层，既记录真正 Runtime 响应，又对所有写接口拒绝放行。
                rt.install(app)
                app.middlewares.remove(evidence)
                app.middlewares.insert(0, evidence)
                app.router.add_get('/', index)
                app.router.add_get('/favicon.ico', favicon)
                app.router.add_get('/fixture/latest.json', manifest)
                for route in ['/api/health', '/api/version', '/api/sessions', '/api/saved', '/api/termsnap/list']:
                    app.router.add_get(route, fixture)
                app.router.add_static('/static/', ROOT / 'source/public', follow_symlinks=False)
                app.router.add_route('*', '/{tail:.*}', forbidden)
                runner = web.AppRunner(app, access_log=None)
                await runner.setup()
                await web.SockSite(runner, listener).start()
                env = dict(os.environ, PYTHON=sys.executable)
                child = await asyncio.create_subprocess_exec(
                    self.node, str(BROWSER), '--url', origin, '--output-dir', str(self.output),
                    env=env, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
                stdout, stderr = await asyncio.wait_for(child.communicate(), 100)
                (self.output / 'node-stdout.log').write_bytes(stdout)
                (self.output / 'node-stderr.log').write_bytes(stderr)
                self.assertEqual(child.returncode, 0, stdout.decode('utf-8', errors='replace') + stderr.decode('utf-8', errors='replace'))
                statuses = report['status']
                self.assertEqual(statuses[0]['response']['startup_check'], 'pending')
                self.assertEqual(statuses[0]['response']['state'], 'idle')
                self.assertFalse(statuses[0]['response']['busy'])
                self.assertTrue(any(x['response']['startup_check'] == 'checking' and x['response']['busy'] for x in statuses))
                self.assertEqual(statuses[-1]['response']['startup_check'], 'done')
                self.assertEqual(statuses[-1]['response']['current'], '2.15.1')
                self.assertEqual(statuses[-1]['response']['version'], '2.16')
                self.assertEqual(rt.client.manifest, value)
                self.assertEqual(len(report['manifestGets']), 1)
                self.assertGreaterEqual(report['manifestGets'][0] - statuses[0]['atMs'], 2900)
                self.assertEqual(report['violations'], [])
                self.assertFalse((Path(temp.name) / 'updates/downloads').exists(), '不得下载或创建包')
                self.assertNotIn('main', sys.modules)
                self.assertNotIn('webview', sys.modules)
                report['passed'] = True
        except BaseException as error:
            report['error'] = repr(error)
            raise
        finally:
            if child and child.returncode is None:
                child.terminate()
                await child.communicate()
            if rt:
                await rt.close()
                report['runtimeClosed'] = rt._auto_task is None or rt._auto_task.done()
            if runner:
                await runner.cleanup()
            listener.close()
            temp.cleanup()
            report['serverClosed'] = True
            report['childReaped'] = child is None or child.returncode is not None
            (self.output / 'backend-results.json').write_text(
                json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')


if __name__ == '__main__':
    if '--extract-legacy-exe' in sys.argv:
        parser = argparse.ArgumentParser(description='只读验证历史归档并提取前端')
        parser.add_argument('--extract-legacy-exe', required=True)
        parser.add_argument('--output-dir', required=True)
        options = parser.parse_args()
        extract_legacy(options.extract_legacy_exe, options.output_dir)
    else:
        unittest.main()

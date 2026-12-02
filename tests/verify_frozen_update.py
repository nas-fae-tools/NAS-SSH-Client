"""仅隔离验证正式冻结 EXE 的更新和健康失败回滚，不修改产品源码。"""
from __future__ import annotations

import argparse
import ast
import ctypes
from ctypes import wintypes
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
import marshal
import os
from pathlib import Path
import re
import socket
import subprocess
import struct
import sys
import threading
import time
import traceback
import uuid
import zlib

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'extracted'))
import rebuild_v210 as rebuild
from PyInstaller.archive.readers import CArchiveReader, ZlibArchiveReader
import PyInstaller


def require(value, message):
    if not value:
        raise AssertionError(message)


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def read_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def write_json(path, value):
    Path(path).write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')


def source_hashes():
    return {str(p.relative_to(ROOT)): sha(p) for p in sorted((ROOT / 'source').rglob('*')) if p.is_file()}


def make_fixture(base, destination, work, identity, old=False, fault=False):
    """保持所有非 main 归档压缩字节，仅隔离名称；旧 fixture 降版本资源。"""
    ar = CArchiveReader(str(base))
    whole = base.read_bytes()
    text = (ROOT / 'source/main.py').read_text(encoding='utf-8-sig')
    original = marshal.loads(ar.extract('main'))
    require(original == compile(text, 'main.py', 'exec'), '正式 main 与当前产品源码编译不一致')
    changes = {
        'APP_MUTEX_NAME = "NAS-SSH-Client-UGREEN"': f'APP_MUTEX_NAME = "FROZEN-VALIDATION-{identity}"',
        'WINDOW_TITLE = "NAS SSH 客户端 · 小王爷开发"': f'WINDOW_TITLE = "隔离更新验证 {identity}"',
    }
    for before, after in changes.items():
        require(text.count(before) == 1, '测试名称替换位置不唯一')
        text = text.replace(before, after)
    if fault:
        marker = 'from update_runtime import UpdateRuntime'
        require(text.count(marker) == 1, '故障注入位置不唯一')
        text = text.replace(marker, 'if len(sys.argv) == 4 and sys.argv[1] == "--after-update":\n    raise SystemExit(86)\n\n' + marker)
    code = compile(text, 'main.py', 'exec')
    ast.parse(text)
    boot = whole[:ar._start_offset]
    if old:
        resources, protected, end = rebuild._pe_snapshot(boot)
        from PyInstaller.utils.win32 import versioninfo
        versions = set()
        for key, raw in resources.items():
            if key[0] == 16:
                info = versioninfo.VSVersionInfo()
                info.fromRaw(raw)
                versions.update(s.val for child in info.kids if isinstance(child, versioninfo.StringFileInfo)
                                for table in child.kids for s in table.kids if s.name == 'FileVersion')
        require(len(versions) == 1, '版本资源不唯一')
        previous = versions.pop()
        require(previous.startswith('2.10.'), '基底不是2.10')
        lowered = '2.09.' + previous.split('.', 2)[2]
        replacements = {k: rebuild._version_resource(v, lowered, (2, 9, 2026, 1013), previous)
                        for k, v in resources.items() if k[0] == 16}
        pe_path = work / 'old-bootloader.exe'
        pe_path.write_bytes(boot[:end])
        rebuild._update_pe_resources(pe_path, replacements)
        patched = pe_path.read_bytes()
        actual, protected_after, new_end = rebuild._pe_snapshot(patched)
        require(actual == resources | replacements and protected_after == protected and new_end == len(patched),
                '旧fixture资源手术改变了其它资源或非资源节')
        boot = patched + boot[end:]
    magic, length, toc_offset, toc_length, pyvers, pylib = struct.unpack(rebuild.COOKIE, whole[-88:])
    require(magic == rebuild.MAGIC and pyvers == 313 and length == len(whole) - ar._start_offset,
            '归档或Python版本不匹配')
    old_toc = whole[ar._start_offset + toc_offset:ar._start_offset + toc_offset + toc_length]
    parts, entries, cursor, offset = [], [], 0, 0
    while cursor < len(old_toc):
        size, pos, compressed, uncompressed, flag, kind = struct.unpack('!IIIIBc', old_toc[cursor:cursor + 18])
        name = old_toc[cursor + 18:cursor + size].rstrip(b'\0').decode('utf-8')
        blob = whole[ar._start_offset + pos:ar._start_offset + pos + compressed]
        if name == 'main':
            require(flag == 1 and kind == b's', 'main类型或压缩不符')
            raw = marshal.dumps(code)
            blob, uncompressed = zlib.compress(raw, 9), len(raw)
        parts.append(blob)
        entries.append(struct.pack('!IIIIBc', size, offset, len(blob), uncompressed, flag, kind)
                       + old_toc[cursor + 18:cursor + size])
        offset += len(blob)
        cursor += size
    require(cursor == len(old_toc), 'TOC边界不符')
    toc = b''.join(entries)
    overlay = b''.join(parts) + toc + struct.pack(rebuild.COOKIE, magic, offset + len(toc) + 88,
                                                offset, len(toc), pyvers, pylib)
    reader = rebuild._join_carchive(destination, boot, overlay)
    require(reader.options == ar.options and set(reader.toc) == set(ar.toc), '归档条目或选项改变')
    candidate = destination.read_bytes()
    for name, data in ar.toc.items():
        require(reader.toc[name][3:] == data[3:], '归档类型或压缩标记改变')
        if name != 'main':
            pos, size = data[:2]
            newpos, newsize = reader.toc[name][:2]
            require(whole[ar._start_offset + pos:ar._start_offset + pos + size] ==
                    candidate[reader._start_offset + newpos:reader._start_offset + newpos + newsize],
                    '非main条目压缩字节发生变化：' + name)
    require(marshal.loads(reader.extract('main')) == code, 'main回读校验失败')
    return sha(destination)


class FixtureServer(ThreadingHTTPServer):
    daemon_threads = True


class FixtureHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.requests_seen.append(self.path)
        content = self.server.payloads.get(self.path.split('?', 1)[0])
        if content is None:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header('Content-Length', str(len(content)))
        self.send_header('Content-Type', 'application/json' if self.path.endswith('.json') else 'application/octet-stream')
        self.end_headers()
        self.wfile.write(content)

    def log_message(self, *args):
        pass


class Tracker:
    """只记录测试 Job 内进程；持有句柄、创建时间与完整映像路径以防 PID 复用。"""
    def __init__(self, windows, owned, run):
        self.w, self.owned, self.run = windows, owned, run
        self.records = {}

    def members(self):
        buffer = ctypes.create_string_buffer(65536)
        require(self.w.k.QueryInformationJobObject(self.owned.job, 3, buffer, len(buffer), None),
                '无法读取自有Job进程列表')
        count = ctypes.c_uint32.from_buffer(buffer, 4).value
        require(count < 4096, '自有Job进程数异常')
        return list((ctypes.c_size_t * count).from_buffer(buffer, 8))

    def tick(self):
        for pid in self.members():
            try:
                handle = self.w.open(pid)
            except ValueError:
                continue
            try:
                created = self.w.identity(handle)
                key = (pid, created)
                if key in self.records:
                    continue
                image = self.w.image(handle)
                self.records[key] = dict(pid=pid, created=created, image=image, handle=handle)
                handle = None
            finally:
                self.w.close(handle)

    def target_records(self, target, alive=True):
        self.tick()
        return [r for r in self.records.values() if r['image'] == target and
                (not alive or not self.w.exited(r['handle']))]

    def evidence(self):
        result = []
        for r in self.records.values():
            image = r['image']
            label = str(image.relative_to(self.run)) if image.is_relative_to(self.run) else image.name
            result.append(dict(pid=r['pid'], created=r['created'], image=label,
                               exited=self.w.exited(r['handle'])))
        return result

    def close(self):
        for r in self.records.values():
            self.w.close(r['handle'])


class TreeTracker(Tracker):
    """只沿已捕获句柄的父子链认领进程，不按名称或全局路径杀进程。"""
    def __init__(self, windows, process, run):
        self.w, self.process, self.run = windows, process, Path(run).resolve()
        self.records = {}
        self.lock = threading.RLock()
        self.stopping = threading.Event()
        self.errors = []
        handle = self.w.k.OpenProcess(0x100000 | 0x1000 | 1, False, process.pid)
        require(handle, '无法捕获自有根进程终止句柄')
        try:
            created, image = self.w.identity(handle), self.w.image(handle)
            require(created == self.w.identity(process._handle), 'Popen根进程身份不符')
            require(image.resolve().is_relative_to(self.run), '根进程映像越过本轮隔离目录')
            self.records[(process.pid, created)] = dict(
                pid=process.pid, created=created, image=image, handle=handle)
            handle = None
        finally:
            self.w.close(handle)
        self.tick()
        self.thread = threading.Thread(target=self._watch, daemon=True)
        self.thread.start()

    def _watch(self):
        while not self.stopping.wait(0.02):
            try:
                self.tick()
            except Exception as exc:
                self.errors.append(str(exc))
                return

    def tick(self):
        with self.lock:
            parents = self.w.parents()
            pending = set(parents)
            changed = True
            while changed:
                changed = False
                for pid in list(pending):
                    parent_records = [r for r in self.records.values() if r['pid'] == parents[pid]]
                    if not parent_records:
                        continue
                    handle = self.w.k.OpenProcess(0x100000 | 0x1000 | 1, False, pid)
                    if not handle:
                        continue
                    try:
                        created = self.w.identity(handle)
                        key = (pid, created)
                        pending.remove(pid)
                        if key in self.records:
                            continue
                        valid_parent = False
                        for parent in parent_records:
                            if created < parent['created']:
                                continue
                            if self.w.exited(parent['handle']):
                                times = [wintypes.FILETIME() for _ in range(4)]
                                require(self.w.k.GetProcessTimes(parent['handle'], *[ctypes.byref(t) for t in times]),
                                        '无法核对退出父进程身份')
                                exited = (times[1].dwHighDateTime << 32) | times[1].dwLowDateTime
                                if created > exited:
                                    continue
                            valid_parent = True
                            break
                        if not valid_parent:
                            continue
                        self.w.k.IsProcessInJob.argtypes = [wintypes.HANDLE, wintypes.HANDLE, ctypes.POINTER(wintypes.BOOL)]
                        self.w.k.IsProcessInJob.restype = wintypes.BOOL
                        in_job = wintypes.BOOL()
                        require(self.w.k.IsProcessInJob(handle, None, ctypes.byref(in_job)), '无法核对自有进程 Job 状态')
                        record = dict(pid=pid, created=created, parent_pid=parents[pid],
                                      image=self.w.image(handle), handle=handle, in_job=bool(in_job.value))
                        if record['image'].name.lower() == 'msedgewebview2.exe':
                            ntdll = ctypes.WinDLL('ntdll')
                            ntdll.NtQueryInformationProcess.argtypes = [wintypes.HANDLE, wintypes.ULONG,
                                                                      ctypes.c_void_p, wintypes.ULONG, ctypes.POINTER(wintypes.ULONG)]
                            ntdll.NtQueryInformationProcess.restype = wintypes.LONG
                            size = wintypes.ULONG()
                            ntdll.NtQueryInformationProcess(handle, 60, None, 0, ctypes.byref(size))
                            if 0 < size.value < 131072:
                                buffer = ctypes.create_string_buffer(size.value)
                                if ntdll.NtQueryInformationProcess(handle, 60, buffer, size, ctypes.byref(size)) == 0:
                                    length = ctypes.c_ushort.from_buffer(buffer).value
                                    ptr = ctypes.c_void_p.from_buffer(buffer, 8).value
                                    start = ctypes.addressof(buffer)
                                    if ptr and start <= ptr and ptr + length <= start + len(buffer):
                                        record['command_line'] = ctypes.wstring_at(ptr, length // 2)
                        self.records[key] = record
                        handle = None
                        changed = True
                    except Exception:
                        # Rollback may stop a child during identity capture. Ignore
                        # only handles confirmed exited; a live-process error fails.
                        if handle is not None and self.w.exited(handle):
                            continue
                        raise
                    finally:
                        self.w.close(handle)

    def _verify_scope(self, record):
        image = record['image'].resolve()
        if image.is_relative_to(self.run):
            return
        require(image.name.lower() == 'msedgewebview2.exe', '外部映像不是自有WebView子进程')
        match = re.search(r'(?:^|\s)(?:"--user-data-dir=([^"]+)"|--user-data-dir=(?:"([^"]+)"|(\S+)))',
                          record.get('command_line', ''), re.IGNORECASE)
        profile = next((part for part in match.groups() if part), None) if match else None
        require(profile and Path(profile).resolve().is_relative_to(self.run),
                'WebView profile越过本轮隔离目录，拒绝终止')

    def members(self):
        self.tick()
        with self.lock:
            return [r['pid'] for r in self.records.values() if not self.w.exited(r['handle'])]

    def target_records(self, target, alive=True):
        with self.lock:
            return super().target_records(target, alive)

    def evidence(self):
        with self.lock:
            result = super().evidence()
            self.w.k.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
            self.w.k.GetExitCodeProcess.restype = wintypes.BOOL
            for item, record in zip(result, self.records.values()):
                code = wintypes.DWORD()
                if self.w.k.GetExitCodeProcess(record['handle'], ctypes.byref(code)):
                    item['exit_code'] = f'0x{code.value:08x}'
                item['in_job_at_capture'] = record.get('in_job')
                if 'command_line' in record:
                    item['command_line'] = record['command_line']
            return result

    def stop(self):
        self.w.k.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
        self.w.k.TerminateProcess.restype = wintypes.BOOL
        deadline = time.monotonic() + 10
        while self.members():
            require(time.monotonic() < deadline, '自有进程树清理超时')
            with self.lock:
                # 先停止能继续派生子孙的父进程；保留句柄后 PID 复用不会扩大范围。
                for r in sorted(self.records.values(), key=lambda r: r['created']):
                    if self.w.exited(r['handle']):
                        continue
                    self._verify_scope(r)
                    handle = r['handle']
                    require(self.w.identity(handle) == r['created'], '自有进程创建时间变化，拒绝终止')
                    try:
                        image = self.w.image(handle)
                    except Exception:
                        if self.w.exited(handle):
                            continue
                        raise
                    require(image == r['image'], '自有进程完整映像变化，拒绝终止')
                    stopped = self.w.k.TerminateProcess(handle, 1)
                    error = ctypes.get_last_error() if not stopped else 0
                    require(stopped or self.w.exited(handle),
                            f"无法停止自有进程 pid={r['pid']} created={r['created']} WinError={error}")
            self.stopping.wait(0.02)
        self.process.wait(timeout=1)

    def close(self):
        self.stopping.set()
        self.thread.join(timeout=2)
        super().close()


def port_owner(port):
    """只读取本机TCP表，不向任何非测试端口发送HTTP。"""
    api = ctypes.WinDLL('iphlpapi').GetExtendedTcpTable
    api.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD), wintypes.BOOL,
                    wintypes.ULONG, ctypes.c_int, wintypes.ULONG]
    api.restype = wintypes.DWORD
    size = wintypes.DWORD()
    api(None, ctypes.byref(size), False, 2, 5, 0)
    buffer = ctypes.create_string_buffer(size.value)
    require(api(buffer, ctypes.byref(size), False, 2, 5, 0) == 0, '无法读取TCP端口所属PID')
    raw = buffer.raw
    for i in range(struct.unpack_from('<I', raw)[0]):
        state, addr, localport, remoteaddr, remoteport, pid = struct.unpack_from('<6I', raw, 4 + i * 24)
        if state == 2 and socket.ntohs(localport & 65535) == port:
            return pid
    return None


class API:
    def __init__(self, data, tracker, target, timeout=0.6):
        self.timeout = timeout
        from urllib.request import build_opener, ProxyHandler
        self.opener = build_opener(ProxyHandler({}))
        self.data, self.tracker, self.target = data, tracker, target

    def request(self, route, body=None, token=None):
        from urllib.request import Request
        port = int(read_json(self.data / 'used_port.json')['port'])
        records = self.tracker.target_records(self.target)
        require(port_owner(port) in {r['pid'] for r in records}, 'API端口不是自有fixture，禁止访问')
        origin = f'http://127.0.0.1:{port}'
        headers = {'Host': f'127.0.0.1:{port}', 'Origin': origin,
                   'Sec-Fetch-Site': 'same-origin', 'Content-Type': 'application/json'}
        if token:
            headers['X-Update-Token'] = token
        request = Request(origin + route, data=None if body is None else json.dumps(body).encode(), headers=headers)
        with self.opener.open(request, timeout=5 if route == '/api/window/close' else self.timeout) as response:
            payload = json.load(response)
        require(payload.get('ok') is True, '测试API返回失败')
        return payload.get('data', {})


def wait_for(label, predicate, tracker, timeout=45):
    deadline = time.monotonic() + timeout
    last_error = None
    while time.monotonic() < deadline:
        tracker.tick()
        try:
            value = predicate()
            if value:
                return value
        except (OSError, ValueError, AssertionError) as exc:
            last_error = str(exc)
        threading.Event().wait(0.1)
    raise TimeoutError(f'{label}超时；最后状态：{last_error}')


def free_app_port():
    for port in range(14222, 14334):
        with socket.socket() as sock:
            try:
                sock.bind(('127.0.0.1', port))
            except OSError:
                continue
            return port
    raise RuntimeError('测试端口区间没有空闲端口')


def case_run(base, run, key, updater, rollback=False, launch_mode='plain', probe=False, env_mode='isolated', no_gpu=False):
    case = run / ('rollback' if rollback else 'success')
    case.mkdir()
    work, isolated, packages = case / 'work', case / 'isolated', case / 'packages'
    for path in (work, isolated, packages, case / 'temp', case / 'localappdata'):
        path.mkdir()
    data = case / 'appdata' / 'UGREEN' / 'NAS-SSH-Client'
    data.mkdir(parents=True)
    identity = uuid.uuid4().hex
    target = isolated / 'ugreen-NAS-SSH-Client.exe'
    package = packages / 'ugreen-NAS-SSH-Client-v2.10.exe'
    old_hash = make_fixture(base, target, work, identity, old=True)
    new_hash = make_fixture(base, package, work, identity, fault=rollback)
    require(updater._product_info(target)['FileVersion'].startswith('2.09.'), '旧fixture资源版本不符')
    require(updater._product_info(package)['FileVersion'].startswith('2.10.'), '新fixture资源版本不符')
    manifest = dict(product=updater.PRODUCT, version='2.10', package='2.10/' + package.name,
                    size=package.stat().st_size, sha256=new_hash, notes='仅隔离冻结EXE验证fixture，禁止发布')
    manifest = rebuild._sign(manifest, key, updater)
    updater.verify_manifest(manifest)
    updater.verify_package(package, manifest)
    write_json(case / 'latest.json', manifest)
    server = FixtureServer(('127.0.0.1', 0), FixtureHandler)
    server.payloads = {'/ssh-client/latest.json': json.dumps(manifest, ensure_ascii=False).encode(),
                       '/ssh-client/2.10/' + package.name: package.read_bytes()}
    server.requests_seen = []
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    source = f'http://127.0.0.1:{server.server_port}/ssh-client/'
    settings = {'auto_update_check': False, 'lan_update_source': source,
                'frozen_validation_unknown': {'keep': identity}, 'scrollback': 4321,
                'window': {'w': 1000, 'h': 700, 'maximized': False}}
    write_json(data / 'settings.json', settings)
    write_json(data / 'theme.json', {'name': 'dark'})
    write_json(data / 'saved_connections.json', [])
    write_json(data / 'used_port.json', {'port': free_app_port()})
    theme_hash = sha(data / 'theme.json')
    saved_hash = sha(data / 'saved_connections.json')
    result = dict(mode='frozen-health-failure-rollback' if rollback else 'frozen-success',
                  status='running', launch_mode=launch_mode, probe_only=probe, env_mode=env_mode,
                  no_gpu_diagnostic_only=no_gpu, old_hash=old_hash, manifest_hash=new_hash,
                  fixture_delta=['unique_mutex', 'unique_window_title', 'old_version_resource'] +
                                (['after-update_immediate_exit_86'] if rollback else []), events=[])
    windows, owned, tracker, api = updater._Windows(), None, None, None
    env_patch = {'APPDATA': str(case / 'appdata'), 'LOCALAPPDATA': str(case / 'localappdata'),
                 'TEMP': str(case / 'temp'), 'TMP': str(case / 'temp'),
                 'PYWEBVIEW_STORAGE_PATH': str(case / 'localappdata/webview')}
    if env_mode == 'native':
        for name in ('LOCALAPPDATA', 'TEMP', 'TMP'):
            env_patch.pop(name)
    elif env_mode == 'native-temp':
        for name in ('TEMP', 'TMP'):
            env_patch.pop(name)
    elif env_mode == 'native-localappdata':
        env_patch.pop('LOCALAPPDATA')
    if probe:
        env_patch['WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS'] = ('--disable-gpu ' if no_gpu else '') + '--enable-logging --log-file="' + str(case / 'webview2.log') + '"'
    original_env = {name: os.environ.get(name) for name in env_patch}
    console = (case / 'launch.log').open('w', encoding='utf-8')
    launch_started = time.monotonic()
    try:
        os.environ.update(env_patch)
        try:
            if launch_mode == 'job':
                owned = windows.launch(target, [])
                process = owned.process
                tracker = Tracker(windows, owned, case)
            else:
                process = subprocess.Popen([str(target)], cwd=str(target.parent), close_fds=True,
                                           env=os.environ.copy(), stdout=console, stderr=console)
                tracker = TreeTracker(windows, process, case)
        finally:
            for name, value in original_env.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value
        handle = windows.open(process.pid)
        try:
            require(windows.image(handle) == target, '启动PID映像路径不符')
        finally:
            windows.close(handle)
        api = API(data, tracker, target)
        old_version = wait_for('旧fixture启动', lambda: (v if (v := api.request('/api/version')).get('short') == 'v2.09' else None), tracker)
        result['old_version'] = old_version
        def window_loaded():
            path = data / 'nas-ssh-client.log'
            log = path.read_text(encoding='utf-8') if path.exists() else ''
            return '已安装任务栏最小化/还原钩子' in log or '安装任务栏最小化钩子失败' in log
        wait_for('旧fixture真实webview.loaded', window_loaded, tracker, max(0, 60 - (time.monotonic() - launch_started)))
        result['loaded_seconds'] = round(time.monotonic() - launch_started, 3)
        result['events'].append('old_webview_loaded_before_apply')
        require(api.request('/api/sessions') == [], '旧fixture会话不是空')
        if probe:
            result['status'] = 'probe_loaded'
            return result
        result['events'].append('old_2.09_running_empty_sessions')
        state = api.request('/api/update/status')
        require(state['source'] == source and state['current'] == '2.09', '更新源或旧版本不符')
        token = state['token']
        api.request('/api/update/check', {}, token)
        def state_is(expected):
            status = api.request('/api/update/status')
            if status.get('state') == 'error':
                raise RuntimeError(status.get('message'))
            return status if status.get('state') == expected and not status.get('busy') else None
        wait_for('清单验证', lambda: state_is('available'), tracker, 20)
        result['events'].append('signed_loopback_manifest_available')
        api.request('/api/update/download', {}, token)
        wait_for('下载及包验证', lambda: state_is('downloaded'), tracker, 30)
        result['events'].append('download_hash_signature_pe_verified')
        wait_for('冻结父子进程捕获', lambda: len(tracker.target_records(target)) >= 2, tracker, 5)
        old_records = list(tracker.target_records(target))
        api.request('/api/update/apply', {'confirm_disconnect': True}, token)
        result['events'].append('apply_confirmed')
        def job_ready():
            jobs = list((data / 'updates').glob('handoff-*/job.json'))
            return jobs[0] if len(jobs) == 1 else None
        job_path = wait_for('真实助手任务', job_ready, tracker, 15)
        job = read_json(job_path)
        require(Path(job['target']) == target and job['old_hash'] == old_hash and job['source'] == source,
                '交接任务跨出测试边界')
        require(len(job['processes']) >= 2, '真实助手未捕获冻结父子进程')
        expected = {(r['pid'], r['created']) for r in old_records}
        require({(r['pid'], r['created']) for r in job['processes']} == expected, '交接旧进程身份不符')
        for marker in ('ready', 'commit'):
            wait_for(marker, lambda m=marker: updater._marker(job[m], job['token']), tracker, 35)
            result['events'].append(marker + '_verified')
        wait_for('旧父子正常退出', lambda: all(windows.exited(r['handle']) for r in old_records), tracker, 30)
        process.wait(timeout=1)
        require(process.returncode == 0, '旧fixture未正常退出')
        result['events'].append('old_frozen_parent_child_exited_normally')
        log_path = job_path.parent / 'update.log'
        def done_log():
            text = log_path.read_text(encoding='utf-8') if log_path.exists() else ''
            expected_text = '更新失败；已恢复旧客户端' if rollback else '已清理本次更新旧版备份'
            if '更新中止：' in text and expected_text not in text:
                raise RuntimeError(text)
            return text if expected_text in text else None
        logs = wait_for('助手完成更新或回滚', done_log, tracker, 45)
        required_logs = ['旧进程句柄已捕获', '旧客户端及同文件父进程均已退出', '已原子替换']
        require(all(item in logs for item in required_logs), '助手关键日志缺失')
        require([logs.index(x) for x in required_logs] == sorted(logs.index(x) for x in required_logs), '助手日志顺序不符')
        result['helper_log'] = logs
        backups = list(isolated.glob('ugreen-NAS-SSH-Client.exe.*.bak'))
        if rollback:
            require(len(backups) == 1 and sha(backups[0]) == old_hash, '回滚时旧fixture备份哈希不符')
            result['backup_hash'] = sha(backups[0])
        else:
            require(not backups, '新版健康成功后仍残留本次旧EXE备份')
            require('新客户端健康确认成功，更新完成' in logs, '清理早于健康确认')
            require(logs.index('新客户端健康确认成功，更新完成') < logs.index('已清理本次更新旧版备份'), '备份提前清理')
            result['backup_removed_after_health'] = True
        result['target_hash'] = sha(target)
        if rollback:
            require(sha(target) == old_hash, '健康失败后未回滚旧哈希')
            require(not Path(job['health']).exists(), '故障fixture不应写健康确认')
            wait_for('回滚后全部自有进程退出', lambda: len(tracker.members()) == 0, tracker, 15)
            result['events'].append('real_fault_exit_owned_child_stop_and_old_hash_restored')
        else:
            require(sha(target) == new_hash, '目标不匹配签名fixture哈希')
            require(updater._marker(job['health'], job['token'], '2.10'), '健康marker不符')
            result['new_version'] = wait_for('新fixture接口', lambda: (v if (v := api.request('/api/version')).get('short') == 'v2.10' else None), tracker, 15)
            require(api.request('/api/sessions') == [], '新fixture会话不是空')
            newstate = api.request('/api/update/status')
            require(newstate['source'] == source and newstate['current'] == '2.10', '新fixture更新源不符')
            api.request('/api/update/check', {}, newstate['token'])
            wait_for('新版同版检查', lambda: state_is('current'), tracker, 15)
            result['events'].append('webview_loaded_health_2.10_live_api_empty_sessions')
        persisted = read_json(data / 'settings.json')
        require(persisted['frozen_validation_unknown'] == settings['frozen_validation_unknown'], '未知配置字段丢失')
        require(persisted['auto_update_check'] is False and persisted['lan_update_source'] == source and persisted['scrollback'] == 4321,
                '原配置未保留')
        require(read_json(data / 'theme.json') == {'name': 'dark'}, '主题内容改变')
        require(sha(data / 'saved_connections.json') == saved_hash and read_json(data / 'saved_connections.json') == [], '保存连接改变')
        require(not list(isolated.glob('*.new')) and not list(isolated.glob('*.lock')), '残留更新临时或锁文件')
        result['config_preservation'] = dict(unknown=True, theme=True, saved_connections_empty=True,
                                           auto_check_disabled=True, loopback_source=True, scrollback=True)
        result['server_requests'] = server.requests_seen
        require({url.split('?', 1)[0] for url in server.requests_seen} <= set(server.payloads), '测试源收到未知请求')
        result['status'] = 'passed'
    except BaseException:
        result['status'] = 'failed'
        result['traceback'] = traceback.format_exc().replace(str(key), '[已隐藏]')
        raise
    finally:
        cleanup = dict(normal_close_requested=False, terminated_owned_job=False, terminated_owned_tree=False)
        try:
            if tracker is not None:
                tracker.tick()
                if api is not None and tracker.target_records(target):
                    try:
                        api.request('/api/window/close', {})
                        cleanup['normal_close_requested'] = True
                    except (OSError, ValueError, AssertionError):
                        pass
                try:
                    wait_for('自有GUI正常关闭', lambda: len(tracker.members()) == 0, tracker,
                             0 if time.monotonic() - launch_started >= 60 and not result.get('loaded_seconds') else 5)
                except TimeoutError:
                    if owned:
                        owned.stop()
                        cleanup['terminated_owned_job'] = True
                    else:
                        tracker.stop()
                        cleanup['terminated_owned_tree'] = True
                tracker.tick()
                cleanup['remaining_owned_pids'] = tracker.members()
                result['tracked_processes'] = tracker.evidence()
                require(not cleanup['remaining_owned_pids'], '仍有自有GUI进程')
            elif owned is not None:
                owned.stop()
                cleanup['terminated_owned_job'] = True
        finally:
            if tracker:
                tracker.close()
            if owned:
                owned.release()
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)
            console.close()
            result['cleanup'] = cleanup
            boot_log = data / 'nas-ssh-client.log'
            result['boot_log'] = boot_log.read_text(encoding='utf-8') if boot_log.exists() else ''
            result['launch_log'] = (case / 'launch.log').read_text(encoding='utf-8', errors='replace')
            chromium_log = case / 'webview2.log'
            result['chromium_log'] = chromium_log.read_text(encoding='utf-8', errors='replace') if chromium_log.exists() else ''
            result['crash_artifacts'] = [str(p.relative_to(case)) for p in case.rglob('*')
                                         if p.is_file() and p.suffix.lower() in ('.dmp', '.wer')]
            if isinstance(tracker, TreeTracker):
                result['tracker_errors'] = tracker.errors
            write_json(case / 'result.json', result)
    return result


def supplement_mocks():
    import io
    import tempfile
    import unittest
    validation = ROOT.parent / '.workbuddy-ai/validation/frozen-update'
    final = ROOT.parent / 'outputs/v2.10/update-validation.json'
    report = read_json(final)
    run = max((p for p in validation.glob('run-*') if p.is_dir()), key=lambda p: p.stat().st_mtime)
    spec = importlib.util.spec_from_file_location('_isolated_updater_tests', ROOT / 'tests/test_updater.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    names = ['test_failed_health_stops_only_owned_child_and_rolls_back', 'test_launch_failure_rolls_back',
             'test_stop_failure_prevents_unsafe_rollback', 'test_unsafe_launch_never_overwrites_running_new_file',
             'test_capture_before_ready_and_wait_before_replace', 'test_old_exit_timeout_never_replaces_or_kills']
    temp = run / 'mock-temp'
    temp.mkdir(exist_ok=True)
    old_temp = tempfile.tempdir
    tempfile.tempdir = str(temp)
    before = source_hashes()
    output = io.StringIO()
    try:
        suite = unittest.TestSuite(module.HandoffTests(name) for name in names)
        result = unittest.TextTestRunner(stream=output, verbosity=2).run(suite)
    finally:
        tempfile.tempdir = old_temp
    (run / 'rollback-mock-tests.log').write_text(output.getvalue(), encoding='utf-8')
    report['rollback_validation'] = dict(real_frozen_e2e='not_executed_due_to_success_case_blocker',
                                         mock_tests=names, tests_run=result.testsRun,
                                         successful=result.wasSuccessful(),
                                         limitations='mock替代Win32新进程及健康等待，不代表真实冻结回滚通过')
    report['frozen_e2e_blocker'] = '旧fixture API v2.09正常；真实webview.loaded在60秒截止前未观察到；首轮ready/commit后旧父子退出超时；未修改产品逻辑，不判定根因。'
    logs = []
    for case in ('success', 'rollback'):
        path = run / case / 'appdata/UGREEN/NAS-SSH-Client/nas-ssh-client.log'
        if path.exists():
            logs.append(dict(case=case, boot_log=path.read_text(encoding='utf-8')))
    report['diagnostic_logs'] = logs
    report['all_owned_processes_stopped'] = all(c.get('cleanup', {}).get('remaining_owned_pids') == [] for c in report['cases'])
    report['source_unchanged'] = report['source_unchanged'] and before == source_hashes()
    base = ROOT.parent / 'outputs/v2.10/ugreen-NAS-SSH-Client-v2.10.exe'
    report['formal_exe_unchanged'] = report['formal_exe_unchanged'] and sha(base) == report['formal_exe_sha256']
    write_json(run / 'update-validation.json', report)
    write_json(final, report)
    print(output.getvalue(), end='')
    print('冻结E2E保持failed；回滚仅mock验证；全部自有进程已停止：' + str(report['all_owned_processes_stopped']))
    return 0 if result.wasSuccessful() else 1


def summarize_diagnostics():
    final = ROOT.parent / 'outputs/v2.10/update-validation.json'
    report = read_json(final)
    summaries = []
    for diagnostic in report.get('launch_diagnostics', []):
        for case in diagnostic['cases']:
            log_path = Path(diagnostic['evidence_dir']) / 'success/webview2.log'
            log = log_path.read_text(encoding='utf-8', errors='replace') if log_path.exists() else ''
            case['chromium_log'] = log
            summaries.append(dict(evidence_dir=diagnostic['evidence_dir'], launch=case['launch_mode'],
                                  env=case['env_mode'], no_gpu=case['no_gpu_diagnostic_only'],
                                  status=case['status'], api_version=case.get('old_version', {}).get('short'),
                                  gpu_exit_7_count=log.count('GPU process exited unexpectedly: exit_code=7'),
                                  gpu_fatal="GPU process isn't usable" in log,
                                  remaining_owned_pids=case['cleanup']['remaining_owned_pids']))
    windows = rebuild._load_updater()._Windows()
    windows.k.IsProcessInJob.argtypes = [wintypes.HANDLE, wintypes.HANDLE, ctypes.POINTER(wintypes.BOOL)]
    windows.k.IsProcessInJob.restype = wintypes.BOOL
    member = wintypes.BOOL()
    require(windows.k.IsProcessInJob(wintypes.HANDLE(-1), None, ctypes.byref(member)), '无法读取启动器 Job 状态')
    buffer = ctypes.create_string_buffer(144)
    flags = None
    if member.value and windows.k.QueryInformationJobObject(None, 9, buffer, len(buffer), None):
        flags = hex(ctypes.c_uint32.from_buffer(buffer, 16).value)
    report['diagnostic_conclusion'] = dict(
        resolved=False, probes=summaries,
        runner_in_ambient_job=bool(member.value), ambient_job_limit_flags=flags,
        immediate_failure='WebView2 GPU/renderer/沙箱 storage 子进程退出码7；browser退出0x80000003；loaded未触发',
        causal_limitations='plain仍继承外层Job，无法证明NestedJob根因；额外fixture Job及隔离LOCALAPPDATA/TEMP不是必要触发条件；NoGPU无效。WebView2实际profile在原生Temp，PYWEBVIEW_STORAGE_PATH未生效。',
        child_updater_job='未执行真实apply；旧窗口loaded前已阻塞，不能确认产品updater Job导致同问题',
        acceptance='未观察真实loaded，未验证新版版本与健康交接，正式E2E保持failed；没有mock或fake健康')
    report['frozen_e2e_blocker'] = report['diagnostic_conclusion']['immediate_failure'] + '；根因尚未完全确认。'
    report['all_owned_processes_stopped'] = all(p['remaining_owned_pids'] == [] for p in summaries) and report['all_owned_processes_stopped']
    base = ROOT.parent / 'outputs/v2.10/ugreen-NAS-SSH-Client-v2.10.exe'
    report['formal_exe_unchanged'] = report['formal_exe_unchanged'] and sha(base) == report['formal_exe_sha256']
    write_json(final, report)
    latest = Path(report['launch_diagnostics'][-1]['evidence_dir'])
    write_json(latest / 'diagnostic-summary.json', report['diagnostic_conclusion'])
    print(json.dumps(report['diagnostic_conclusion'], ensure_ascii=False, indent=2), flush=True)
    return 0


def main():
    parser = argparse.ArgumentParser(description='仅隔离冻结EXE更新验证')
    parser.add_argument('--signing-key')
    parser.add_argument('--base', help='可选隔离开发EXE路径；不替换正式产物')
    parser.add_argument('--report', help='可选已有父目录中的独立验收报告路径')
    parser.add_argument('--launch-mode', choices=('plain', 'job'), default='plain')
    parser.add_argument('--probe', action='store_true', help='仅测试真实旧窗口 loaded，不判定更新成功')
    parser.add_argument('--env-mode', choices=('isolated', 'native', 'native-temp', 'native-localappdata'), default='isolated')
    parser.add_argument('--no-gpu', action='store_true', help='仅诊断，不作为正式 E2E 成功')
    parser.add_argument('--summarize-diagnostics', action='store_true', help='只汇总真实探针证据，不启动GUI')
    parser.add_argument('--supplement-mocks', action='store_true', help='仅补充回滚mock证据，不启动GUI')
    args = parser.parse_args()
    if args.summarize_diagnostics:
        return summarize_diagnostics()
    if args.supplement_mocks:
        return supplement_mocks()
    require(args.signing_key, '冻结fixture验证必须提供--signing-key')
    key = Path(args.signing_key).resolve()
    base = Path(args.base).absolute() if args.base else ROOT.parent / 'outputs/v2.10/ugreen-NAS-SSH-Client-v2.10.exe'
    require(base.is_file(), '最终v2.10 EXE不存在，停止且不轮询')
    require(os.name == 'nt' and sys.version_info[:2] == (3, 13) and sys.version_info >= (3, 13, 12), '必须使用managed Python 3.13.12+')
    require(PyInstaller.__version__ == '6.11.1', '必须使用旧build611 PyInstaller')
    validation = ROOT.parent / '.workbuddy-ai/validation/frozen-update'
    require(validation.is_dir(), '隔离验证父目录必须预先核实并创建')
    run = validation / ('run-' + uuid.uuid4().hex)
    run.mkdir()
    before = source_hashes()
    baseline_hash = sha(base)
    report = dict(schema=1, status='running', formal_exe_sha256=baseline_hash,
                  python_version=sys.version.split()[0], pyinstaller=PyInstaller.__version__,
                  isolation=dict(product_source_modified=False, user_client_accessed=False,
                                 nas_accessed=False, vps_accessed=False, only_loopback=True), cases=[])
    try:
        updater = rebuild._load_updater()
        ar = CArchiveReader(str(base))
        pyz_path = run / 'formal.pyz'
        pyz_path.write_bytes(ar.extract('PYZ-00.pyz'))
        pyz = ZlibArchiveReader(str(pyz_path))
        for module in ('updater', 'update_runtime'):
            require(module in pyz.toc and pyz.extract(module) == compile((ROOT / ('source/' + module + '.py')).read_text(encoding='utf-8-sig'), module + '.py', 'exec'),
                    '正式PYZ模块与源编译不符：' + module)
        report['formal_pyz_production_runtime_verified'] = True
        require(not args.no_gpu or args.probe, 'NoGPU 只允许探针，禁止充当正式成功')
        for rollback in ((False,) if args.probe else (False, True)):
            print('运行真实冻结EXE：' + ('窗口探针' if args.probe else '健康失败回滚' if rollback else '2.09至2.10更新') +
                  '；启动=' + args.launch_mode + '；环境=' + args.env_mode, flush=True)
            report['cases'].append(case_run(base, run, key, updater, rollback, args.launch_mode,
                                            args.probe, args.env_mode, args.no_gpu))
        report['status'] = 'probe_loaded' if args.probe else 'passed'
    except BaseException:
        report['status'] = 'failed'
        report['traceback'] = traceback.format_exc().replace(str(key), '[已隐藏]')
        for case_dir in (run / 'success', run / 'rollback'):
            result_path = case_dir / 'result.json'
            if result_path.exists() and not any(c.get('mode') == read_json(result_path).get('mode') for c in report['cases']):
                report['cases'].append(read_json(result_path))
        print(report['traceback'], file=sys.stderr, flush=True)
    finally:
        report['source_unchanged'] = before == source_hashes()
        report['formal_exe_unchanged'] = baseline_hash == sha(base)
        if not report['source_unchanged'] or not report['formal_exe_unchanged']:
            report['status'] = 'failed'
        write_json(run / 'update-validation.json', report)
        final = Path(args.report).absolute() if args.report else ROOT.parent / 'outputs/v2.10/update-validation.json'
        require(final.parent.is_dir(), '验收报告父目录必须存在')
        if final.exists():
            (run / 'previous-update-validation.json').write_bytes(final.read_bytes())
        report['all_owned_processes_stopped'] = bool(report['cases']) and all(
            c.get('cleanup', {}).get('remaining_owned_pids') == [] for c in report['cases'])
        if args.probe:
            accumulated = read_json(final) if final.exists() else dict(status='not_validated')
            accumulated.setdefault('launch_diagnostics', []).append(dict(evidence_dir=str(run), **report))
            accumulated['all_owned_processes_stopped'] = accumulated.get('all_owned_processes_stopped', True) and report['all_owned_processes_stopped']
            write_json(final, accumulated)
        else:
            if final.exists():
                previous = read_json(final)
                report['launch_diagnostics'] = previous.get('launch_diagnostics', [])
            write_json(final, report)
        write_json(run / 'update-validation.json', report)
        print('验证结果：' + report['status'] + '；证据目录：' + str(run), flush=True)
    return 0 if report['status'] in ('passed', 'probe_loaded') else 1


if __name__ == '__main__':
    raise SystemExit(main())

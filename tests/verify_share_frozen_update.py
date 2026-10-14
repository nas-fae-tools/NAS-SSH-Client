"""仅验证隔离冻结2.10经真实生产分享检查、下载最终2.11；绝不apply。

发布完成后使用managed Python 3.13.12+、build611 PYTHONPATH运行。
--desktop-runner通过当前用户交互式计划任务脱离外层Job，120秒有界等待。
--signing-key仅为兼容主代理参数，既不读取也不使用；验证只需要生产公钥。
"""
from __future__ import annotations

import argparse
import ast
import ctypes
from ctypes import wintypes
from datetime import datetime, timezone
import json
import marshal
import os
from pathlib import Path
import socket
import struct
import subprocess
import sys
import threading
import time
import traceback
import uuid
import xml.etree.ElementTree as ET
import zlib

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
WORKSPACE = ROOT.parent
SITE = Path('C:/Users/2721/.workbuddy/binaries/python/envs/build611/Lib/site-packages')
SHARE_ID = '507fbf878365489e9125aa10db5d7502'

# 只增加fixture main中的观察端点与loaded事件，不替换网络、版本或更新实现。
OBSERVER_JS = r'''(() => {
  const visible = id => {
    const el = document.getElementById(id);
    return !!el && el.classList.contains('show') &&
      getComputedStyle(el).display !== 'none' && el.getClientRects().length > 0;
  };
  if (!window.__shareValidationRead) {
    const settings = document.getElementById('settings-modal');
    const record = {settingsEverOpened: visible('settings-modal')};
    if (settings) new MutationObserver(() => {
      if (visible('settings-modal')) record.settingsEverOpened = true;
    }).observe(settings, {attributes: true, attributeFilter: ['class', 'style']});
    window.__shareValidationRead = record;
  }
  const text = id => document.getElementById(id)?.textContent || '';
  return {ready: document.readyState, settings_open: visible('settings-modal'),
    settings_ever_opened: window.__shareValidationRead.settingsEverOpened,
    notice_open: visible('update-notice-modal'),
    notice_current: text('update-notice-current'),
    notice_version: text('update-notice-version'),
    source_text: text('update-source'), status_text: text('update-status')};
})()'''


def fixture_observer_source():
    return '\n' + '''_share_validation_loaded = threading.Event()

def _share_validation_on_loaded(*_args):
    _share_validation_loaded.set()
    try:
        webview.windows[0].evaluate_js(%r)
    except Exception:
        pass

async def _share_validation_read(request):
    if not _update_runtime._same_origin(request):
        return web.json_response({'ok': False}, status=403)
    dom = None
    if _share_validation_loaded.is_set() and webview.windows:
        try:
            dom = await asyncio.wait_for(asyncio.to_thread(
                webview.windows[0].evaluate_js, %r), timeout=0.4)
        except Exception:
            pass
    client = _update_runtime.client
    return web.json_response({'ok': True, 'data': {
        'loaded': _share_validation_loaded.is_set(), 'dom': dom,
        'active_sessions': manager.active_count(),
        'window_count': len(webview.windows),
        'manifest': client.manifest,
        'downloaded_path': str(client.downloaded_path) if client.downloaded_path else None}},
        headers={'Cache-Control': 'no-store'})

''' % (OBSERVER_JS, OBSERVER_JS)


def add_read_observer(frozen, target):
    """仅手术替换fixture main；逐条检查压缩字节与PE完整不变。"""
    ar = frozen.CArchiveReader(str(target))
    whole = target.read_bytes()
    text = (ROOT / 'source/main.py').read_text(encoding='utf-8-sig')
    # 由make_fixture产生的唯一身份取自main常量，而非修改原文件。
    current = marshal.loads(ar.extract('main'))
    identity = next(c.removeprefix('FROZEN-VALIDATION-') for c in current.co_consts
                    if isinstance(c, str) and c.startswith('FROZEN-VALIDATION-'))
    replacements = {
        'APP_MUTEX_NAME = "NAS-SSH-Client-UGREEN"': f'APP_MUTEX_NAME = "FROZEN-VALIDATION-{identity}"',
        'WINDOW_TITLE = "NAS SSH 客户端 · 小王爷开发"': f'WINDOW_TITLE = "隔离更新验证 {identity}"',
    }
    for before, after in replacements.items():
        frozen.require(text.count(before) == 1, '身份替换位置不唯一')
        text = text.replace(before, after)
    frozen.require(compile(text, 'main.py', 'exec') == current, 'fixture main编译不一致')
    changes = {
        'def build_app() -> web.Application:': fixture_observer_source() + 'def build_app() -> web.Application:',
        '    _update_runtime.install(app)': '    _update_runtime.install(app)\n    app.router.add_get("/api/update/validation-read", _share_validation_read)',
        '                    window.events.loaded += _after_update_loaded':
            '                    window.events.loaded += _after_update_loaded\n                    window.events.loaded += _share_validation_on_loaded',
    }
    for before, after in changes.items():
        frozen.require(text.count(before) == 1, '只读观察注入位置不唯一')
        text = text.replace(before, after)
    ast.parse(text)
    code = compile(text, 'main.py', 'exec')
    magic, length, toc_offset, toc_length, pyvers, pylib = struct.unpack(frozen.rebuild.COOKIE, whole[-88:])
    frozen.require(magic == frozen.rebuild.MAGIC and pyvers == 313 and
                   length == len(whole) - ar._start_offset, 'fixture归档边界不符')
    toc = whole[ar._start_offset + toc_offset:ar._start_offset + toc_offset + toc_length]
    parts, entries, cursor, offset = [], [], 0, 0
    while cursor < len(toc):
        size, pos, compressed, uncompressed, flag, kind = struct.unpack('!IIIIBc', toc[cursor:cursor + 18])
        name = toc[cursor + 18:cursor + size].rstrip(b'\0').decode('utf-8')
        blob = whole[ar._start_offset + pos:ar._start_offset + pos + compressed]
        if name == 'main':
            frozen.require(flag == 1 and kind == b's', 'main类型不符')
            raw = marshal.dumps(code)
            blob, uncompressed = zlib.compress(raw, 9), len(raw)
        parts.append(blob)
        entries.append(struct.pack('!IIIIBc', size, offset, len(blob), uncompressed, flag, kind)
                       + toc[cursor + 18:cursor + size])
        offset += len(blob)
        cursor += size
    frozen.require(cursor == len(toc), 'fixture TOC边界不符')
    new_toc = b''.join(entries)
    overlay = b''.join(parts) + new_toc + struct.pack(
        frozen.rebuild.COOKIE, magic, offset + len(new_toc) + 88,
        offset, len(new_toc), pyvers, pylib)
    patched = target.with_suffix('.observed.exe')
    reader = frozen.rebuild._join_carchive(patched, whole[:ar._start_offset], overlay)
    candidate = patched.read_bytes()
    frozen.require(reader.options == ar.options and set(reader.toc) == set(ar.toc), '归档条目改变')
    frozen.require(candidate[:reader._start_offset] == whole[:ar._start_offset], 'PE或bootloader改变')
    for name, data in ar.toc.items():
        frozen.require(reader.toc[name][3:] == data[3:], '归档类型改变')
        if name != 'main':
            pos, size = data[:2]
            newpos, newsize = reader.toc[name][:2]
            frozen.require(whole[ar._start_offset + pos:ar._start_offset + pos + size] ==
                           candidate[reader._start_offset + newpos:reader._start_offset + newpos + newsize],
                           '非main压缩字节改变：' + name)
    frozen.require(marshal.loads(reader.extract('main')) == code, '观察main回读不一致')
    os.replace(patched, target)


class ReadDownloadAPI:
    """静态白名单阻止本测试调用check/apply、设置写入或NAS接口。"""
    def __init__(self, api):
        self.api = api
        self.requests = []

    def request(self, route, body=None, token=None):
        allowed = ('/api/version', '/api/sessions', '/api/update/status', '/api/update/validation-read')
        if body is None:
            if route not in allowed:
                raise AssertionError('禁止调用非观察GET接口')
        elif route not in ('/api/update/download', '/api/update/cancel', '/api/window/close'):
            raise AssertionError('禁止apply、手动check或其它写接口')
        self.requests.append({'method': 'GET' if body is None else 'POST', 'route': route})
        return self.api.request(route, body, token)


def stamp():
    return datetime.now(timezone.utc).isoformat()


def write_report(path, report):
    temporary = path.with_name(path.name + '.writing')
    temporary.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    os.replace(temporary, path)


def preflight(args):
    base = Path(args.base).resolve()
    final = Path(args.expected_package).resolve() if args.expected_package else (
        base.parent.parent / 'v2.11/ugreen-NAS-SSH-Client-v2.11.exe')
    report = Path(args.report).absolute()
    if not base.is_file() or not final.is_file():
        raise AssertionError('最终2.10基底或最终2.11包不存在，立即停止，不轮询、不启动GUI')
    if not report.parent.is_dir():
        raise AssertionError('报告父目录必须已存在')
    if report.exists():
        raise AssertionError('报告路径已存在，拒绝覆盖；每轮请使用新报告名')
    if report in (base, final):
        raise AssertionError('报告不得覆盖正式包')
    if os.name != 'nt' or sys.version_info[:2] != (3, 13) or sys.version_info < (3, 13, 12):
        raise AssertionError('必须使用Windows managed Python 3.13.12+')
    if not SITE.is_dir():
        raise AssertionError('旧build611 site-packages不存在')
    return base, final, report


def validate(args):
    base, final, report_path = preflight(args)
    sys.path.insert(0, str(SITE))
    sys.path.insert(0, str(Path(__file__).parent))
    import verify_frozen_update as frozen
    frozen.require(frozen.PyInstaller.__version__ == '6.11.1', '必须使用旧build611 PyInstaller 6.11.1')
    validation = WORKSPACE / '.workbuddy-ai/validation'
    frozen.require(validation.is_dir(), '隔离验证父目录必须已存在')
    run = validation / ('share-frozen-' + uuid.uuid4().hex)
    run.mkdir()
    report = dict(schema=1, status='running', started_at=stamp(), finished=False, worker_pid=os.getpid(),
                  evidence_dir=str(run), base=str(base), expected_package=str(final),
                  python_version=sys.version.split()[0], pyinstaller=frozen.PyInstaller.__version__,
                  signing_key_used=False, mode='production-wan-check-download-only',
                  isolation=dict(product_source_modified=False, user_client_accessed=False,
                                 network_mocked=False, nas_writes=False, github_changes=False,
                                 apply_allowed=False, downloaded_exe_launched=False), events=[])
    write_report(report_path, report)
    before = frozen.source_hashes()
    base_hash, final_hash = frozen.sha(base), frozen.sha(final)
    report.update(base_sha256=base_hash, expected_final_sha256=final_hash)
    process = tracker = api = console = guard = windows = None
    target = run / 'isolated/ugreen-NAS-SSH-Client.exe'
    data = run / 'appdata/UGREEN/NAS-SSH-Client'
    started = time.monotonic()
    deadline = started + args.deadline
    cleanup = dict(remaining_owned_pids=None, normal_close_requested=False, terminated_owned_tree=False)
    try:
        updater = frozen.rebuild._load_updater()
        frozen.require(updater._product_info(base)['FileVersion'].startswith('2.10.'), 'base必须为最终2.10')
        frozen.require(updater._product_info(final)['FileVersion'].startswith('2.11.'), '最终包必须为2.11')
        work = run / 'work'
        for path in (work, target.parent, data, run / 'localappdata', run / 'temp'):
            path.mkdir(parents=True)
        archive = frozen.CArchiveReader(str(base))
        pyz_path = work / 'base.pyz'
        pyz_path.write_bytes(archive.extract('PYZ-00.pyz'))
        pyz = frozen.ZlibArchiveReader(str(pyz_path))
        for name in ('updater', 'update_runtime', 'share_source'):
            text = (ROOT / f'source/{name}.py').read_text(encoding='utf-8-sig')
            frozen.require(name in pyz.toc and pyz.extract(name) == compile(text, name + '.py', 'exec'),
                           'base生产模块与当前源码不一致：' + name)
        report['production_pyz_verified'] = True
        identity = uuid.uuid4().hex
        # old=False：保持2.10 PE，不沿用LAN测试的2.09降版本。
        frozen.make_fixture(base, target, work, identity, old=False)
        add_read_observer(frozen, target)
        fixture_hash = frozen.sha(target)
        frozen.require(updater._product_info(target) == updater._product_info(base), 'fixture PE资源改变')
        report.update(fixture_sha256=fixture_hash,
                      fixture_delta=['unique_mutex', 'unique_title', 'readonly_dom_loaded_endpoint'])
        # bind但不listen，保留不可达端口直至清理，防止被其它服务抢占。
        guard = socket.socket()
        guard.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        guard.bind(('127.0.0.1', 0))
        lan = f'http://127.0.0.1:{guard.getsockname()[1]}/ssh-client/'
        settings = {'lan_update_source': lan, 'frozen_validation_unknown': {'keep': identity},
                    'scrollback': 4321, 'window': {'w': 1000, 'h': 700, 'maximized': False}}
        frozen.write_json(data / 'settings.json', settings)
        frozen.write_json(data / 'saved_connections.json', [])
        frozen.write_json(data / 'theme.json', {'name': 'dark'})
        frozen.write_json(data / 'used_port.json', {'port': frozen.free_app_port()})
        saved_hash = frozen.sha(data / 'saved_connections.json')
        env = os.environ.copy()
        env.update(APPDATA=str(run / 'appdata'), LOCALAPPDATA=str(run / 'localappdata'),
                   TEMP=str(run / 'temp'), TMP=str(run / 'temp'),
                   PYWEBVIEW_STORAGE_PATH=str(run / 'localappdata/webview'),
                   WEBVIEW2_USER_DATA_FOLDER=str(run / 'localappdata/webview'))
        windows = updater._Windows()
        console = (run / 'launch.log').open('w', encoding='utf-8')
        process = subprocess.Popen([str(target)], cwd=str(target.parent), env=env,
                                   close_fds=True, stdout=console, stderr=console)
        tracker = frozen.TreeTracker(windows, process, run)
        api = ReadDownloadAPI(frozen.API(data, tracker, target))

        def wait(label, predicate, maximum):
            remaining = min(maximum, deadline - time.monotonic())
            frozen.require(remaining > 0, '本轮100秒操作期限已到，进入finally清理')
            return frozen.wait_for(label, predicate, tracker, remaining)

        version = wait('隔离冻结2.10启动', lambda: api.request('/api/version'), 20)
        frozen.require(version.get('short') == 'v2.10', '运行版本不为2.10')
        frozen.require(api.request('/api/sessions') == [], 'fixture出现非空会话')
        initial = api.request('/api/update/status')
        frozen.require(initial.get('auto_check_enabled') is True, '自动检查默认值不是true')
        frozen.require(initial.get('configured_lan') == lan, 'LAN不是自有不可达端口')
        share = initial.get('configured_share', '')
        from urllib.parse import urlsplit
        frozen.require(urlsplit(share).query == 'id=' + SHARE_ID, '未使用指定生产默认分享ID')
        report.update(version=version, configured_lan=lan, configured_share=share)

        def state_is(expected):
            value = api.request('/api/update/status')
            report['last_state'] = {k: v for k, v in value.items() if k != 'token'}
            if value.get('state') in ('error', 'cancelled'):
                raise RuntimeError('真实更新失败：' + value.get('message', ''))
            if value.get('state') in ('available', 'current') and value.get('version') != '2.11':
                raise RuntimeError('生产latest尚未指向最终2.11，停止，不重试')
            return value if value.get('state') == expected and not value.get('busy') else None

        # 不POST check：真正走默认auto_check及LAN 5s/WAN 20s生产超时。
        available = wait('默认自动LAN失败后WAN清单', lambda: state_is('available'), 35)
        frozen.require(available.get('source') == share and available.get('selected_source') == share,
                       'available实际源未选择生产WAN')
        frozen.require('WAN' in available.get('source_label', ''), '必须读取local API source_label证明WAN')
        frozen.require('回落' in available.get('warning', ''), '缺少LAN失败回落证据')
        report['available'] = {k: v for k, v in available.items() if k != 'token'}
        report['events'].append('default_auto_check_lan_failure_production_wan_available_2.11')

        def notice_ready():
            evidence = api.request('/api/update/validation-read')
            dom = evidence.get('dom') or {}
            frozen.require(not dom.get('settings_ever_opened') and not dom.get('settings_open'),
                           '设置窗口曾被打开，不能证明无设置交互自动提醒')
            return evidence if evidence.get('loaded') and dom.get('notice_open') else None

        observation = wait('真实window.loaded与自动更新弹窗', notice_ready, 25)
        boot_log = (data / 'nas-ssh-client.log').read_text(encoding='utf-8')
        frozen.require('已安装任务栏最小化/还原钩子' in boot_log or '安装任务栏最小化钩子失败' in boot_log,
                       '缺少原业务真实window.loaded日志marker')
        report['original_window_loaded_marker_verified'] = True
        dom = observation['dom']
        frozen.require(dom.get('notice_current') == 'v2.10' and dom.get('notice_version') == 'v2.11',
                       '真实DOM弹窗版本不符')
        manifest = updater.verify_manifest(observation['manifest'])
        frozen.require(manifest['version'] == '2.11' and manifest['sha256'] == final_hash and
                       manifest['size'] == final.stat().st_size, '在线签名清单不是本地最终2.11包')
        report.update(loaded=True, automatic_notice_dom=dom, manifest=manifest)
        report['events'].append('real_loaded_notice_without_settings_or_user_click')
        token = available['token']
        response = api.request('/api/update/download', {}, token)
        report['download_response'] = {k: v for k, v in response.items() if k != 'token'}
        downloaded = wait('真实WAN下载与签名PE哈希验证', lambda: state_is('downloaded'), 55)
        frozen.require(downloaded.get('source') == share and 'WAN' in downloaded.get('source_label', ''),
                       '下载实际源不是生产WAN')
        observation = api.request('/api/update/validation-read')
        package = Path(observation['downloaded_path']).resolve()
        frozen.require(package.is_relative_to((data / 'updates/downloads').resolve()), '下载路径越过隔离目录')
        frozen.require(observation['manifest'] == manifest, '下载清单发生变化')
        updater.verify_package(package, manifest)
        frozen.require(frozen.sha(package) == final_hash, '下载包与最终2.11不一致')
        frozen.require(frozen.sha(target) == fixture_hash, '旧fixture被替换，违反download-only')
        frozen.require(not list((data / 'updates').glob('handoff-*')), '禁止创建助手交接任务')
        frozen.require(not list((data / 'updates/downloads').glob('*.part')), '成功后残留part')
        report.update(downloaded={k: v for k, v in downloaded.items() if k != 'token'},
                      downloaded_path=str(package), downloaded_sha256=final_hash,
                      downloaded_pe=updater._product_info(package),
                      signed_manifest_verified=True, package_hash_pe_verified=True,
                      applied=False, download_trigger='local_API_POST_without_user_click')
        report['events'].append('production_final_2.11_signed_pe_hash_downloaded_not_applied')
        if args.cancel_after_download:
            api.request('/api/update/cancel', {}, token)
            report['cancel_requested_after_verified_download'] = True
        report['status'] = 'passed'
    except BaseException:
        report['status'] = 'failed'
        report['traceback'] = traceback.format_exc()
    finally:
        try:
            if tracker is not None:
                try:
                    if api is not None and tracker.target_records(target):
                        observation = api.request('/api/update/validation-read')
                        cleanup['active_sessions_before_close'] = observation['active_sessions']
                        cleanup['window_count_before_close'] = observation['window_count']
                        frozen.require(observation['active_sessions'] == 0 and
                                       api.request('/api/sessions') == [], '关闭前存在SSH会话，拒绝关闭')
                        cleanup['normal_close_requested'] = True
                        api.request('/api/window/close', {})
                        cleanup['normal_close_acknowledged'] = True
                    frozen.wait_for('自有fixture正常退出', lambda: not tracker.members(), tracker, 8)
                    cleanup['normal_close_completed'] = True
                except Exception:
                    cleanup['normal_close_error'] = traceback.format_exc()
                finally:
                    # 只对尚存的精确身份句柄兜底，不按映像名称或PID重新认领。
                    try:
                        if tracker.members():
                            cleanup['terminated_owned_tree'] = True
                            tracker.stop()
                    finally:
                        cleanup['remaining_owned_pids'] = tracker.members()
                        report['tracked_processes'] = tracker.evidence()
                        report['tracker_errors'] = tracker.errors
                frozen.require(not cleanup['remaining_owned_pids'] and not tracker.errors,
                               '自有进程清理或跟踪失败')
            elif process is not None:
                # 仅Popen刚创建的进程句柄，绝不按名称停止用户客户端。
                if process.poll() is None:
                    process.kill()
                process.wait(timeout=3)
                report['status'] = 'failed'
                cleanup['root_only_fallback'] = True
            else:
                cleanup['remaining_owned_pids'] = []
        except BaseException:
            report['status'] = 'failed'
            report['cleanup_traceback'] = traceback.format_exc()
        finally:
            if tracker is not None:
                tracker.close()
            if guard is not None:
                guard.close()
            if console is not None:
                console.close()
            report['cleanup'] = cleanup
            report['all_owned_processes_stopped'] = cleanup['remaining_owned_pids'] == []
            report['api_requests'] = api.requests if api else []
            try:
                if (data / 'settings.json').exists():
                    persisted = frozen.read_json(data / 'settings.json')
                    frozen.require(all(persisted.get(k) == v for k, v in settings.items() if k != 'window'),
                                   '隔离未知字段或配置改变')
                    frozen.require(persisted.get('auto_update_check', True) is True, '自动检查默认true未保留')
                    frozen.require(frozen.sha(data / 'saved_connections.json') == saved_hash and
                                   frozen.read_json(data / 'theme.json') == {'name': 'dark'}, '隔离连接或主题改变')
                    report['config_preservation'] = dict(unknown_fields=True, default_auto_check=True,
                                                        lan_source=True, saved_connections=True, theme=True)
                report['source_unchanged'] = before == frozen.source_hashes()
                report['formal_packages_unchanged'] = base_hash == frozen.sha(base) and final_hash == frozen.sha(final)
                frozen.require(report['source_unchanged'] and report['formal_packages_unchanged'], '源码或正式包改变')
            except BaseException:
                report['status'] = 'failed'
                report['preservation_traceback'] = traceback.format_exc()
            log = data / 'nas-ssh-client.log'
            report['boot_log'] = log.read_text(encoding='utf-8', errors='replace') if log.exists() else ''
            report.update(finished=True, finished_at=stamp(), elapsed_seconds=round(time.monotonic() - started, 3))
            report['exit_code'] = 0 if report['status'] == 'passed' and report['all_owned_processes_stopped'] else 1
            write_report(run / 'result.json', report)
            write_report(report_path, report)
    print('验证结果：' + report['status'] + '；报告：' + str(report_path), flush=True)
    return report['exit_code']


def desktop_runner(args):
    """只注册唯一任务，直接schtasks /Run；不启动detached GUI或写PS1/bat。"""
    _, _, report_path = preflight(args)
    validation = WORKSPACE / '.workbuddy-ai/validation'
    if not validation.is_dir():
        raise AssertionError('独立运行器父目录必须存在')
    runner = validation / ('share-desktop-' + uuid.uuid4().hex)
    runner.mkdir()
    task_name = 'WorkBuddy-Share-Frozen-' + uuid.uuid4().hex
    who = subprocess.run(['whoami'], check=True, capture_output=True, text=True).stdout.strip()
    worker_args = [str(Path(__file__).resolve()), '--base', args.base, '--report', str(report_path),
                   '--deadline', str(args.deadline), '--desktop-worker', '--worker-log', str(runner / 'worker.log')]
    if args.expected_package:
        worker_args += ['--expected-package', args.expected_package]
    if args.cancel_after_download:
        worker_args += ['--cancel-after-download']
    ns = 'http://schemas.microsoft.com/windows/2004/02/mit/task'
    ET.register_namespace('', ns)
    task = ET.Element('{' + ns + '}Task', version='1.2')

    def child(parent, name, text=None, **attrs):
        el = ET.SubElement(parent, '{' + ns + '}' + name, attrs)
        el.text = text
        return el

    principals = child(task, 'Principals')
    principal = child(principals, 'Principal', id='CurrentUser')
    child(principal, 'UserId', who)
    child(principal, 'LogonType', 'InteractiveToken')
    child(principal, 'RunLevel', 'LeastPrivilege')
    settings = child(task, 'Settings')
    child(settings, 'MultipleInstancesPolicy', 'IgnoreNew')
    child(settings, 'DisallowStartIfOnBatteries', 'false')
    child(settings, 'StopIfGoingOnBatteries', 'false')
    child(settings, 'ExecutionTimeLimit', 'PT3M')
    actions = child(task, 'Actions', Context='CurrentUser')
    execute = child(actions, 'Exec')
    child(execute, 'Command', sys.executable)
    child(execute, 'Arguments', subprocess.list2cmdline(worker_args))
    child(execute, 'WorkingDirectory', str(ROOT))
    xml = runner / 'task.xml'
    ET.ElementTree(task).write(xml, encoding='utf-16', xml_declaration=True)
    created = False
    try:
        subprocess.run(['schtasks', '/Create', '/TN', task_name, '/XML', str(xml)], check=True, timeout=10)
        created = True
        subprocess.run(['schtasks', '/Run', '/TN', task_name], check=True, timeout=10)
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            if report_path.exists():
                value = json.loads(report_path.read_text(encoding='utf-8'))
                if value.get('finished'):
                    pid = value.get('worker_pid')
                    if pid:
                        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
                        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
                        kernel.OpenProcess.restype = wintypes.HANDLE
                        kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
                        kernel.WaitForSingleObject.restype = wintypes.DWORD
                        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
                        handle = kernel.OpenProcess(0x100000, False, pid)
                        if handle:
                            try:
                                remaining_ms = int(max(0, deadline - time.monotonic()) * 1000)
                                if kernel.WaitForSingleObject(handle, remaining_ms) != 0:
                                    raise TimeoutError('finished已写入但独立worker未在120秒内退出')
                            finally:
                                kernel.CloseHandle(handle)
                        elif ctypes.get_last_error() != 87:
                            raise OSError('无法只读确认独立worker已退出')
                    print('独立桌面验证完成且worker已退出；报告：' + str(report_path), flush=True)
                    return value['exit_code']
            threading.Event().wait(0.25)
        raise TimeoutError('独立任务120秒截止未得到finished报告；不停止用户应用，不重试、不判通过')
    finally:
        if created:
            # 删除的只是本轮计划任务注册，不使用/End以免打断worker的finally清理。
            subprocess.run(['schtasks', '/Delete', '/TN', task_name, '/F'], check=True, timeout=10)


def main():
    parser = argparse.ArgumentParser(description='生产WAN冻结检查下载验证，禁止apply，发布最终包后才运行')
    parser.add_argument('--base', required=True, help='最终share-synced/v2.10正式EXE')
    parser.add_argument('--report', required=True, help='已有父目录内的新独立报告路径')
    parser.add_argument('--expected-package', help='最终2.11包；默认base同级v2.11目录')
    parser.add_argument('--signing-key', help='兼容参数，忽略且不读取；无需签名私钥')
    parser.add_argument('--cancel-after-download', action='store_true', help='验包完成后可选cancel，仍不apply')
    parser.add_argument('--deadline', type=float, default=100, help='单轮操作期限，默认100秒，最多100秒；清理另外有界')
    parser.add_argument('--desktop-runner', action='store_true', help='当前用户独立交互式计划任务，120秒截止')
    parser.add_argument('--desktop-worker', action='store_true', help=argparse.SUPPRESS)
    parser.add_argument('--worker-log', help=argparse.SUPPRESS)
    args = parser.parse_args()
    if not 0 < args.deadline <= 100:
        parser.error('--deadline必须在0至100秒之间')
    if args.desktop_runner and args.desktop_worker:
        parser.error('runner和worker不能同时指定')
    if args.desktop_worker:
        if not args.worker_log:
            parser.error('worker必须有独立日志路径')
        sys.path.insert(0, str(SITE))
        os.environ['PYTHONPATH'] = str(SITE)
        with Path(args.worker_log).open('a', encoding='utf-8') as stream:
            sys.stdout = sys.stderr = stream
            try:
                return validate(args)
            except BaseException:
                traceback.print_exc()
                report_path = Path(args.report).absolute()
                existing = json.loads(report_path.read_text(encoding='utf-8')) if report_path.exists() else {}
                if not existing.get('finished'):
                    existing.update(status='failed', finished=True, exit_code=1, worker_pid=os.getpid(),
                                    finished_at=stamp(), traceback=traceback.format_exc())
                    write_report(report_path, existing)
                return 1
    return desktop_runner(args) if args.desktop_runner else validate(args)


if __name__ == '__main__':
    raise SystemExit(main())

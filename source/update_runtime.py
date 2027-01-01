"""局域网更新的 aiohttp 接入与安全退出编排，不导入主程序或 GUI。"""
from __future__ import annotations

import asyncio
import inspect
import ipaddress
import json
import logging
from pathlib import Path
import re
import secrets
import sys
from urllib.parse import urlsplit

from aiohttp import web

import updater
from share_source import DEFAULT_SHARE_SOURCE

_LOG = logging.getLogger(__name__)
_NAS_PREFIXES = tuple('/api/' + name for name in (
    'files', 'snapshot', 'volume', 'bcache', 'btrfs', 'device', 'smart',
    'services', 'lvm', 'probe'))
_FILES_LOCAL = {'/api/files/upload/begin', '/api/files/upload/cancel'}
_BALANCE_ROUTES = {'/api/btrfs/balance/start', '/api/btrfs/balance/status',
                   '/api/btrfs/overview'}
_BALANCE_PENDING = {'running', 'active', 'paused', 'error', 'unknown'}


def boot_log(message):
    # 延迟导入，隔离测试不触发 utils 的目录创建和 Win32 初始化。
    from utils import boot_log as write_log
    write_log(message)


class UpdateRuntime:
    """在后端事件循环内使用；落盘失败须由 flush_callback 抛出异常。"""

    def __init__(self, manager, data_dir, settings, version_reader,
                 flush_callback, exit_callback, *, auto_delay=3.0,
                 auto_interval=24 * 60 * 60, drain_timeout=15.0,
                 connection_timeout=10.0, exit_delay=0.3, archive_callback=None):
        self.manager = manager
        self.data_dir = Path(data_dir)
        self.settings = settings
        self.flush_callback = flush_callback
        self.exit_callback = exit_callback
        self.archive_callback = archive_callback
        try:
            full = version_reader()
        except Exception:
            if getattr(sys, 'frozen', False):
                raise
            full = ''
        if not full and getattr(sys, 'frozen', False):
            raise updater.UpdateError('无法读取当前 EXE 版本，禁止猜测更新版本')
        self.current = updater.pe_version(full) if full else '2.10'
        updater.parse_version(self.current)
        self.client = updater.UpdateClient(
            source=settings.get('lan_update_source', updater.DEFAULT_SOURCE),
            current=self.current, directory=self.data_dir / 'updates' / 'downloads',
            share_source=DEFAULT_SHARE_SOURCE)
        self.auto_delay = auto_delay
        self.auto_interval = auto_interval
        self.drain_timeout = drain_timeout
        self.connection_timeout = connection_timeout
        self.exit_delay = exit_delay
        self._token = secrets.token_urlsafe(32)
        self._gate = False
        self._committed = False
        self._closed = False
        self._cancel_requested = False
        self._active = {}
        self._drained = asyncio.Event()
        self._drained.set()
        # 保存会话对象而不只保存 sid，避免重连后把旧任务当成新连接的任务。
        self._balances = {}
        self._display = {}
        self._client_task = None
        self._apply_task = None
        self._auto_task = None
        # 仅表示本次启动的单次自动检查，不占用 busy，也不随每日检查重置。
        self._startup_check = ('pending' if settings.get('auto_update_check', True)
                               else 'skipped')
        self._exit_task = None
        self._threads = set()
        self._installed = False

    @property
    def token(self):
        return self._token

    @property
    def preparing(self):
        return self._gate

    def _busy(self):
        return (self._gate or self._committed or bool(self._threads)
                or any(task is not None and not task.done()
                       for task in (self._client_task, self._apply_task))
                or self.client.status().get('busy', False))

    def _restore_blockers(self, sessions=None):
        blockers = []
        if sessions is None:
            sessions = list(self.manager._sessions.values())
        for session in sessions:
            job = getattr(session, 'restore_job', None) or {}
            state = job.get('status')
            if state and state != 'done':
                blockers.append('快照还原尚未安全完成、清理或状态未知，请先确认 NAS 任务状态')
        return blockers

    def _blockers(self):
        result = self._restore_blockers()
        if self._active:
            result.append(f'仍有 {len(self._active)} 个 NAS 请求正在执行')
        for (_, mount), (_, state) in self._balances.items():
            if state in _BALANCE_PENDING:
                result.append(f'BTRFS {mount} 平衡尚未完成或状态无法确认')
        return list(dict.fromkeys(result))

    def status(self):
        """只读快照，不做 SSH 查询；token 仅通过此 getter 暴露。"""
        value = self.client.status()
        value.update(self._display)
        value.update(busy=self._busy(), current=self.current,
                     source=value.get('source') or self.client.source, token=self.token,
                     preparing=self.preparing, committed=self._committed,
                     auto_check_enabled=self.settings.get('auto_update_check', True) is not False,
                     startup_check=self._startup_check,
                     blockers=self._blockers(),
                     disconnect_warning='更新将断开所有 SSH 会话；无法追踪手动终端命令，'
                                        '请确认这些命令已安全完成，更新不会取消 NAS 后台任务。')
        return value

    def _response(self, code=200, message=None, *, with_token=False):
        value = self.status()
        if not with_token:
            value.pop('token')
        body = {'ok': code < 400, 'data': value}
        if message is not None:
            body['message'] = message
        return web.json_response(body, status=code,
                                 headers={'Cache-Control': 'no-store'})

    def _same_origin(self, request):
        hosts = request.headers.getall('Host', [])
        if len(hosts) != 1 or not re.fullmatch(
                r'(?:localhost|127(?:\.[0-9]{1,3}){3}|\[::1\]):[1-9][0-9]{0,4}', hosts[0]):
            return False
        transport = request.transport
        local = transport.get_extra_info('sockname') if transport else None
        peer = transport.get_extra_info('peername') if transport else None
        try:
            host = urlsplit('http://' + hosts[0])
            host_ok = host.hostname == 'localhost' or ipaddress.ip_address(host.hostname).is_loopback
            remote_ok = (peer is not None and ipaddress.ip_address(peer[0]).is_loopback
                         and ipaddress.ip_address(request.remote).is_loopback)
            if not host_ok or not remote_ok or local is None or host.port != local[1]:
                return False
            origin = str(request.url.origin())
        except (ValueError, TypeError):
            return False
        origins = request.headers.getall('Origin', [])
        sites = request.headers.getall('Sec-Fetch-Site', [])
        return (len(origins) <= 1 and (not origins or origins[0] == origin)
                and len(sites) <= 1 and (not sites or sites[0] in ('same-origin', 'none')))

    @staticmethod
    def _tracked(request):
        path = request.path
        if path in _FILES_LOCAL:
            return False
        if path == '/api/sessions' or path.startswith('/api/sessions/'):
            return request.method not in ('GET', 'HEAD', 'OPTIONS')
        return any(path == prefix or path.startswith(prefix + '/') for prefix in _NAS_PREFIXES)

    @web.middleware
    async def middleware(self, request, handler):
        if request.path == '/api/update' or request.path.startswith('/api/update/'):
            if not self._same_origin(request):
                return self._response(403, '更新接口仅允许本机同源访问')
            if request.method == 'POST':
                if request.content_type != 'application/json':
                    return self._response(415, '更新请求必须使用 application/json')
                tokens = request.headers.getall('X-Update-Token', [])
                if len(tokens) != 1 or not secrets.compare_digest(
                        tokens[0].encode('utf-8'), self.token.encode('ascii')):
                    return self._response(403, '更新令牌无效，请重新读取更新状态')
            response = await handler(request)
            response.headers['Cache-Control'] = 'no-store'
            return response
        tracked = self._tracked(request)
        if self._gate and (tracked or request.path == '/ws/terminal'):
            return web.json_response({'ok': False, 'message': '正在准备更新，请稍后重试 NAS 操作'}, status=503)
        if not tracked:
            return await handler(request)
        marker = object()
        self._active[marker] = request.path
        self._drained.clear()
        try:
            response = await handler(request)
            if request.path in _BALANCE_ROUTES:
                self._remember_balance(request, response)
            return response
        finally:
            self._active.pop(marker, None)
            if not self._active:
                self._drained.set()

    def _remember_balance(self, request, response):
        # 只读这些路由已生成的 UTF-8 JSON，不消费 文件流也不再发 SSH。
        session = self.manager._sessions.get(request.query.get('sid', ''))
        if session is None:
            return
        mount = request.query.get('mount', '')
        key = (id(session), mount)
        try:
            payload = json.loads(response.body.decode('utf-8'))
            data = payload.get('data') if payload.get('ok') is True else None
            if not isinstance(data, dict):
                raise ValueError('响应无法确认')
            if request.path == '/api/btrfs/overview':
                if data.get('ok') is not True:
                    raise ValueError('总览无法确认')
                for volume in data.get('volumes', []):
                    mp = volume.get('mount')
                    if isinstance(mp, str) and mp:
                        state = (volume.get('balance') or {}).get('state', 'unknown')
                        self._balances[(id(session), mp)] = (session, state)
                return
            if not mount:
                return
            state = data.get('state', 'unknown')
            if request.path.endswith('/start') and data.get('ok') is True:
                state = 'running'
            if data.get('ok') is not True:
                state = 'unknown'
            self._balances[key] = (session, state)
        except (ValueError, UnicodeError, AttributeError, TypeError):
            if mount:
                self._balances[key] = (session, 'unknown')
            else:
                for existing, (owner, _) in list(self._balances.items()):
                    if owner is session:
                        self._balances[existing] = (owner, 'unknown')

    def install(self, app):
        if self._installed:
            raise RuntimeError('更新路由已安装')
        if self.middleware not in app.middlewares:
            app.middlewares.insert(0, self.middleware)
        app.router.add_get('/api/update/status', self._get_status)
        for name in ('check', 'download', 'cancel', 'apply'):
            app.router.add_post('/api/update/' + name, getattr(self, '_post_' + name))
        self._installed = True

    async def _get_status(self, request):
        return self._response(with_token=True)

    async def _body(self, request):
        try:
            body = await request.json()
        except (ValueError, UnicodeError):
            return None
        return body if isinstance(body, dict) else None

    async def _post_check(self, request):
        return await self._begin_client_request(request, 'check')

    async def _post_download(self, request):
        return await self._begin_client_request(request, 'download')

    async def _begin_client_request(self, request, action):
        if await self._body(request) is None:
            return self._response(400, '更新请求必须是 JSON 对象')
        if self._closed or self._busy():
            return self._response(409, '已有更新操作正在进行或程序正在退出')
        if action == 'download' and not self.client.status().get('available'):
            return self._response(409, '请先检查可用的新版本')
        self._launch_client(action)
        return self._response(202)

    def _launch_client(self, action, *, automatic=False):
        self._cancel_requested = False
        self._display = dict(state='checking' if action == 'check' else 'downloading',
                             message='正在检查在线更新' if action == 'check' else '正在下载更新')
        self._client_task = asyncio.create_task(self._run_client(action, automatic))

    async def _run_client(self, action, automatic):
        self._display = {}
        try:
            await getattr(self.client, action)()
        except (asyncio.CancelledError, updater.UpdateCancelled):
            self._display = dict(state='cancelled', message='更新操作已取消')
        except Exception as exc:
            self._display = dict(state='error', message=f'在线更新失败：{exc}')
            if automatic:
                try:
                    boot_log(f'自动检查在线更新失败：{exc}，不影响正常使用')
                except Exception:
                    _LOG.warning('自动检查在线更新失败：%s，不影响正常使用', exc)

    async def _post_apply(self, request):
        body = await self._body(request)
        if body is None or body.get('confirm_disconnect') is not True:
            return self._response(400, '请明确确认断开 SSH 会话后再更新')
        if self._closed or self._busy():
            return self._response(409, '已有更新操作正在进行或程序正在退出')
        path = self.client.downloaded_path
        if (self.status().get('state') != 'downloaded' or not path
                or not Path(path).is_file() or not self.client.manifest):
            return self._response(409, '请先下载并校验更新包')
        # 本段到创建任务之间不 await，阻止请求在检查与 gate 之间穿入。
        self._cancel_requested = False
        self._gate = True
        self._display = dict(state='preparing', message='正在等待 NAS 操作完成并准备更新')
        blockers = self._restore_blockers()
        if blockers:
            self._recover('；'.join(blockers))
            return self._response(409, '；'.join(blockers))
        self._apply_task = asyncio.create_task(self._apply())
        return self._response(202)

    def _recover(self, message):
        self._gate = False
        self._display = dict(state='downloaded', message=message)

    def _assert_quiet(self, sessions=None):
        if self._cancel_requested or self._closed:
            raise updater.UpdateCancelled('更新准备已取消')
        blockers = self._restore_blockers(sessions)
        if self._active:
            blockers.append('NAS 操作仍在执行，请完成后重试更新')
        if blockers:
            raise updater.UpdateError('；'.join(blockers))

    async def _check_balances(self):
        for key, (session, _) in list(self._balances.items()):
            conn = getattr(session, 'conn', None)
            if conn is None or conn.is_closed():
                raise updater.UpdateError(f'无法确认 BTRFS {key[1]} 平衡状态：SSH 已断开')
            result = await session.btrfs_balance_status(key[1])
            # 查询接口在某些断连情况下可能返回 none，必须再次检查连接。
            if (conn.is_closed() or getattr(session, 'conn', None) is not conn
                    or not isinstance(result, dict) or result.get('ok') is not True):
                raise updater.UpdateError(f'无法确认 BTRFS {key[1]} 平衡状态')
            state = result.get('state', 'unknown')
            self._balances[key] = (session, state)
            if state not in ('done', 'none'):
                raise updater.UpdateError(f'BTRFS {key[1]} 平衡仍运行、暂停或状态无法确认，请先处理')

    async def _thread(self, function, *args, **kwargs):
        # 取消 asyncio task 不会停止线程；保留引用，禁止并行交接，close 时收尾。
        task = asyncio.create_task(asyncio.to_thread(function, *args, **kwargs))
        self._threads.add(task)
        def finished(done):
            self._threads.discard(done)
            if not done.cancelled():
                done.exception()
        task.add_done_callback(finished)
        return await asyncio.shield(task)

    async def _callback(self, callback):
        result = callback()
        return await result if inspect.isawaitable(result) else result

    async def _apply(self):
        try:
            blockers = self._restore_blockers()
            if blockers:
                raise updater.UpdateError('；'.join(blockers))
            try:
                await asyncio.wait_for(self._drained.wait(), timeout=self.drain_timeout)
            except asyncio.TimeoutError as exc:
                raise updater.UpdateError('NAS 请求未在等待期限内完成，未取消它们，请稍后重试') from exc
            self._assert_quiet()
            await self._check_balances()
            self._assert_quiet()
            async def prepare(*, preflight=False):
                message = ('正在预检更新助手，就绪后再关闭 SSH 会话' if preflight else
                           '正在启动更新助手并等待就绪')
                self._display = dict(state='preparing', message=message)
                handoff = await self._thread(updater.prepare_handoff, sys.executable,
                                              self.client.downloaded_path, self.client.manifest,
                                              self.data_dir, self.client.source, preflight=preflight)
                if not await self._thread(updater.wait_ready, handoff.job_path, handoff=handoff):
                    operation = '预检' if preflight else '就绪'
                    raise updater.UpdateError(f'更新助手{operation}超时，保留旧客户端')
                return handoff

            # A probe checks the real helper before disconnecting SSH. Start the
            # separate commit-capable task after the potentially long archive.
            needs_archive = self.archive_callback is not None
            handoff = await prepare(preflight=needs_archive)
            sessions = list(self.manager._sessions.values())
            self._assert_quiet(sessions)
            await self._check_balances()
            self._assert_quiet(sessions)
            connections = [s.conn for s in sessions if getattr(s, 'conn', None) is not None]
            failure = None
            try:
                await self.manager.close_all()
            except Exception as exc:
                failure = exc
            for conn in connections:
                try:
                    await asyncio.wait_for(conn.wait_closed(), timeout=self.connection_timeout)
                except Exception as exc:
                    failure = failure or exc
            if failure is not None:
                raise updater.UpdateError(f'SSH 会话未安全关闭，未提交更新：{failure}')
            if self.archive_callback is not None:
                self._display = dict(state='preparing', message='正在保存并归档会话记录，完成后继续更新')
                await self.archive_callback(sessions)
            if await self._callback(self.flush_callback) is False:
                raise updater.UpdateError('配置落盘失败，未提交更新')
            self._assert_quiet(sessions)
            if needs_archive:
                handoff = await prepare()
                self._assert_quiet(sessions)
            # commit 同步完成后立即标记，不允许取消介入 marker 写入与标记之间。
            handoff.check_running()
            updater.commit_handoff(handoff.job_path)
            self._committed = True
            self._display = dict(state='restarting', message='更新已提交，正在正常退出并重启')
            self._exit_task = asyncio.create_task(self._exit())
        except (asyncio.CancelledError, updater.UpdateCancelled):
            if not self._committed:
                self._recover('更新准备已取消，旧客户端继续运行')
        except Exception as exc:
            if not self._committed:
                self._recover(f'无法安全更新：{exc}')
            try:
                boot_log(f'更新交接未完成：{exc}')
            except Exception:
                _LOG.warning('更新交接未完成：%s', exc)

    async def _exit(self):
        await asyncio.sleep(self.exit_delay)
        try:
            await self._callback(self.exit_callback)
        except Exception as exc:
            _LOG.error('更新已提交，但正常退出回调失败：%s', exc)

    async def _post_cancel(self, request):
        if await self._body(request) is None:
            return self._response(400, '更新请求必须是 JSON 对象')
        if self._committed:
            return self._response(409, '更新已提交，不能取消，请等待正常退出')
        self._cancel_requested = True
        self._finish_startup_check()
        if self._apply_task is not None and not self._apply_task.done():
            self._apply_task.cancel()
            self._recover('更新准备已取消，旧客户端继续运行')
        if self._client_task is not None and not self._client_task.done():
            self.client.cancel()
            self._client_task.cancel()
            self._display = dict(state='cancelled', message='更新操作已取消')
        # 不等待任务清理；后台线程仍占用更新单任务槽，且没有提交许可。
        return self._response(202)

    def start(self):
        """服务已监听后在后端事件循环调用；自动失败只记录中文日志。"""
        if not self._closed and (self._auto_task is None or self._auto_task.done()):
            self._auto_task = asyncio.create_task(self._auto_check())
            # 即使任务在首次执行前被取消，也不能留下 pending。
            self._auto_task.add_done_callback(lambda _: self._finish_startup_check())

    def _finish_startup_check(self):
        if self._startup_check == 'pending':
            self._startup_check = 'skipped'
        elif self._startup_check == 'checking':
            self._startup_check = 'error'

    async def _auto_check(self):
        try:
            await asyncio.sleep(self.auto_delay)
            while not self._closed:
                startup = self._startup_check == 'pending'
                if (self.settings.get('auto_update_check', True) and not self._busy()
                        and self.status().get('state') != 'downloaded'):
                    if startup:
                        self._startup_check = 'checking'
                    self._launch_client('check', automatic=True)
                    await asyncio.shield(self._client_task)
                    # _run_client 会吞掉异常，必须读取实际结果，不能仅凭任务完成判成功。
                    if startup and self._startup_check == 'checking':
                        self._startup_check = ('done' if self.status().get('state')
                                               in ('available', 'current') else 'error')
                elif startup:
                    self._startup_check = 'skipped'
                await asyncio.sleep(self.auto_interval)
        finally:
            self._finish_startup_check()

    async def close(self):
        """只取消本运行时任务；不取消 NAS handler，也不撤销已提交的更新。"""
        if self._closed:
            return
        self._closed = True
        self._finish_startup_check()
        current = asyncio.current_task()
        tasks = [t for t in (self._auto_task, self._client_task, self._apply_task)
                 if t is not None and t is not current and not t.done()]
        if self._client_task in tasks:
            self.client.cancel()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if self._threads:
            await asyncio.gather(*list(self._threads), return_exceptions=True)
        if not self._committed:
            self._gate = False
        # 已提交的延迟退出不取消；退出回调调用 close 时不能等待自身。
        if self._exit_task is not None and self._exit_task is not current:
            await asyncio.shield(self._exit_task)

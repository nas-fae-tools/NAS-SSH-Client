"""Drain terminal writers and archive finalized recordings before allowing exit."""
import asyncio
from aiohttp import web
import record_archive as ra
import term_snapshot as ts


class ShutdownArchive:
    def __init__(self, manager, archive, flush, ready, *, drain_timeout=15):
        self.manager, self.archive = manager, archive
        self.flush, self.ready = flush, ready
        self.drain_timeout = drain_timeout
        self.gate = False
        self.task = None
        self.inflight = set()
        self.recordings = set()
        self.state = {'phase': 'idle', 'token': '', 'message': '', 'completed': 0, 'total': 0, 'drained': False}

    def status(self):
        return dict(self.state, busy=self.archive.busy)

    def exit_failed(self, token):
        if self.state['token'] == token and self.state['phase'] == 'ready':
            self.state.update(phase='failed', message='记录已保存，但窗口未能关闭。请重试退出或留在客户端。')

    @web.middleware
    async def middleware(self, request, handler):
        if request.path.startswith('/api/close/'):
            return await handler(request)
        mutating = request.method not in ('GET', 'HEAD', 'OPTIONS')
        if self.gate and (mutating or request.path == '/ws/terminal'):
            return web.json_response({'ok': False, 'message': '正在保存会话记录并退出，请等待归档完成'}, status=503)
        tracked = mutating and (request.path == '/api/sessions' or request.path.startswith('/api/sessions/'))
        task = asyncio.current_task()
        if tracked:
            self.inflight.add(task)
        try:
            return await handler(request)
        finally:
            if tracked:
                self.inflight.discard(task)

    def start(self, token):
        if self.task and not self.task.done():
            return
        self.gate = self.archive.shutdown_mode = True
        self.state.update(phase='disconnecting', token=token, message='正在断开 SSH 并保存最后的输出…', completed=0, total=0)
        self.task = asyncio.create_task(self._run())

    async def _drain(self):
        self.state['drained'] = False
        if self.inflight:
            _, pending = await asyncio.wait(list(self.inflight), timeout=self.drain_timeout)
            if pending:
                raise RuntimeError('连接操作尚未完成，请稍后重试；客户端仍保留运行。')
        sessions = list(self.manager._sessions.values())
        background = []
        for session in sessions:
            if session.recording:
                self.recordings.add(session.recording)
            for name in ('_reconnect_task', '_device_info_task'):
                task = getattr(session, name, None)
                if task and not task.done():
                    task.cancel()
                    background.append(task)
        if background:
            await asyncio.gather(*background, return_exceptions=True)
        await asyncio.wait_for(self.manager.close_all(), timeout=self.drain_timeout)
        owners = {r._owner for r in self.recordings if r._owner is not None and not r._owner.done()}
        if owners:
            _, pending = await asyncio.wait(owners, timeout=self.drain_timeout)
            if pending:
                raise RuntimeError('终端末尾输出仍在保存，请稍后重试。')
        for recording in self.recordings:
            recording.finish()
            if recording._lock.locked():
                raise RuntimeError('会话记录尚未完成收尾，请稍后重试。')
        if ts.Recorder.ACTIVE or ts.Recorder.CONNECTED:
            raise RuntimeError('仍有会话正在写入记录，请稍后重试。')
        self.state['drained'] = True

    async def _archive_all(self):
        archive = self.archive
        files = list(archive._files())
        if archive.startup_error:
            raise RuntimeError(archive.startup_error)
        # An installation with no NAS configured still supports local-only use.
        if not archive.config and not archive.error:
            return
        pending = []
        target = ra.target_id(archive.config)
        for host, name, path in files:
            if archive.config.get('enabled') is False and (host, name) not in archive.requested:
                continue
            row = archive.state['records'].get(host + '/' + name, {})
            if (row.get('signature') == ra.signature(path, True) and row.get('target') == target
                    and not row.get('error') and not row.get('retired') and not row.get('waiting_network')):
                continue
            pending.append((host, name))
        archive.requested.update(pending)
        archive._save_state()  # Persist before any network operation or optional local-only exit.
        self.state.update(phase='uploading', total=len(pending), completed=0, message='正在将完整会话记录归档到 NAS…')
        if pending and not archive.config.get('host_key'):
            raise RuntimeError('NAS 归档配置尚未就绪，请检查备份设置后重试。')
        for host, name in pending:
            try:
                await archive.upload(host, name)
            except ra.ArchiveUnavailable:
                self.state['message'] = ra.OFFLINE_MESSAGE
                return ra.OFFLINE_MESSAGE
            archive.requested.discard((host, name))
            archive.forced.discard((host, name))
            archive._save_state()
            self.state['completed'] += 1
        # Also wait for a previously running automatic upload to release its files.
        async with archive.lock:
            pass

    async def _run(self):
        try:
            await self._drain()
            deferred = await self._archive_all()
            await asyncio.to_thread(self.flush)
            message = (deferred + ' 正在退出…' if deferred else
                       '会话记录已保存，归档任务已处理，正在退出…')
            self.state.update(phase='ready', message=message)
            self.ready(self.state['token'])
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            # Archive transport errors have already been scrubbed by ArchiveService.
            message = self.archive.error or str(exc) or type(exc).__name__
            self.state.update(phase='failed', message=message[:400])

    async def before_update(self, sessions):
        """The updater must finish the same archive boundary before committing exit."""
        self.recordings.update(s.recording for s in sessions if getattr(s, 'recording', None))
        self.gate = self.archive.shutdown_mode = True
        try:
            await self._drain()
            await self._archive_all()
        finally:
            self.gate = self.archive.shutdown_mode = False
            self.archive.wake.set()

    async def action(self, token, action):
        if not isinstance(token, str) or token != self.state['token'] or self.state['phase'] != 'failed':
            raise ValueError('退出请求已失效或仍在处理中')
        if action == 'retry':
            self.start(token)
        elif action == 'stay':
            self.gate = self.archive.shutdown_mode = False
            self.archive.wake.set()
            self.state.update(phase='idle', token='', message='')
        elif action == 'leave-local':
            if not self.state['drained']:
                raise ValueError('本地记录尚未完成保存，暂不能退出')
            self.archive._save_state()
            await asyncio.to_thread(self.flush)
            self.state.update(phase='ready', message='本地记录和待上传队列已保存，正在退出…')
            self.ready(token)
        else:
            raise ValueError('未知退出操作')
        return self.status()

    def install(self, app, cancelled):
        app.middlewares.insert(0, self.middleware)
        async def handle(request):
            try:
                if request.method == 'GET':
                    return web.json_response({'ok': True, 'data': self.status()})
                origin = request.headers.get('Origin')
                if request.content_type != 'application/json' or (origin and origin != f'{request.scheme}://{request.host}'):
                    raise ValueError('退出操作需要本机同源 JSON 请求')
                data = await request.json()
                token = data.get('token')
                action = request.match_info['action']
                result = await self.action(token, action)
                if action == 'stay':
                    cancelled(token)
                return web.json_response({'ok': True, 'data': result})
            except Exception as exc:
                return web.json_response({'ok': False, 'message': str(exc)}, status=400)
        app.router.add_get('/api/close/status', handle)
        app.router.add_post('/api/close/{action}', handle)

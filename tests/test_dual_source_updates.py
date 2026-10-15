"""双源隔离回归：分享全部 mock，LAN 重定向仅使用 loopback，不运行 EXE。"""
import asyncio
import builtins
import copy
import importlib.util
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'source'))
import updater as u
import share_source as share
from aiohttp import web
from test_updater import DATA, PUBLIC, signed, pe_info


class DualSourceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.manifest = signed()
        self.lan_manifest = self.manifest
        self.wan_manifest = signed()
        self.lan_error = None
        self.lan_mode = 'normal'
        self.wan_mode = 'normal'
        self.attempts = []
        self.wan = mock.Mock(spec=share.ShareSource)
        self.wan.source = share.DEFAULT_SHARE_SOURCE
        self.wan.label = share.ShareSource.label
        self.wan.read_manifest = mock.AsyncMock(side_effect=self.read_wan)
        self.wan.stream_package = mock.AsyncMock(side_effect=self.stream_wan)
        factory = mock.patch.object(share, 'ShareSource', return_value=self.wan)
        factory.start()
        self.addCleanup(factory.stop)
        pe = mock.patch.object(u, '_read_pe_info', return_value=pe_info())
        self.pe = pe.start()
        self.addCleanup(pe.stop)
        self.client = u.UpdateClient(u.DEFAULT_SOURCE, '2.09', self.root / 'updates', PUBLIC,
                                     share_source=share.DEFAULT_SHARE_SOURCE)
        self.lan = mock.AsyncMock(side_effect=self.stream_lan)
        self.client._stream = self.lan

    def record_attempt(self, source):
        files = list(self.client.directory.glob('*.part'))
        self.assertEqual(len(files), 1)
        self.assertEqual(files[0].stat().st_size, 0)
        self.assertEqual(self.client.status()['progress'], 0.0)
        self.assertEqual(self.client.status()['source'], source)
        self.assertFalse(list(self.client.directory.glob('*.exe')))
        self.attempts.append((source, files[0]))

    async def stream_lan(self, url, limit, timeout, consumer):
        if url.endswith('latest.json'):
            self.assertEqual(timeout, u.CHECK_TIMEOUT)
            self.assertEqual(limit, u.MAX_MANIFEST_BYTES)
            if self.lan_error is not None:
                raise self.lan_error
            data = u._json_bytes(self.lan_manifest)
            consumer(data, len(data))
            return len(data)
        self.assertEqual(timeout, u.DOWNLOAD_TIMEOUT)
        self.assertEqual(limit, self.manifest['size'])
        self.assertEqual(url, self.client.source + self.manifest['package'] +
                         '?sha256=' + self.manifest['sha256'])
        self.record_attempt(self.client.source)
        if self.lan_mode == 'before':
            raise OSError('局域网连接断开')
        if self.lan_mode == 'after':
            consumer(DATA[:1024], 1024)
            raise OSError('局域网流中断')
        if self.lan_mode == 'flag':
            consumer(DATA[:1024], 1024)
            self.client._cancel.set()
            raise OSError('取消同时连接断开')
        if self.lan_mode == 'cancel':
            consumer(DATA[:1024], 1024)
            raise asyncio.CancelledError()
        if self.lan_mode == 'overflow':
            consumer(DATA + b'x', len(DATA) + 1)
            return len(DATA) + 1
        body = b'x' * len(DATA) if self.lan_mode == 'hash' else DATA
        consumer(body, len(body))
        return len(body)

    async def read_wan(self, *, timeout, cancelled):
        self.assertEqual(timeout, 20)
        self.assertFalse(cancelled())
        self.assertEqual(self.client.status()['source'], share.DEFAULT_SHARE_SOURCE)
        if self.wan_mode == 'read_error':
            raise share.ShareError('匿名分享读取失败')
        return u._json_bytes(self.wan_manifest)

    async def stream_wan(self, package, size, consumer, *, timeout, cancelled):
        self.assertEqual((package, size), (self.manifest['package'], len(DATA)))
        self.assertEqual(timeout, 300)
        self.assertFalse(cancelled())
        self.record_attempt(share.DEFAULT_SHARE_SOURCE)
        if self.wan_mode == 'stream_error':
            consumer(DATA[:1024], 1024)
            raise share.ShareError('匿名分享流中断')
        if self.wan_mode == 'cancel':
            raise asyncio.CancelledError()
        body = b'x' * len(DATA) if self.wan_mode == 'hash' else DATA
        consumer(body[:1024], 1024)
        consumer(body[1024:], len(body))
        return len(body)

    def assert_clean(self):
        self.assertFalse(list(self.root.rglob('*.part')))
        self.assertFalse(list(self.root.rglob('*.exe')))
        self.assertIsNone(self.client.downloaded_path)
        self.assertFalse(self.client.status()['busy'])

    def assert_success(self, path, source):
        self.assertEqual(Path(path).read_bytes(), DATA)
        self.assertFalse(list(self.root.rglob('*.part')))
        self.assertEqual(self.client.source, u.DEFAULT_SOURCE)
        self.assertEqual(self.client.selected_source, source)
        status = self.client.status()
        self.assertEqual(status['source'], source)
        self.assertEqual(status['selected_source'], source)
        self.assertEqual(status['source_label'], self.client.selected_label)
        self.assertEqual(status['state'], 'downloaded')
        self.assertEqual(status['progress'], 1.0)
        self.assertFalse(status['busy'])
        self.assertEqual(status['error'], '')
        self.assertEqual(status['source_errors'], {})
        self.assertEqual(self.client.manifest, self.manifest)

    async def test_both_reachable_lan_wins_without_reading_higher_wan(self):
        self.wan_manifest = signed(version='4.20')
        self.assertEqual(await self.client.check(), self.manifest)
        self.assert_success(await self.client.download(), u.DEFAULT_SOURCE)
        self.wan.read_manifest.assert_not_awaited()
        self.wan.stream_package.assert_not_awaited()

    async def test_current_or_older_lan_never_probes_wan(self):
        for version in ('2.09', '2.9', '2.08'):
            with self.subTest(version=version):
                self.lan_manifest = signed(version=version)
                await self.client.check()
                self.assertEqual(self.client.status()['state'], 'current')
                self.assertFalse(self.client.status()['available'])
                self.assertEqual(self.client.selected_source, u.DEFAULT_SOURCE)
                with self.assertRaises(u.UpdateError):
                    await self.client.download()
        self.wan.read_manifest.assert_not_awaited()
        self.wan.stream_package.assert_not_awaited()

    async def test_check_timeout_auth_and_invalid_signature_fall_back(self):
        for failure in ('timeout', 'auth', 'signature', 'json'):
            with self.subTest(failure=failure):
                self.lan_error = (TimeoutError('局域网超时') if failure == 'timeout'
                                  else u.UpdateError('HTTP 401') if failure == 'auth' else None)
                self.lan_manifest = (dict(self.manifest, sig='') if failure == 'signature'
                                     else {'version': '2.10'} if failure == 'json' else self.manifest)
                value = await self.client.check()
                self.assertEqual(value, self.wan_manifest)
                self.assertEqual(self.client.selected_source, share.DEFAULT_SHARE_SOURCE)
                self.assertIn('回落', self.client.status()['warning'])
                self.assertEqual(self.client.status()['source_errors'], {})
                self.assertEqual(self.client.status()['error'], '')
                self.assertEqual(self.client.source, u.DEFAULT_SOURCE)
        self.assertEqual(self.wan.read_manifest.await_count, 4)
        self.wan.stream_package.assert_not_awaited()

    async def test_wan_manifest_must_independently_verify(self):
        await self.client.check()
        self.lan_manifest = dict(self.manifest, sig='')
        self.wan_manifest = dict(self.manifest, notes='篡改')
        with self.assertRaisesRegex(u.UpdateError, '签名无效'):
            await self.client.check()
        self.assertIsNone(self.client.manifest)
        self.assertIsNone(self.client.selected_source)
        self.assertFalse(self.client.status()['available'])
        self.assertEqual(self.client.status()['version'], '')
        self.assertEqual(self.client.status()['notes'], '')
        self.assertEqual(len(self.client.status()['source_errors']), 2)
        self.wan.stream_package.assert_not_awaited()

    async def test_independent_timeouts_and_status_reset(self):
        self.lan_error = TimeoutError('LAN 五秒预算')
        await self.client.check()
        self.wan.read_manifest.assert_awaited_once_with(timeout=20,
                                                      cancelled=self.client._cancel.is_set)
        self.lan_error = None
        await self.client.check()
        status = self.client.status()
        self.assertEqual(status['source'], u.DEFAULT_SOURCE)
        self.assertEqual(status['warning'], '')
        self.assertEqual(status['source_errors'], {})
        self.assertEqual(status['error'], '')
        self.assertEqual(status['configured_lan'], u.DEFAULT_SOURCE)
        self.assertEqual(status['configured_share'], share.DEFAULT_SHARE_SOURCE)
        self.assertEqual(self.wan.read_manifest.await_count, 1)

    async def test_lan_download_failure_starts_fresh_part_and_digest(self):
        await self.client.check()
        for mode in ('before', 'after', 'hash', 'overflow'):
            with self.subTest(mode=mode):
                await self.client.check()
                self.attempts.clear()
                self.lan_mode = mode
                path = await self.client.download()
                self.assert_success(path, share.DEFAULT_SHARE_SOURCE)
                self.assertEqual([source for source, _ in self.attempts],
                                 [u.DEFAULT_SOURCE, share.DEFAULT_SHARE_SOURCE])
                # v2.13: 下载包改按清单 SHA-256 确定性命名，两次尝试共用同一
                # part 路径；「新鲜起点」由尝试开始时的 unlink + 'xb' 独占创建保证。
                self.assertEqual(self.attempts[0][1], self.attempts[1][1])
                self.assertNotEqual(self.manifest['sig'], self.wan_manifest['sig'])
                self.assertIn('回落', self.client.status()['warning'])
                Path(path).unlink()
        self.assertEqual(self.wan.read_manifest.await_count, 4)

    async def test_pe_failure_falls_back_only_after_full_verification(self):
        await self.client.check()
        self.pe.side_effect = [dict(pe_info(), ProductName='错误产品'), pe_info()]
        with mock.patch.object(u, 'verify_package', wraps=u.verify_package) as verify:
            path = await self.client.download()
        self.assert_success(path, share.DEFAULT_SHARE_SOURCE)
        self.assertEqual(verify.call_count, 2)
        for call in verify.call_args_list:
            self.assertTrue(str(call.args[0]).endswith('.part'))
            self.assertEqual(call.args[1:], (self.manifest, PUBLIC))

    async def test_fallback_requires_all_six_fields_exactly(self):
        await self.client.check()
        self.lan_mode = 'after'
        changes = ({'sha256': '0' * 64}, {'version': '4.20'}, {'notes': '不同说明'},
                   {'size': len(DATA) - 1}, {'product': 'other'}, {'package': '../evil.exe'})
        for change in changes:
            with self.subTest(change=change):
                self.wan_manifest = signed(**change)
                with self.assertRaises(u.UpdateError):
                    await self.client.download()
                self.assert_clean()
                self.assertEqual(self.client.manifest, self.manifest)
                self.assertEqual(self.client.selected_source, u.DEFAULT_SOURCE)
        self.wan.stream_package.assert_not_awaited()

    async def test_download_fallback_rejects_invalid_wan_signature(self):
        await self.client.check()
        self.lan_mode = 'hash'
        self.wan_manifest = dict(self.manifest, sig='')
        with self.assertRaisesRegex(u.UpdateError, '签名无效'):
            await self.client.download()
        self.assert_clean()
        self.wan.stream_package.assert_not_awaited()

    async def test_fallback_failures_clean_files_and_allow_retry(self):
        await self.client.check()
        self.lan_mode = 'after'
        for mode in ('read_error', 'stream_error', 'hash', 'pe'):
            with self.subTest(mode=mode):
                self.wan_mode = mode
                self.pe.return_value = (pe_info('2.09.2026.106-1737')
                                        if mode == 'pe' else pe_info())
                with self.assertRaises(u.UpdateError):
                    await self.client.download()
                self.assert_clean()
                self.assertEqual(self.client.manifest, self.manifest)
        self.wan_mode = 'normal'
        self.pe.return_value = pe_info()
        self.assert_success(await self.client.download(), share.DEFAULT_SHARE_SOURCE)

    async def test_wan_selected_download_uses_only_wan(self):
        self.lan_error = u.UpdateError('LAN 不可用')
        selected = await self.client.check()
        self.manifest = selected
        self.lan.reset_mock()
        self.wan.read_manifest.reset_mock()
        self.assert_success(await self.client.download(), share.DEFAULT_SHARE_SOURCE)
        self.lan.assert_not_awaited()
        self.wan.read_manifest.assert_not_awaited()
        self.wan.stream_package.assert_awaited_once()

    async def test_wan_selected_failure_never_switches_back_to_lan(self):
        self.lan_error = TimeoutError('LAN 不可用')
        self.manifest = await self.client.check()
        self.lan.reset_mock()
        self.wan.read_manifest.reset_mock()
        self.wan_mode = 'stream_error'
        with self.assertRaisesRegex(u.UpdateError, '匿名分享下载失败'):
            await self.client.download()
        self.assert_clean()
        self.lan.assert_not_awaited()
        self.wan.read_manifest.assert_not_awaited()

    async def test_wan_package_cancellation_cleans_part_without_lan_retry(self):
        self.lan_error = TimeoutError('LAN 不可用')
        self.manifest = await self.client.check()
        self.lan.reset_mock()
        self.wan_mode = 'cancel'
        with self.assertRaises(asyncio.CancelledError):
            await self.client.download()
        self.assert_clean()
        self.assertEqual(self.client.status()['state'], 'cancelled')
        self.lan.assert_not_awaited()

    async def test_changed_selected_manifest_fails_before_any_download(self):
        await self.client.check()
        self.client.manifest['notes'] = '签名后篡改'
        self.lan.reset_mock()
        with self.assertRaisesRegex(u.UpdateError, '签名无效'):
            await self.client.download()
        self.assert_clean()
        self.lan.assert_not_awaited()
        self.wan.read_manifest.assert_not_awaited()
        self.wan.stream_package.assert_not_awaited()

    async def test_cancel_or_cancel_flag_never_falls_back(self):
        for mode in ('cancel', 'flag'):
            with self.subTest(mode=mode):
                await self.client.check()
                self.lan_mode = mode
                with self.assertRaises((asyncio.CancelledError, u.UpdateCancelled)):
                    await self.client.download()
                self.assertEqual(self.client.status()['state'], 'cancelled')
                self.assert_clean()
        self.wan.read_manifest.assert_not_awaited()
        self.wan.stream_package.assert_not_awaited()

    async def test_check_cancel_flag_between_sources_never_queries_wan(self):
        async def cancel_then_fail(*args):
            self.client._cancel.set()
            raise TimeoutError('取消与超时同时发生')
        self.lan.side_effect = cancel_then_fail
        with self.assertRaises(u.UpdateCancelled):
            await self.client.check()
        self.assertEqual(self.client.status()['state'], 'cancelled')
        self.wan.read_manifest.assert_not_awaited()

    async def test_task_cancel_between_phases_is_not_cleared_by_begin(self):
        task = asyncio.current_task()
        task.cancel()
        try:
            with self.assertRaises(asyncio.CancelledError):
                await self.client.check()
        finally:
            task.uncancel()
            # task.cancel() 的待交付取消仍须消费，避免影响测试框架。
            try:
                await asyncio.sleep(0)
            except asyncio.CancelledError:
                pass
        self.assertFalse(self.client.status()['busy'])
        self.lan.assert_not_awaited()
        self.wan.read_manifest.assert_not_awaited()

    async def test_check_download_mutex_and_external_cancellation(self):
        started = asyncio.Event()
        release = asyncio.Event()

        async def waiting(*args, **kwargs):
            started.set()
            await release.wait()

        for operation in ('check', 'download'):
            with self.subTest(operation=operation):
                self.lan.side_effect = self.stream_lan
                await self.client.check()
                started.clear()
                self.lan.side_effect = waiting
                task = asyncio.create_task(getattr(self.client, operation)())
                await asyncio.wait_for(started.wait(), 2)
                with self.assertRaisesRegex(u.UpdateError, '已有更新操作'):
                    await self.client.check()
                with self.assertRaisesRegex(u.UpdateError, '已有更新操作'):
                    await self.client.download()
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
                self.assert_clean()
                self.assertEqual(self.client.status()['state'], 'cancelled')
        self.wan.read_manifest.assert_not_awaited()
        self.wan.stream_package.assert_not_awaited()

    async def test_ui_thread_cancel_and_wan_phase_cancel(self):
        await self.client.check()
        self.lan_mode = 'after'
        started = asyncio.Event()

        async def waiting(*args, **kwargs):
            started.set()
            await asyncio.Event().wait()

        self.wan.read_manifest.side_effect = waiting
        task = asyncio.create_task(self.client.download())
        await asyncio.wait_for(started.wait(), 2)
        await asyncio.to_thread(self.client.cancel)
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assert_clean()
        self.wan.stream_package.assert_not_awaited()
        self.wan.read_manifest.side_effect = self.read_wan
        self.assert_success(await self.client.download(), share.DEFAULT_SHARE_SOURCE)

    async def test_cancellation_after_pe_verification_never_renames_or_falls_back(self):
        await self.client.check()
        original = u.verify_package

        def verify_and_cancel(*args):
            original(*args)
            self.client._cancel.set()

        with mock.patch.object(u, 'verify_package', side_effect=verify_and_cancel):
            with self.assertRaises(u.UpdateCancelled):
                await self.client.download()
        self.assert_clean()
        self.wan.read_manifest.assert_not_awaited()

    async def test_safe_paths_rechecked_for_each_attempt(self):
        await self.client.check()
        self.lan_mode = 'after'
        with mock.patch.object(u, '_safe_path', wraps=u._safe_path) as safe:
            path = await self.client.download()
        self.assert_success(path, share.DEFAULT_SHARE_SOURCE)
        for _, partial in self.attempts:
            self.assertIn(mock.call(partial), safe.call_args_list)
        self.assertEqual(sum(call == mock.call(self.client.directory, directory=True)
                             for call in safe.call_args_list), 2)

    async def test_lan_redirects_are_not_followed(self):
        hits = []

        async def redirect(request):
            return web.Response(status=307, headers={'Location': '/forbidden'})

        async def forbidden(request):
            hits.append(request.path)
            return web.Response(body=DATA)

        app = web.Application()
        app.router.add_get('/forbidden', forbidden)
        app.router.add_get('/{path:.*}', redirect)
        runner = web.AppRunner(app)
        await runner.setup()
        try:
            site = web.TCPSite(runner, '127.0.0.1', 0)
            await site.start()
            port = site._server.sockets[0].getsockname()[1]
            self.client.source = f'http://127.0.0.1:{port}/'
            self.client._stream = u.UpdateClient._stream.__get__(self.client)
            self.manifest = await self.client.check()
            self.assertEqual(self.client.selected_source, share.DEFAULT_SHARE_SOURCE)
            self.assertEqual(hits, [])
            # 另一次选择 LAN 后，让包端点也重定向，只能重新验签后从 WAN 下载。
            self.client.manifest = self.manifest
            self.client._select_source(self.client.source)
            await self.client.download()
            self.assertEqual(hits, [])
            self.assertEqual(self.client.selected_source, share.DEFAULT_SHARE_SOURCE)
            self.assertFalse(list(self.root.rglob('*.part')))
        finally:
            await runner.cleanup()


class ConfigurationTests(unittest.TestCase):
    def test_share_is_opt_in_and_positional_api_unchanged(self):
        with tempfile.TemporaryDirectory() as directory, \
                mock.patch.object(share, 'ShareSource') as factory:
            client = u.UpdateClient(u.DEFAULT_SOURCE, '2.09', directory, PUBLIC)
        factory.assert_not_called()
        self.assertIsNone(client.share_source)
        self.assertEqual(client.status()['configured_share'], '')

    def test_only_fixed_share_is_accepted_and_public_url_is_canonical(self):
        with tempfile.TemporaryDirectory() as directory:
            alias_url = share.DEFAULT_SHARE_SOURCE.replace('://ug.link/', '://www.ug.link/')
            client = u.UpdateClient(directory=directory, share_source=alias_url)
            self.assertEqual(client.share_source, share.DEFAULT_SHARE_SOURCE)
            self.assertEqual(client.status()['configured_share'], share.DEFAULT_SHARE_SOURCE)
            invalid = ('https://example.com/', u.DEFAULT_SOURCE,
                       share.DEFAULT_SHARE_SOURCE.replace('https:', 'http:'),
                       share.DEFAULT_SHARE_SOURCE.replace(share.SHARE_ID, '0' * 32),
                       share.DEFAULT_SHARE_SOURCE + '&password=secret',
                       share.DEFAULT_SHARE_SOURCE.replace('ug.link/', 'evil.ug.link/'))
            for source in invalid:
                with self.subTest(source=source), self.assertRaises(u.UpdateError):
                    u.UpdateClient(directory=directory, share_source=source)
            with self.assertRaises(u.UpdateError):
                u.UpdateClient(share.DEFAULT_SHARE_SOURCE, directory=directory)
            with self.assertRaises(u.UpdateError):
                u.validate_source(share.DEFAULT_SHARE_SOURCE)

    def test_updater_can_load_by_full_path_without_share_or_third_party_imports(self):
        original_import = builtins.__import__

        def stdlib_only(name, *args, **kwargs):
            if name.split('.')[0] in ('share_source', 'aiohttp', 'cryptography', 'webview'):
                raise AssertionError('助手导入阶段不得加载分享或第三方模块')
            return original_import(name, *args, **kwargs)

        spec = importlib.util.spec_from_file_location('isolated_updater', u.__file__)
        module = importlib.util.module_from_spec(spec)
        with mock.patch.object(builtins, '__import__', side_effect=stdlib_only):
            spec.loader.exec_module(module)
            with tempfile.TemporaryDirectory() as directory:
                client = module.UpdateClient(directory=directory)
                self.assertEqual(client.source, u.DEFAULT_SOURCE)

    def test_old_helper_source_validation_stays_lan_only(self):
        from test_updater import HandoffTests
        fixture = HandoffTests(methodName='test_validate_boundary_and_token')
        fixture.setUp()
        try:
            self.assertEqual(u._validate_job(fixture.job_path, runtime=False)['source'], u.DEFAULT_SOURCE)
            job = copy.deepcopy(fixture.job)
            job['source'] = share.DEFAULT_SHARE_SOURCE
            u._write_json(fixture.job_path, job)
            with self.assertRaises(u.UpdateError):
                u._validate_job(fixture.job_path, runtime=False)
        finally:
            fixture.tearDown()


if __name__ == '__main__':
    unittest.main()

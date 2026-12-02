"""Decoder contract, local-origin guard, failures, and native-session boundaries."""
import asyncio
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'source'))
import remote_decoder as rd
import utils


class TargetTests(unittest.TestCase):
    def test_observed_double_encoded_result(self):
        self.assertEqual(rd.normalize_target('{"ip":"relay.example.com","port":42499}'),
                         {'host': 'relay.example.com', 'port': 42499})

    def test_invalid_results_and_untrusted_origins(self):
        for host in ('https://example.com', 'x@example.com', 'x/evil', '', ' x', 'x;cmd', '-host', 'a..b'):
            with self.subTest(host=host), self.assertRaises(rd.DecodeError):
                rd.normalize_target({'ip': host, 'port': 22})
        for port in (0, 65536, True, 22.1, '22x', None, '２２'):
            with self.subTest(port=port), self.assertRaises(rd.DecodeError):
                rd.normalize_target({'ip': '192.0.2.7', 'port': port})
        for url in ('http://proadmin.ugnas.com', 'https://proadmin.ugnas.com.evil.test',
                    'https://evil@proadmin.ugnas.com', 'https://proadmin.ugnas.com:444', None):
            self.assertFalse(rd.trusted_url(url))
        self.assertTrue(rd.trusted_url(rd.LOGIN_URL))


class ServiceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.decoder = rd.RemoteDecoder(Mock())

    async def test_login_required_and_fixed_payload(self):
        self.decoder._request = AsyncMock(return_value={'code': 200, 'data': {
            'decryptData': '{"ip":"relay.example.com","port":42499}'}})
        with self.assertRaises(rd.DecodeError) as raised:
            await self.decoder.decode('cipher-fixture')
        self.assertTrue(raised.exception.need_login)
        self.decoder._request.assert_not_called()
        self.decoder._token = 'fixture-token'
        result = await self.decoder.decode('  fixture+with/slash==  ')
        self.assertEqual(result['port'], 42499)
        self.decoder._request.assert_awaited_once_with(
            '/prod-api/technical/support/decryptData', 'fixture-token',
            {'encryptData': 'fixture+with/slash=='})
        self.assertNotIn('fixture-token', json.dumps(self.decoder.snapshot()))

    async def test_expired_login_clears_only_its_own_token(self):
        self.decoder._token = 'expired-fixture'
        self.decoder._request = AsyncMock(side_effect=rd.DecodeError('expired', 401, True))
        with self.assertRaises(rd.DecodeError):
            await self.decoder.decode('cipher')
        self.assertFalse(self.decoder.snapshot()['authenticated'])

    async def test_candidate_requires_server_validation(self):
        self.decoder._candidate = (0, 'unverified-fixture')
        self.decoder._request = AsyncMock(side_effect=rd.DecodeError('denied', 401, True))
        self.assertFalse((await self.decoder.status())['authenticated'])
        self.decoder._candidate = (0, 'valid-fixture')
        self.decoder._request = AsyncMock(return_value={'code': 200})
        self.assertTrue((await self.decoder.status())['authenticated'])
        self.decoder._request.assert_awaited_once_with('/prod-api/getInfo', 'valid-fixture')

    async def test_abandoned_candidate_cannot_sign_in_after_window_closes(self):
        self.decoder._candidate = (0, 'fixture')
        gate = asyncio.Event()
        async def delayed(*_):
            await gate.wait()
            return {'code': 200}
        self.decoder._request = delayed
        task = asyncio.create_task(self.decoder.status())
        await asyncio.sleep(0)
        self.decoder.shutdown()
        gate.set()
        self.assertFalse((await task)['authenticated'])

    async def test_permission_error_does_not_erase_valid_login(self):
        self.decoder._token = 'valid-fixture'
        self.decoder._request = AsyncMock(side_effect=rd.DecodeError('permission', 403))
        with self.assertRaises(rd.DecodeError):
            await self.decoder.decode('cipher')
        self.assertTrue(self.decoder.snapshot()['authenticated'])

    async def test_offline_login_does_not_open_a_native_window(self):
        self.decoder.login = Mock()
        with patch.object(rd.aiohttp, 'ClientSession', side_effect=rd.aiohttp.ClientConnectionError()):
            with self.assertRaises(rd.DecodeError) as raised:
                await self.decoder.start_login()
        self.assertTrue(raised.exception.unavailable)
        self.assertEqual(str(raised.exception), rd.UNAVAILABLE_MESSAGE)
        self.decoder.login.assert_not_called()
        self.decoder._create_window.assert_not_called()

    async def test_existing_authentication_does_not_open_another_login(self):
        self.decoder._token = 'synthetic-already-authenticated'
        with patch.object(rd.aiohttp, 'ClientSession') as session:
            self.assertTrue((await self.decoder.start_login())['authenticated'])
        session.assert_not_called()
        self.decoder._create_window.assert_not_called()


class PersistenceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / 'nested' / 'auth.json'
        self.store = rd.EncryptedTokenStore(self.path, utils.encrypt_secret, utils.decrypt_secret)
        self.fixture_token = 'synthetic-session-token-never-a-real-credential'

    async def login(self):
        decoder = rd.RemoteDecoder(Mock(), self.store)
        decoder._candidate = (decoder._revision, self.fixture_token)
        decoder._request = AsyncMock(return_value={'code': 200})
        await decoder.status()
        return decoder

    @unittest.skipUnless(os.name == 'nt', 'Windows DPAPI integration')
    async def test_dpapi_session_survives_shutdown_and_a_new_instance(self):
        decoder = await self.login()
        self.assertTrue(decoder.snapshot()['remembered'])
        saved = self.path.read_text('utf-8')
        self.assertNotIn(self.fixture_token, saved)
        self.assertTrue(json.loads(saved)['token'].startswith('dpapi:'))
        decoder.shutdown()
        self.assertFalse(decoder.snapshot()['authenticated'])
        restarted = rd.RemoteDecoder(Mock(), self.store)
        self.assertFalse(restarted.snapshot()['authenticated'])
        self.assertEqual(restarted.snapshot()['state'], 'checking')
        restarted._request = AsyncMock(side_effect=[{'code': 200}, {'code': 200, 'data': {
            'decryptData': {'ip': '192.0.2.9', 'port': 2222}}}])
        self.assertEqual(await restarted.decode('synthetic-code'), {'host': '192.0.2.9', 'port': 2222})
        self.assertTrue(restarted.snapshot()['remembered'])
        restarted._create_window.assert_not_called()
        self.assertEqual(restarted._request.await_args_list[0].args,
                         ('/prod-api/getInfo', self.fixture_token))
        self.assertIn('已恢复', restarted.snapshot()['message'])

    @unittest.skipUnless(os.name == 'nt', 'Windows DPAPI integration')
    async def test_cached_401_clears_disk_and_requires_new_login(self):
        await self.login()
        restarted = rd.RemoteDecoder(Mock(), self.store)
        restarted._request = AsyncMock(side_effect=rd.DecodeError('expired', 401, True))
        with self.assertRaises(rd.DecodeError) as raised:
            await restarted.decode('synthetic-code')
        self.assertTrue(raised.exception.need_login)
        self.assertFalse(self.path.exists())
        self.assertFalse(restarted.snapshot()['remembered'])
        self.assertFalse(rd.RemoteDecoder(Mock(), self.store).snapshot()['authenticated'])

    @unittest.skipUnless(os.name == 'nt', 'Windows DPAPI integration')
    async def test_decode_401_also_clears_disk(self):
        decoder = await self.login()
        decoder._request = AsyncMock(side_effect=rd.DecodeError('expired', 401, True))
        with self.assertRaises(rd.DecodeError):
            await decoder.decode('synthetic-code')
        self.assertFalse(self.path.exists())
        self.assertFalse(decoder.snapshot()['authenticated'])

    @unittest.skipUnless(os.name == 'nt', 'Windows DPAPI integration')
    async def test_vpn_failure_and_403_preserve_cache_and_recover_without_login(self):
        await self.login()
        saved = self.path.read_bytes()
        for status in (502, 504, 403):
            with self.subTest(status=status):
                restarted = rd.RemoteDecoder(Mock(), self.store)
                restarted._request = AsyncMock(side_effect=rd.DecodeError('unavailable', status))
                with self.assertRaises(rd.DecodeError) as raised:
                    await restarted.decode('synthetic-code')
                self.assertFalse(raised.exception.need_login)
                self.assertEqual(raised.exception.status, status)
                self.assertEqual(self.path.read_bytes(), saved)
                await restarted.status()
                restarted._request.assert_awaited_once()  # Polls back off during an outage.
                restarted._request = AsyncMock(side_effect=[{'code': 200}, {'code': 200, 'data': {
                    'decryptData': {'ip': '192.0.2.9', 'port': 22}}}])
                self.assertEqual((await restarted.decode('synthetic-code'))['port'], 22)
                restarted._create_window.assert_not_called()

    async def test_encryption_fallback_never_writes_plaintext_or_base64(self):
        self.store._encrypt = lambda token: 'plain:' + token
        decoder = await self.login()
        self.assertTrue(decoder.snapshot()['authenticated'])
        self.assertFalse(decoder.snapshot()['remembered'])
        self.assertFalse(self.path.exists())
        self.assertIn('加密保存失败', decoder.snapshot()['message'])

    async def test_failed_atomic_write_keeps_login_and_cleans_temporary_files(self):
        self.store._encrypt = lambda token: 'dpapi:synthetic-encrypted-data'
        with patch.object(rd.os, 'replace', side_effect=PermissionError('synthetic denial')):
            decoder = await self.login()
        self.assertTrue(decoder.snapshot()['authenticated'])
        self.assertFalse(decoder.snapshot()['remembered'])
        self.assertFalse(self.path.exists())
        self.assertEqual(list(self.path.parent.glob('.decoder-auth-*')), [])

    async def test_bad_cache_does_not_crash_or_accept_unprotected_credentials(self):
        self.path.parent.mkdir(parents=True)
        variants = ['broken json', '[]', 'x' * 65537]
        for token in ('plain:encoded', 'unprotected', None, 123, 'dpapi:corrupt'):
            variants.append(json.dumps({'version': 1, 'origin': rd.ORIGIN, 'token': token}))
        variants.append(json.dumps({'version': 1, 'origin': 'https://other.test', 'token': 'dpapi:any'}))
        for raw in variants:
            with self.subTest(raw=raw[:60]):
                self.path.write_text(raw, 'utf-8')
                decoder = rd.RemoteDecoder(Mock(), self.store)
                self.assertEqual(decoder.snapshot()['state'], 'idle')
                self.assertFalse(decoder.snapshot()['authenticated'])

    async def test_shutdown_during_validation_cannot_persist_the_abandoned_token(self):
        decoder = rd.RemoteDecoder(Mock(), self.store)
        decoder._candidate = (0, self.fixture_token)
        gate = asyncio.Event()
        async def delayed(*_):
            await gate.wait()
            return {'code': 200}
        decoder._request = delayed
        task = asyncio.create_task(decoder.status())
        await asyncio.sleep(0)
        decoder.shutdown()
        gate.set()
        await task
        self.assertFalse(self.path.exists())

    @unittest.skipUnless(os.name == 'nt', 'Windows DPAPI integration')
    async def test_old_inflight_401_cannot_erase_new_account_cache(self):
        decoder = await self.login()
        gate = asyncio.Event()
        async def delayed(*_):
            await gate.wait()
            raise rd.DecodeError('expired', 401, True)
        decoder._request = delayed
        task = asyncio.create_task(decoder.decode('synthetic-code'))
        await asyncio.sleep(0)
        decoder._revision += 1
        decoder._candidate = (decoder._revision, 'new-synthetic-session')
        decoder._request = AsyncMock(return_value={'code': 200})
        await decoder.status()
        gate.set()
        with self.assertRaises(rd.DecodeError):
            await task
        self.assertTrue(decoder.snapshot()['authenticated'])
        self.assertEqual(self.store.load(), 'new-synthetic-session')


class TransportTests(unittest.IsolatedAsyncioTestCase):
    async def test_login_connectivity_probe_and_server_outage(self):
        http_status = [200]
        async def login_page(request):
            return web.Response(status=http_status[0], text='Synthetic internal login page')
        app = web.Application()
        app.router.add_get('/login', login_page)
        async with TestClient(TestServer(app)) as client:
            with patch.object(rd, 'LOGIN_URL', str(client.make_url('/login'))):
                decoder = rd.RemoteDecoder(Mock())
                decoder.login = Mock(return_value={'state': 'login'})
                self.assertEqual(await decoder.start_login(), {'state': 'login'})
                decoder.login.assert_called_once()
                decoder.login.reset_mock()
                http_status[0] = 503
                with self.assertRaises(rd.DecodeError) as raised:
                    await decoder.start_login()
                self.assertTrue(raised.exception.unavailable)
                decoder.login.assert_not_called()
                http_status[0] = 403
                with self.assertRaises(rd.DecodeError) as raised:
                    await decoder.start_login()
                self.assertFalse(raised.exception.unavailable)
                self.assertEqual(raised.exception.status, 403)

    async def test_local_api_reports_upstream_outage_without_requesting_login(self):
        decoder = rd.RemoteDecoder(Mock())
        decoder._token = 'synthetic-authenticated'
        decoder._request = AsyncMock(side_effect=rd.DecodeError(rd.UNAVAILABLE_MESSAGE, 502, unavailable=True))
        app = web.Application()
        decoder.install(app)
        async with TestClient(TestServer(app)) as client:
            response = await client.post('/api/decoder/decrypt', headers={'X-SSH-Decoder': '1'},
                                         json={'encryptData': 'synthetic-code'})
            result = await response.json()
            self.assertEqual(response.status, 502)
            self.assertTrue(result['unavailable'])
            self.assertFalse(result['need_login'])
            self.assertEqual(result['message'], rd.UNAVAILABLE_MESSAGE)
            self.assertTrue(decoder.snapshot()['authenticated'])

    async def test_real_chunked_http_and_no_redirects(self):
        received = []
        async def endpoint(request):
            received.append((request.path, request.headers.get('Authorization'), await request.json()))
            response = web.StreamResponse(headers={'Content-Type': 'application/json'})
            await response.prepare(request)
            for part in (b'{"code":200,', b'"data":{"decryptData":', b'"{\\"ip\\":\\"192.0.2.7\\",\\"port\\":22}"}}'):
                await response.write(part)
                await asyncio.sleep(0.01)
            await response.write_eof()
            return response
        app = web.Application()
        app.router.add_post('/prod-api/technical/support/decryptData', endpoint)
        app.router.add_get('/redirect', lambda r: web.HTTPFound('/must-not-follow'))
        server = TestServer(app)
        await server.start_server()
        try:
            with patch.object(rd, 'ORIGIN', str(server.make_url('')).rstrip('/')):
                decoder = rd.RemoteDecoder(Mock())
                decoder._token = 'transport-fixture'
                self.assertEqual(await decoder.decode('cipher+value=='), {'host':'192.0.2.7','port':22})
                self.assertEqual(received, [('/prod-api/technical/support/decryptData', 'Bearer transport-fixture', {'encryptData':'cipher+value=='})])
                with self.assertRaises(rd.DecodeError) as raised:
                    await decoder._request('/redirect', 'fixture')
                self.assertEqual(raised.exception.status, 502)
        finally:
            await server.close()

    async def test_api_guard_and_status_never_returns_credentials(self):
        decoder = rd.RemoteDecoder(Mock())
        decoder._token = 'never-leak-this'
        app = web.Application()
        decoder.install(app)
        async with TestClient(TestServer(app)) as client:
            response = await client.get('/api/decoder/status')
            self.assertEqual(response.status, 403)
            headers={'X-SSH-Decoder':'1', 'Origin':'https://untrusted.example'}
            response = await client.post('/api/decoder/decrypt', headers=headers, json={'encryptData':'x'})
            self.assertEqual(response.status, 403)
            response = await client.get('/api/decoder/status', headers={'X-SSH-Decoder':'1'})
            self.assertEqual(response.status, 200)
            self.assertNotIn('never-leak-this', await response.text())
            self.assertEqual(response.headers['Cache-Control'], 'no-store')
            response = await client.post('/api/decoder/decrypt', headers={'X-SSH-Decoder':'1'}, json=[])
            self.assertEqual(response.status, 400)


if __name__ == '__main__':
    unittest.main()

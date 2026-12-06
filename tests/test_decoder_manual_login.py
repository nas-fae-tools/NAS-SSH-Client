"""Manual popup behavior after removing silent authentication."""
import asyncio
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'source'))
import remote_decoder as rd


class Event:
    def __iadd__(self, callback):
        return self


class ManualLoginTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.window = Mock()
        self.window.events = SimpleNamespace(closed=Event())
        self.window.get_current_url.return_value = rd.LOGIN_URL
        self.window.evaluate_js.return_value = None
        self.factory = Mock(return_value=self.window)
        self.decoder = rd.RemoteDecoder(self.factory)
        self.addCleanup(self.decoder.shutdown)

    async def until(self, condition):
        for _ in range(200):
            if condition():
                return
            await asyncio.sleep(.01)
        self.fail('Timed out waiting for manual login window')

    async def test_expired_token_waits_for_manual_login_then_opens_original_visible_page(self):
        self.decoder._token = 'synthetic-expired-token'
        self.decoder._request = AsyncMock(side_effect=rd.DecodeError('expired', 401, True))
        with self.assertRaises(rd.DecodeError):
            await self.decoder.decode('synthetic-code')
        await self.decoder.status()
        self.factory.assert_not_called()
        self.assertEqual(self.decoder.snapshot()['state'], 'idle')
        self.assertEqual(self.decoder.login()['state'], 'login')
        await self.until(lambda: self.decoder._window is self.window)
        self.assertEqual(self.factory.call_args.args[1], rd.LOGIN_URL)
        self.assertFalse(self.factory.call_args.kwargs.get('hidden', False))
        self.assertIsNone(self.factory.call_args.kwargs['js_api'])
        self.assertTrue(self.decoder.snapshot()['window_open'])

    async def test_duplicate_login_focuses_existing_popup_and_closed_popup_can_retry(self):
        self.decoder.login()
        await self.until(lambda: self.decoder._window is self.window)
        self.decoder.login()
        await self.until(lambda: self.window.show.called)
        self.assertEqual(self.factory.call_count, 1)
        self.decoder._on_closed(self.window, self.decoder._revision)
        self.assertFalse(self.decoder.snapshot()['window_open'])
        self.assertEqual(self.decoder.snapshot()['state'], 'idle')
        self.decoder.login()
        await self.until(lambda: self.factory.call_count == 2)
        self.assertEqual(self.factory.call_args.args[1], rd.LOGIN_URL)

    async def test_manual_token_is_validated_before_authentication_succeeds(self):
        self.decoder.login()
        await self.until(lambda: self.decoder._window is self.window)
        self.assertFalse(self.decoder.snapshot()['authenticated'])
        self.window.evaluate_js.return_value = 'synthetic-manual-token'
        await self.until(lambda: self.decoder._candidate is not None)
        self.decoder._request = AsyncMock(return_value={'code': 200})
        self.assertTrue((await self.decoder.status())['authenticated'])
        self.decoder._request.assert_awaited_once_with('/prod-api/getInfo', 'synthetic-manual-token')
        await self.until(lambda: self.window.destroy.called)


if __name__ == '__main__':
    unittest.main()

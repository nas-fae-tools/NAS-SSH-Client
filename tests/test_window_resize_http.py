"""Exercise the real HTTP handler without importing the GUI/application singleton."""
import ast
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock
from aiohttp import web


class ResizeHttpTests(unittest.TestCase):
    def setUp(self):
        source = (Path(__file__).resolve().parents[1] / 'source/main.py').read_text('utf8')
        node = next(n for n in ast.parse(source).body
                    if isinstance(n, ast.AsyncFunctionDef) and n.name == 'api_window_resize_start_http')
        self.chrome = Mock()
        self.chrome.start_resize.return_value = True
        self.scope = {'web':web, '_local_request':Mock(return_value=True), '_NATIVE_CHROME':self.chrome}
        exec(compile(ast.Module(body=[node], type_ignores=[]), '<real resize handler>', 'exec'), self.scope)
        self.request = SimpleNamespace(query={'dir':'nw'})

    def call(self):
        return asyncio.run(self.scope['api_window_resize_start_http'](self.request))

    def test_handoff_returns_queue_result_without_geometry_work(self):
        response = self.call()
        self.assertEqual(response.status,200)
        self.assertEqual(json.loads(response.body),{'ok':True,'data':{'queued':True}})
        self.chrome.start_resize.assert_called_once_with('nw')

    def test_unavailable_native_chrome_allows_compatibility_path(self):
        for chrome in (None,self.chrome):
            self.scope['_NATIVE_CHROME']=chrome
            self.chrome.start_resize.return_value=False
            self.assertFalse(json.loads(self.call().body)['data']['queued'])

    def test_nonlocal_request_cannot_start_native_mouse_capture(self):
        self.scope['_local_request'].return_value=False
        self.assertEqual(self.call().status,403)
        self.chrome.start_resize.assert_not_called()


if __name__ == '__main__':
    unittest.main()

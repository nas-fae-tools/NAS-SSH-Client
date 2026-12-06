"""执行真实启动函数，模拟运行库缺失；不导入 main、不创建客户会话。"""
import ast
import json
import os
from pathlib import Path
import sys
import tempfile
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

MAIN = Path(__file__).resolve().parents[1] / 'source/main.py'


def helpers(platform='win32'):
    names = {'_prepare_window_renderer', '_open_compatible_browser', '_log_renderer_diagnostics'}
    tree = ast.parse(MAIN.read_text(encoding='utf-8-sig'))
    nodes = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name in names]
    assert len(nodes) == len(names)
    namespace = dict(sys=SimpleNamespace(platform=platform), Path=Path, os=os, json=json,
        boot_log=Mock(), webbrowser=SimpleNamespace(open=Mock(return_value=True)),
        webview=SimpleNamespace(windows=[]))
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(MAIN), 'exec'), namespace)
    return namespace


class RendererCompatibilityTests(unittest.TestCase):
    def renderer(self, name):
        module = ModuleType('webview.guilib')
        module.initialize = Mock(return_value=SimpleNamespace(renderer=name))
        return module

    def test_actual_edge_renderer_is_accepted(self):
        env, module = helpers(), self.renderer('edgechromium')
        with patch.dict(sys.modules, {'webview.guilib': module}):
            self.assertEqual(env['_prepare_window_renderer'](), 'edgechromium')
        module.initialize.assert_called_once_with('edgechromium')
        self.assertIn('edgechromium', env['boot_log'].call_args.args[0])

    def test_even_forced_edge_must_reject_silent_mshtml_fallback(self):
        for renderer in ('mshtml', 'cef', None):
            with self.subTest(renderer=renderer):
                env, module = helpers(), self.renderer(renderer)
                with patch.dict(sys.modules, {'webview.guilib': module}), self.assertRaisesRegex(RuntimeError, 'WebView2'):
                    env['_prepare_window_renderer']()
                self.assertEqual(env['webview'].windows, [])

    def test_initialization_error_reaches_existing_fallback(self):
        env, module = helpers(), self.renderer('edgechromium')
        module.initialize.side_effect = OSError('missing runtime')
        with patch.dict(sys.modules, {'webview.guilib': module}), self.assertRaises(OSError):
            env['_prepare_window_renderer']()

    def test_non_windows_keeps_native_backend_selection(self):
        env, module = helpers('linux'), self.renderer('edgechromium')
        with patch.dict(sys.modules, {'webview.guilib': module}):
            self.assertIsNone(env['_prepare_window_renderer']())
        module.initialize.assert_not_called()

    def test_renderer_is_validated_before_creating_a_window(self):
        tree = ast.parse(MAIN.read_text(encoding='utf-8-sig'))
        main = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == 'main')
        calls = [node for node in ast.walk(main) if isinstance(node, ast.Call)]
        prepare = next(node for node in calls if isinstance(node.func, ast.Name) and node.func.id == '_prepare_window_renderer')
        create = next(node for node in calls if isinstance(node.func, ast.Name) and node.func.id == '_create_client_window')
        factory = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == '_create_client_window')
        self.assertTrue(any(isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                            and node.func.attr == 'create_window' and isinstance(node.func.value, ast.Name)
                            and node.func.value.id == 'webview' for node in ast.walk(factory)))
        start = next(node for node in calls if isinstance(node.func, ast.Attribute) and node.func.attr == 'start'
                     and isinstance(node.func.value, ast.Name) and node.func.value.id == 'webview')
        self.assertLess(prepare.lineno, create.lineno)
        self.assertEqual(next(keyword.value.id for keyword in start.keywords if keyword.arg == 'gui'), 'native_renderer')

    def test_fallback_prefers_installed_edge_over_default_ie(self):
        env = helpers()
        with tempfile.TemporaryDirectory() as folder:
            edge = Path(folder) / 'Microsoft/Edge/Application/msedge.exe'
            edge.parent.mkdir(parents=True)
            edge.touch()
            with patch.dict(os.environ, {'ProgramFiles(x86)': folder, 'ProgramFiles': '', 'LOCALAPPDATA': ''}), patch('subprocess.Popen') as spawn:
                self.assertTrue(env['_open_compatible_browser']('http://127.0.0.1:14222/'))
            spawn.assert_called_once_with([str(edge), '--new-window', 'http://127.0.0.1:14222/'])
        env['webbrowser'].open.assert_not_called()

    def test_failed_edge_launch_still_allows_default_browser(self):
        env = helpers()
        with tempfile.TemporaryDirectory() as folder:
            edge = Path(folder) / 'Microsoft/Edge/Application/msedge.exe'
            edge.parent.mkdir(parents=True)
            edge.touch()
            with patch.dict(os.environ, {'ProgramFiles(x86)': folder, 'ProgramFiles': '', 'LOCALAPPDATA': ''}), patch('subprocess.Popen', side_effect=OSError('blocked')):
                self.assertTrue(env['_open_compatible_browser']('http://127.0.0.1:14222/'))
        env['webbrowser'].open.assert_called_once()

    def test_diagnostics_include_environment_and_never_break_loaded_event(self):
        env = helpers()
        evaluate = Mock(return_value={'devicePixelRatio': 1.25, 'colorMix': False})
        env['webview'].windows = [SimpleNamespace(evaluate_js=evaluate)]
        env['_log_renderer_diagnostics']()
        self.assertIn('1.25', env['boot_log'].call_args.args[0])
        evaluate.side_effect = RuntimeError('closed window')
        env['_log_renderer_diagnostics']()
        self.assertIn('诊断不可用', env['boot_log'].call_args.args[0])


if __name__ == '__main__':
    unittest.main()

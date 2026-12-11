"""十一主题专项回归：仅用标准库与真实源码 AST，不导入 main、不启动 GUI/服务。"""
import ast
import asyncio
import copy
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'source'))
MAIN = ROOT / 'source/main.py'
PUBLIC = ROOT / 'source/public'
THEMES = {'light', 'dark', 'carbonfox', 'kanagawa', 'rosepine',
          'edge', 'obsidian', 'porcelain', 'linen', 'mist', 'sage'}
DARK = {'dark', 'carbonfox', 'kanagawa', 'rosepine', 'obsidian'}
LIGHT = {'light', 'edge', 'porcelain', 'linen', 'mist', 'sage'}
MIGRATION = {
    'catppuccin': 'carbonfox', 'dracula': 'carbonfox', 'nord': 'carbonfox',
    'tokyonight': 'carbonfox', 'teal': 'carbonfox',
    'mint': 'porcelain', 'everforest': 'porcelain', 'solarized': 'porcelain',
}
ANSI = {'black', 'red', 'green', 'yellow', 'blue', 'magenta', 'cyan', 'white',
        'brightBlack', 'brightRed', 'brightGreen', 'brightYellow',
        'brightBlue', 'brightMagenta', 'brightCyan', 'brightWhite'}


def tree():
    return ast.parse(MAIN.read_text(encoding='utf-8'), filename=str(MAIN))


def assignment(module, name):
    matches = [node for node in module.body if isinstance(node, ast.Assign)
               and any(isinstance(target, ast.Name) and target.id == name
                       for target in node.targets)]
    if len(matches) != 1:
        raise AssertionError(f'真实赋值必须唯一：{name}，实际 {len(matches)}')
    return matches[0]


def definition(module, name):
    matches = [node for node in module.body
               if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
               and node.name == name]
    if len(matches) != 1:
        raise AssertionError(f'真实定义必须唯一：{name}，实际 {len(matches)}')
    return matches[0]


def execute(nodes, namespace):
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(MAIN), 'exec'), namespace)
    return namespace


def theme_namespace(theme_file):
    module = tree()
    api = definition(module, 'WindowApi')
    method = definition(api, 'set_theme')
    # 只保留真实 set_theme 方法，不执行 WindowApi 中其它方法的装饰器/默认参数。
    isolated_api = ast.ClassDef(name='WindowApi', bases=[], keywords=[],
                               body=[method], decorator_list=[])
    ast.copy_location(isolated_api, api)
    ast.fix_missing_locations(isolated_api)
    nodes = [assignment(module, name) for name in ('_THEME_NAMES', '_THEME_MIGRATION')]
    nodes += [definition(module, name) for name in ('_load_theme', '_save_theme_name')]
    return execute(nodes + [isolated_api], {'json': json, 'THEME_FILE': theme_file})


def js_constant(text, name, kind):
    pattern = rf'\bconst\s+{re.escape(name)}\s*=\s*({kind})\s*;'
    matches = list(re.finditer(pattern, text, re.S))
    if len(matches) != 1:
        raise AssertionError(f'JS 常量必须唯一且完整：{name}')
    literal = matches[0][1]
    # HEAD 的旧调色板含注释；保留字符串内容，只删除字符串外的 JS 注释。
    literal = re.sub(r'"(?:\\.|[^"\\])*"|/\*.*?\*/|//[^\r\n]*',
                     lambda m: m[0] if m[0].startswith('"') else '', literal, flags=re.S)
    # 仅解析本次真实字符串字面量；不 eval JS，也不复制生产主题实现。
    literal = re.sub(r'\b([A-Za-z_$][\w$]*)\s*:', r'"\1":', literal)
    literal = re.sub(r',\s*([}\]])', r'\1', literal)
    return json.loads(literal), matches[0].span()


def css_rules(text):
    text = re.sub(r'/\*.*?\*/', '', text, flags=re.S)
    result = []
    for match in re.finditer(r'([^{}]+)\{([^{}]*)\}', text):
        selector = re.sub(r'\s+', ' ', match[1].strip())
        declarations = {}
        for item in match[2].split(';'):
            if item.strip():
                name, value = item.split(':', 1)
                if name.strip() in declarations:
                    raise AssertionError(f'重复 CSS 声明：{selector} {name}')
                declarations[name.strip()] = re.sub(r'\s+', ' ', value.strip())
        result.append((selector, declarations))
    return result


class ThemeSelect(HTMLParser):
    def __init__(self, text):
        super().__init__()
        self.count = 0
        self.inside = False
        self.options = []
        self.feed(text)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'select':
            self.inside = attrs.get('id') == 'theme-select'
            self.count += int(self.inside)
        if tag == 'option' and self.inside:
            self.options.append(attrs.get('value'))

    def handle_endtag(self, tag):
        if tag == 'select':
            self.inside = False


class ThemePersistenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'config/theme.json'
        self.ns = theme_namespace(self.path)

    def write_config(self, value):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(value), encoding='utf-8')

    def restart(self):
        # 重建函数全局命名空间，确保不是内存缓存伪装重启读取。
        return theme_namespace(self.path)['_load_theme']()

    def test_exact_eleven_names_and_eight_legacy_mappings(self):
        self.assertEqual(self.ns['_THEME_NAMES'], THEMES)
        self.assertEqual(self.ns['_THEME_MIGRATION'], MIGRATION)
        self.assertEqual(len(THEMES), 11)
        self.assertEqual(len(MIGRATION), 8)
        self.assertTrue(THEMES.isdisjoint(MIGRATION))

    def test_all_theme_names_survive_save_and_restart(self):
        for name in sorted(THEMES):
            with self.subTest(theme=name):
                self.ns['WindowApi']().set_theme(name)
                self.assertEqual(json.loads(self.path.read_text(encoding='utf-8')), {'name': name})
                self.assertEqual(self.restart(), name)

    def test_all_eight_existing_configs_migrate_on_read_without_mutating_disk(self):
        for old, new in MIGRATION.items():
            with self.subTest(old=old):
                self.write_config({'name': old})
                before = self.path.read_bytes()
                self.assertEqual(self.restart(), new)
                self.assertEqual(self.path.read_bytes(), before)

    def test_all_eight_old_names_save_as_new_names_and_restart(self):
        for old, new in MIGRATION.items():
            with self.subTest(old=old):
                self.ns['WindowApi']().set_theme(old)
                self.assertEqual(json.loads(self.path.read_text(encoding='utf-8')), {'name': new})
                self.assertEqual(self.restart(), new)

    def test_legacy_bool_configuration_and_api(self):
        for value, expected in ((True, 'dark'), (False, 'light')):
            with self.subTest(dark=value):
                self.write_config({'dark': value})
                self.assertEqual(self.restart(), expected)
                self.ns['WindowApi']().set_theme(value)
                self.assertEqual(json.loads(self.path.read_text(encoding='utf-8')), {'name': expected})
                self.assertEqual(self.restart(), expected)

    def test_name_takes_precedence_over_legacy_bool(self):
        for name in THEMES | MIGRATION.keys():
            with self.subTest(name=name):
                self.write_config({'name': name, 'dark': False})
                self.assertEqual(self.restart(), MIGRATION.get(name, name))

    def test_missing_corrupt_and_wrong_shaped_configs_use_default(self):
        self.assertEqual(self.restart(), 'carbonfox')
        for value in ({}, {'name': None}, {'name': []}, {'name': {}},
                      {'name': 7}, [], [1], None, True, 12, 'dark'):
            with self.subTest(config=value):
                self.write_config(value)
                self.assertEqual(self.restart(), 'carbonfox')
        for raw in ('', '{', '{"name":', '\x00', '\udcff'):
            with self.subTest(raw=repr(raw)):
                self.path.write_bytes(raw.encode('utf-8', errors='surrogatepass'))
                self.assertEqual(self.restart(), 'carbonfox')

    def test_unknown_string_config_uses_dark_without_html_injection(self):
        for value in ('', 'unknown', 'Dark', ' carbonfox ', '__proto__',
                      '<img src=x onerror=alert(1)>', '../../theme'):
            with self.subTest(value=value):
                self.write_config({'name': value, 'dark': False})
                self.assertEqual(self.restart(), 'dark')

    def test_invalid_api_value_does_not_create_config(self):
        self.ns['WindowApi']().set_theme('not-a-theme')
        self.assertFalse(self.path.exists())
        self.assertEqual(self.restart(), 'carbonfox')

    def test_invalid_api_values_preserve_existing_file(self):
        for value in (None, 0, 1, 2.5, [], {}, ['dark'], '', 'Dark',
                      ' carbonfox ', '__proto__', '<script>bad</script>'):
            with self.subTest(value=value):
                self.write_config({'name': 'kanagawa'})
                before = self.path.read_bytes()
                self.ns['WindowApi']().set_theme(value)
                self.assertEqual(self.path.read_bytes(), before)
                self.assertEqual(self.restart(), 'kanagawa')


class FrontendThemeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = (PUBLIC / 'index.html').read_text(encoding='utf-8')
        cls.css = (PUBLIC / 'css/style.css').read_text(encoding='utf-8')
        cls.app = (PUBLIC / 'js/app.js').read_text(encoding='utf-8')
        cls.terminal = (PUBLIC / 'js/terminal.js').read_text(encoding='utf-8')
        cls.palettes, _ = js_constant(cls.terminal, 'TERM_THEMES', r'\{.*?\}')
        cls.rules = css_rules(cls.css)

    def test_dropdown_css_js_backend_and_terminal_have_same_exact_eleven(self):
        parser = ThemeSelect(self.html)
        self.assertEqual(parser.count, 1)
        self.assertEqual(len(parser.options), 11)
        self.assertEqual(set(parser.options), THEMES)
        roots = [selector for selector, _ in self.rules
                 if selector == ':root' or re.fullmatch(r'\[data-theme="[\w-]+"\]', selector)]
        self.assertEqual(len(roots), 11)
        self.assertEqual(set(roots), {':root'} | {f'[data-theme="{t}"]' for t in THEMES - {'light'}})
        self.assertEqual(set(re.findall(r'\[data-theme="([\w-]+)"\]', self.css)), THEMES - {'light'})
        dark, _ = js_constant(self.app, 'DARK_THEMES', r'\[.*?\]')
        light, _ = js_constant(self.app, 'LIGHT_THEMES', r'\[.*?\]')
        self.assertEqual(set(dark), DARK)
        self.assertEqual(set(light), LIGHT)
        self.assertEqual(len(dark) + len(light), 11)
        self.assertTrue(set(dark).isdisjoint(light))
        self.assertEqual(set(self.palettes), THEMES)
        self.assertEqual(ast.literal_eval(assignment(tree(), '_THEME_NAMES').value), THEMES)
        for name in THEMES:
            selector = ':root' if name == 'light' else f'[data-theme="{name}"]'
            declarations = dict(self.rules)[selector]
            self.assertEqual(declarations['color-scheme'], 'dark' if name in DARK else 'light')

    def test_old_definitions_are_absent_except_migration_maps(self):
        legacy, span = js_constant(self.app, 'LEGACY_THEMES', r'\{.*?\}')
        self.assertEqual(legacy, MIGRATION)
        app_without_migration = self.app[:span[0]] + self.app[span[1]:]
        for old in MIGRATION:
            for label, text in (('HTML', self.html), ('CSS', self.css),
                                ('JS', app_without_migration), ('终端', self.terminal)):
                with self.subTest(old=old, source=label):
                    self.assertNotRegex(text, rf'\b{old}\b')
        module = tree()
        migration_node = assignment(module, '_THEME_MIGRATION')
        module.body.remove(migration_node)
        for node in ast.walk(module):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                # 忽略文档字符串，仅禁止残留可执行主题常量/调色板定义。
                if node.value in MIGRATION:
                    self.fail(f'迁移表外残留旧主题常量：{node.value}，行 {node.lineno}')

    def test_custom_terminal_palettes_have_full_ansi_and_match_ui(self):
        for name in THEMES - {'light', 'dark'}:
            with self.subTest(theme=name):
                palette = self.palettes[name]
                self.assertEqual(set(palette), ANSI | {'background', 'foreground', 'cursor',
                                                       'cursorAccent', 'selectionBackground'})
                for color in palette.values():
                    self.assertRegex(color, r'^#[0-9a-fA-F]{6}$')
                variables = dict(self.rules)[f'[data-theme="{name}"]']
                for key, variable in (('background', '--term-bg'), ('foreground', '--term-fg'),
                                      ('cursor', '--primary'), ('selectionBackground', '--sel-bg')):
                    self.assertEqual(palette[key], variables[variable])
        ratio = re.search(r'function termContrastRatio\(\)\s*\{([^{}]*)\}', self.terminal)
        self.assertIsNotNone(ratio)
        names = re.search(r'return\s*(\[[^\]]*\])\.includes\(theme\)\s*\?\s*4\.5\s*:\s*1', ratio[1])
        self.assertIsNotNone(names)
        self.assertEqual(set(json.loads(names[1])), THEMES - {'light', 'dark'})

    def test_light_dark_variables_and_terminal_palettes_match_git_head(self):
        def head(relative):
            # Earlier Windows environment mocks may restore empty GIT_CONFIG*
            # values. This source comparison needs no injected Git settings.
            env = {key: value for key, value in os.environ.items() if not key.startswith('GIT_CONFIG')}
            return subprocess.check_output(['git', '-C', str(ROOT), 'show', f'HEAD:{relative}'],
                                           text=True, encoding='utf-8', timeout=10, env=env)
        baseline = css_rules(head('source/public/css/style.css'))
        for selector in (':root', '[data-theme="dark"]'):
            with self.subTest(selector=selector):
                before = [d for s, d in baseline if s == selector]
                after = [d for s, d in self.rules if s == selector]
                self.assertEqual(len(before), 1)
                self.assertEqual(after, before)
        old, _ = js_constant(head('source/public/js/terminal.js'), 'TERM_THEMES', r'\{.*?\}')
        for name in ('light', 'dark'):
            self.assertEqual(self.palettes[name], old[name])


class PreviewIsolationTests(unittest.TestCase):
    def setUp(self):
        self.module = tree()
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)

    def preview_block(self):
        matches = [node for node in self.module.body if isinstance(node, ast.If)
                   and isinstance(node.test, ast.Name) and node.test.id == 'UI_PREVIEW'
                   and any(isinstance(n, ast.Constant) and n.value == 'WEBVIEW2_USER_DATA_FOLDER'
                           for n in ast.walk(node))]
        self.assertEqual(len(matches), 1)
        return matches[0]

    def namespace(self, preview):
        env = {'APPDATA': str(self.base / 'formal'), 'LOCALAPPDATA': str(self.base / 'local')}
        ns = {'UI_PREVIEW': preview, 'Path': Path, 'os': SimpleNamespace(environ=env), 'json': json}
        nodes = [self.preview_block(), definition(self.module, '_app_data_dir')]
        nodes += [assignment(self.module, name) for name in (
            'SAVED_CONN_FILE', 'THEME_FILE', 'SETTINGS_FILE', '_USED_PORT_FILE',
            'PORT_RANGE', 'APP_MUTEX_NAME')]
        nodes += [definition(self.module, name) for name in ('_load_used_port', '_save_used_port')]
        return execute(nodes, ns)

    def test_formal_flag_remains_false_and_data_paths_are_disjoint(self):
        self.assertIs(ast.literal_eval(assignment(self.module, 'UI_PREVIEW').value), False)
        formal = self.namespace(False)
        preview = self.namespace(True)
        for name in ('SAVED_CONN_FILE', 'THEME_FILE', 'SETTINGS_FILE', '_USED_PORT_FILE'):
            with self.subTest(file=name):
                self.assertNotEqual(formal[name], preview[name])
                self.assertTrue(preview[name].is_relative_to(preview['_preview_base']))
                self.assertFalse(formal[name].is_relative_to(preview['_preview_base']))
        env = preview['os'].environ
        for key in ('APPDATA', 'LOCALAPPDATA', 'WEBVIEW2_USER_DATA_FOLDER'):
            self.assertTrue(Path(env[key]).is_relative_to(preview['_preview_base']))
        self.assertEqual(len({env[key] for key in env}), 3)

    def test_preview_redirection_precedes_transitive_utils_import(self):
        # ssh_core 顶层导入 utils，同样会提前创建日志；只检查 main 的直接 utils 导入不够。
        def imports_utils(path, seen):
            if path in seen:
                return False
            seen.add(path)
            module = ast.parse(path.read_text(encoding='utf-8'))
            for node in module.body:
                names = ([node.module] if isinstance(node, ast.ImportFrom) else
                         [alias.name for alias in node.names] if isinstance(node, ast.Import) else [])
                for name in names:
                    if name == 'utils':
                        return True
                    local = ROOT / 'source' / f'{name}.py'
                    if local.is_file() and imports_utils(local, seen):
                        return True
            return False
        boundary = self.preview_block().lineno
        for node in self.module.body:
            if node.lineno >= boundary:
                continue
            names = ([node.module] if isinstance(node, ast.ImportFrom) else
                     [alias.name for alias in node.names] if isinstance(node, ast.Import) else [])
            for name in names:
                local = ROOT / 'source' / f'{name}.py'
                if local.is_file():
                    self.assertFalse(imports_utils(local, set()),
                                     f'{name} 在预览重定向前通过顶层导入触发 utils 数据目录初始化')

    def test_ports_mutex_and_used_port_storage_are_independent(self):
        formal, preview = self.namespace(False), self.namespace(True)
        self.assertEqual(set(formal['PORT_RANGE']), set(range(14222, 14334)))
        self.assertEqual(set(preview['PORT_RANGE']), set(range(15222, 15334)))
        self.assertTrue(set(formal['PORT_RANGE']).isdisjoint(preview['PORT_RANGE']))
        self.assertEqual(formal['APP_MUTEX_NAME'], 'NAS-SSH-Client-UGREEN')
        self.assertEqual(preview['APP_MUTEX_NAME'], 'NAS-SSH-Client-UGREEN-UI-Preview')
        for ns, port in ((formal, 14222), (preview, 15222)):
            ns['_save_used_port'](port)
            self.assertEqual(ns['_load_used_port'](), port)
        self.assertEqual(self.namespace(False)['_load_used_port'](), 14222)
        self.assertEqual(self.namespace(True)['_load_used_port'](), 15222)
        preview['_save_used_port'](14222)
        self.assertIsNone(preview['_load_used_port']())
        self.assertEqual(formal['_load_used_port'](), 14222)

    def test_preview_settings_disable_automatic_update(self):
        guards = [node for node in self.module.body if isinstance(node, ast.If)
                  and isinstance(node.test, ast.Name) and node.test.id == 'UI_PREVIEW'
                  and any(isinstance(n, ast.Constant) and n.value == 'auto_update_check'
                          for n in ast.walk(node))]
        self.assertEqual(len(guards), 1)
        for preview in (True, False):
            ns = execute(guards, {'UI_PREVIEW': preview, 'SETTINGS': {'auto_update_check': True}})
            self.assertIs(ns['SETTINGS']['auto_update_check'], not preview)
        runtime = ast.parse((ROOT / 'source/update_runtime.py').read_text(encoding='utf-8'))
        auto = definition(definition(runtime, 'UpdateRuntime'), '_auto_check')
        conditions = [n.test for n in ast.walk(auto) if isinstance(n, ast.If)
                      and any(isinstance(value, ast.Constant) and value.value == 'auto_update_check'
                              for value in ast.walk(n.test))]
        self.assertEqual(len(conditions), 1)
        # 精确锁定开关门控，不把启动状态分支也当成网络检查条件；关闭时仍须短路。
        result = eval(compile(ast.Expression(conditions[0]), 'update_runtime.py', 'eval'),
                      {'self': SimpleNamespace(settings={'auto_update_check': False})})
        self.assertFalse(result)

    def test_preview_update_routes_are_guarded_without_starting_server(self):
        guard = copy.deepcopy(definition(self.module, '_preview_update_guard'))
        guard.decorator_list = []
        web = SimpleNamespace(json_response=lambda data, **kwargs: (data, kwargs.get('status', 200)))
        ns = execute([guard], {'UI_PREVIEW': True, 'web': web})
        handler = AsyncMock(return_value='正式处理器')
        status, code = asyncio.run(ns['_preview_update_guard'](
            SimpleNamespace(path='/api/update/status', method='GET'), handler))
        self.assertEqual(code, 200)
        self.assertTrue(status['ok'])
        for flag in ('busy', 'available', 'auto_check_enabled'):
            self.assertIs(status['data'][flag], False)
        for action in ('check', 'download', 'apply', 'cancel'):
            with self.subTest(action=action):
                data, code = asyncio.run(ns['_preview_update_guard'](
                    SimpleNamespace(path=f'/api/update/{action}', method='POST'), handler))
                self.assertEqual(code, 403)
                self.assertFalse(data['ok'])
        handler.assert_not_awaited()
        for preview in (True, False):
            ns['UI_PREVIEW'] = preview
            self.assertEqual(asyncio.run(ns['_preview_update_guard'](
                SimpleNamespace(path='/api/health', method='GET'), handler)), '正式处理器')
        build = definition(self.module, 'build_app')
        calls = [n for n in ast.walk(build) if isinstance(n, ast.Call)
                 and isinstance(n.func, ast.Attribute) and isinstance(n.func.value, ast.Name)
                 and n.func.value.id == 'web' and n.func.attr == 'Application']
        self.assertEqual(len(calls), 1)
        middlewares = [kw.value for kw in calls[0].keywords if kw.arg == 'middlewares']
        self.assertEqual(len(middlewares), 1)
        # v2.22: 中间件链新增页面禁缓存（_no_store_page），始终挂载、不受 UI_PREVIEW 开关影响
        for preview, expected in ((True, ['页面禁缓存中间件', '真实更新隔离中间件']),
                                  (False, ['页面禁缓存中间件'])):
            self.assertEqual(eval(compile(ast.Expression(middlewares[0]), str(MAIN), 'eval'),
                                  {'UI_PREVIEW': preview,
                                   '_no_store_page': '页面禁缓存中间件',
                                   '_preview_update_guard': '真实更新隔离中间件'}), expected)


if __name__ == '__main__':
    unittest.main(verbosity=2)

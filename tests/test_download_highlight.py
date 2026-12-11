"""下载按钮真实源码回归；只用标准库，不启动浏览器、不修改源码。"""
import hashlib
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import unittest


ROOT = Path(__file__).resolve().parents[1]
STYLE = ROOT / 'source/public/css/style.css'
INDEX = ROOT / 'source/public/index.html'
BUTTON = '#update-download'
HOVER = BUTTON + ':hover:not(:disabled)'
ACTIVE = BUTTON + ':active:not(:disabled)'
FOCUS = BUTTON + ':focus-visible'
DISABLED = BUTTON + ':disabled'
SELECTORS = {BUTTON, HOVER, ACTIVE, FOCUS, DISABLED}
LEGACY_THEME_SCOPE = (':is([data-theme="carbonfox"],[data-theme="kanagawa"],'
                   '[data-theme="rosepine"],[data-theme="edge"],'
                   '[data-theme="obsidian"],[data-theme="porcelain"]) ')
NEW_THEME_SCOPE = LEGACY_THEME_SCOPE.replace(']) ', '],[data-theme="linen"],[data-theme="mist"],[data-theme="sage"]) ')
SOFT_THEME_ROOTS = {'[data-theme="linen"]', '[data-theme="mist"]', '[data-theme="sage"]'}
# Component-local tokens must not change the legacy theme defaults.
RECOVERY_TOKEN_SCOPES = {
    '.rc-view', ':is([data-theme=dark],[data-theme=carbonfox],[data-theme=kanagawa],'
    '[data-theme=obsidian],[data-theme=rosepine]) .rc-view',
    '.rc-good', '.rc-active', '.rc-attention', '.rc-error', '.rc-neutral',
}
FEATURE_BUTTON_RULES = {
    '.bt-actions .btn': {'display': 'inline-flex', 'align-items': 'center',
        'justify-content': 'center', 'vertical-align': 'middle'},
    '.bt-actions .btn + .btn': {'margin-left': '5px'},
    '.bt-confirm .btn': {'margin': '6px 8px 0 0'},
    '.rc-actions .btn:disabled': {'opacity': '.5', 'cursor': 'not-allowed'},
    '#body-tool .tool-actions > .btn:not(.ibtn)': {'flex': '1 1 160px', 'white-space': 'normal'},
    '.snap-headbar .btn': {'white-space': 'nowrap', 'flex-shrink': '0'},
    '.snap-headbar .btn.on': {'border-color': 'var(--primary)',
        'background': 'color-mix(in srgb, var(--primary) 16%, var(--panel-solid))'},
    '.btdu-actions .btn': {'display': 'flex', 'align-items': 'center', 'justify-content': 'center',
        'gap': '8px', 'width': '100%', 'min-height': '40px', 'font-size': '13px', 'font-weight': '500'},
    '.btdu-actions .btn:disabled, #btdu-mount:disabled': {'cursor': 'not-allowed', 'opacity': '.55'},
    '.btdu-actions .btn:not(:disabled):hover': {'filter': 'brightness(1.08)'},
    '#body-tool.btdu-view :is(.tool-back, #btdu-mount, .btdu-actions .btn):focus-visible': {
        'outline': '2px solid var(--focus-accent, var(--primary))', 'outline-offset': '3px'},
}


def legacy_theme_selector(selector):
    return selector.replace(NEW_THEME_SCOPE.strip(), LEGACY_THEME_SCOPE.strip())

# 已审查的新主题规则仅在 :not 中提及下载按钮，必须逐条锁定而非忽略主题覆盖。
THEME_EXCLUSIONS = {
    NEW_THEME_SCOPE + '.btn-primary:not(:where(.btn-danger, #update-download))':
        {'color': 'var(--on-primary)'},
    NEW_THEME_SCOPE + '.btn-primary:hover:not(:where(.btn-danger, #update-download))':
        {'background': 'var(--primary-d)', 'border-color': 'var(--primary-d)'},
    NEW_THEME_SCOPE + '.btn:hover:not(:where(.btn-primary, .btn-danger, .btn-warn, .sp-cancel, #update-download))':
        {'background': 'var(--hover)', 'border-color': 'var(--primary)'},
    NEW_THEME_SCOPE + ':focus-visible:not(#update-download)':
        {'outline': '2px solid var(--primary)', 'outline-offset': '2px'},
}
FONT_OVERRIDES = {
    'button, input, select, textarea': {'font-family': 'inherit'},
}
FOCUS_SCOPE = re.compile(r'\.focus-workspace(?![\w-])')
DOWNLOAD_EXCLUSION = ':not(:where(#update-download))'


def is_focus_rule(selector):
    return FOCUS_SCOPE.search(selector) is not None


def selector_parts(selector, *, compounds=False):
    """Split only outside CSS functions/attributes and quoted attribute values."""
    result, start, depth, quote, escaped = [], 0, 0, None, False
    for index, char in enumerate(selector):
        if escaped:
            escaped = False
            continue
        if char == '\\':
            escaped = True
            continue
        if quote:
            if char == quote:
                quote = None
            continue
        if char in ('"', "'"):
            quote = char
        elif char in '([':
            depth += 1
        elif char in ')]':
            depth -= 1
        elif depth == 0 and (char == ',' or compounds and (char.isspace() or char in '>+~')):
            if selector[start:index].strip():
                result.append(selector[start:index].strip())
            start = index + 1
    if selector[start:].strip():
        result.append(selector[start:].strip())
    return result


def validate_focus_rule(selector, declarations):
    """Keep new workspace rules inside their root and away from update controls."""
    for branch in selector_parts(selector):
        anchor = re.match(r'^(?:body)?\.focus-workspace(?=[.\s:#\[>+~]|$)', branch)
        if anchor is None:
            raise ValueError(f'Focus rule lacks an explicit root scope: {branch}')
        # The root may have a modifier class, but may not style its siblings.
        root = selector_parts(branch, compounds=True)[0]
        remainder = branch[len(root):].lstrip()
        if remainder.startswith(('+', '~')):
            raise ValueError(f'Focus rule escapes through a root sibling: {branch}')
        compounds = selector_parts(branch, compounds=True)
        subject = compounds[-1]
        # The existing HTML contract above locks the download classes to btn
        # and btn-sm; unrelated btn-icon/btn-primary classes cannot match it.
        button_target = re.search(r'(?<![\w-])(?:button(?![\w-])|\.btn(?:-sm)?(?![\w-]))', subject)
        # Descendant-specific rules are checked against the actual download DOM
        # in browser regression. This stdlib guard independently locks broad
        # controls, including stateful :is() targets, against accidental reuse.
        if (len(compounds) == 2 and (button_target or subject == '*')) or BUTTON in subject:
            exclusions = [match.start() for match in re.finditer(re.escape(DOWNLOAD_EXCLUSION), subject)]
            # Excluding the root or one :is() alternative does not protect the
            # actual subject. Require the exclusion at its own top level.
            if not any(subject[:index].count('(') == subject[:index].count(')')
                       and subject[:index].count('[') == subject[:index].count(']')
                       for index in exclusions):
                raise ValueError(f'Focus button target must exclude the download button: {branch}')
    forbidden = [name for name in declarations if name.startswith('--') and not name.startswith('--focus-')]
    if forbidden:
        raise ValueError(f'Focus rule must not redefine theme variables: {forbidden}')


def is_download_rule(selector):
    return BUTTON in selector and selector not in THEME_EXCLUSIONS and not is_focus_rule(selector)


def parse_rules(css):
    """按完整选择器与声明解析叶子规则，不在源码中搜索颜色碰巧出现。"""
    rules = []
    for match in re.finditer(r'([^{}]+)\{([^{}]*)\}', css):
        selector = re.sub(r'\s+', ' ', match[1].strip())
        declarations = {}
        for item in match[2].split(';'):
            if not item.strip():
                continue
            name, value = item.split(':', 1)
            declarations[name.strip().lower()] = re.sub(
                r'\s+', ' ', value.strip()).lower()
        rules.append((selector, declarations))
    return rules


def digest(value):
    normalized = json.dumps(value, sort_keys=True, separators=(',', ':'),
                            ensure_ascii=True).encode('ascii')
    return hashlib.sha256(normalized).hexdigest()


def luminance(hex_color):
    if not re.fullmatch(r'#[0-9a-fA-F]{6}', hex_color):
        raise ValueError('对比度计算必须使用六位十六进制实色')
    channels = [int(hex_color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
              for c in channels]
    return sum(c * weight for c, weight in zip(linear, (0.2126, 0.7152, 0.0722)))


def contrast(foreground, background):
    light, dark = sorted((luminance(foreground), luminance(background)), reverse=True)
    return (light + 0.05) / (dark + 0.05)


class PageParser(HTMLParser):
    def __init__(self, text):
        super().__init__()
        self.elements = []
        self.feed(text)

    def handle_starttag(self, tag, attrs):
        self.elements.append((tag, dict(attrs)))


class DownloadHighlightTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.css = re.sub(r'/\*.*?\*/', '', STYLE.read_text(encoding='utf-8'), flags=re.S)
        cls.page = PageParser(INDEX.read_text(encoding='utf-8'))
        # 明确隔离强制颜色媒体块，不能误把系统色当作普通状态覆盖。
        pattern = (r'@media\s*\(\s*forced-colors\s*:\s*active\s*\)\s*'
                   r'\{(?P<body>(?:[^{}]|\{[^{}]*\})*)\}')
        cls.media = list(re.finditer(pattern, cls.css, re.I))
        cls.forced = [rule for match in cls.media for rule in parse_rules(match['body'])]
        cls.normal = parse_rules(re.sub(pattern, '', cls.css, flags=re.I))
        cls.all_rules = parse_rules(cls.css)
        cls.legacy_rules = [rule for rule in cls.all_rules if not is_focus_rule(rule[0])]

    def rule(self, selector, forced=False, exact=False):
        rules = self.forced if forced else self.normal
        matches = [declarations for selectors, declarations in rules
                   if (selectors == selector if exact else
                       selector in [part.strip() for part in selectors.split(',')])]
        self.assertEqual(len(matches), 1, f'必须有唯一完整选择器：{selector}')
        return matches[0]

    def assert_contrast(self, selector):
        # hover/active 继承普通状态的白字；不比较按钮与各主题其它底色。
        declarations = dict(self.rule(BUTTON))
        if selector != BUTTON:
            declarations.update(self.rule(selector))
        ratio = contrast(declarations['color'], declarations['background'])
        self.assertGreaterEqual(ratio, 4.5, f'{selector} 文字对比度 {ratio:.6f}:1')

    def test_page_uses_real_stylesheet_and_unique_button(self):
        links = [attrs for tag, attrs in self.page.elements if tag == 'link']
        self.assertTrue(any(attrs.get('rel') == 'stylesheet' and
                            attrs.get('href') == '/static/css/style.css' for attrs in links))
        buttons = [(tag, attrs) for tag, attrs in self.page.elements
                   if attrs.get('id') == 'update-download']
        self.assertEqual(len(buttons), 1)
        tag, attrs = buttons[0]
        self.assertEqual(tag, 'button')
        self.assertEqual(attrs.get('type'), 'button')
        self.assertEqual(set(attrs.get('class', '').split()), {'btn', 'btn-sm'})
        self.assertNotIn('style', attrs)

    def test_button_keeps_initial_hidden_attribute(self):
        buttons = [attrs for tag, attrs in self.page.elements
                   if tag == 'button' and attrs.get('id') == 'update-download']
        self.assertEqual(len(buttons), 1)
        self.assertIn('hidden', buttons[0])

    def test_normal_blue_and_white(self):
        self.assertEqual(self.rule(BUTTON), {
            'background': '#2563eb', 'border-color': '#2563eb',
            'color': '#ffffff', 'font-weight': '600'})

    def test_hover_blue_excludes_disabled(self):
        self.assertEqual(self.rule(HOVER), {
            'background': '#1d4ed8', 'border-color': '#1d4ed8'})

    def test_active_blue_excludes_disabled(self):
        self.assertEqual(self.rule(ACTIVE), {
            'background': '#1e40af', 'border-color': '#1e40af'})

    def test_keyboard_focus_outline(self):
        self.assertEqual(self.rule(FOCUS), {
            'outline': '3px solid #93c5fd', 'outline-offset': '3px'})

    def test_disabled_gray_white_and_cursor(self):
        self.assertEqual(self.rule(DISABLED), {
            'background': '#64748b', 'border-color': '#64748b',
            'color': '#ffffff', 'cursor': 'not-allowed'})

    def test_all_download_selectors_are_id_scoped(self):
        for rules in (self.normal, self.forced):
            found = set()
            for selectors, declarations in rules:
                if not is_download_rule(selectors):
                    continue
                parts = {part.strip() for part in selectors.split(',')}
                self.assertTrue(parts <= SELECTORS, f'不能扩散到其它按钮：{selectors}')
                found.update(parts)
                self.assertFalse(any(name.startswith('--') for name in declarations))
                self.assertNotIn('forced-color-adjust', declarations)
                self.assertNotIn('!important', ' '.join(declarations.values()))
            self.assertEqual(found, SELECTORS)

    def test_highlight_does_not_force_display_or_visibility(self):
        for selectors, declarations in self.normal + self.forced:
            if is_download_rule(selectors):
                for name in ('display', 'visibility', 'content-visibility', 'opacity'):
                    self.assertNotIn(name, declarations, f'{selectors} 不得覆盖隐藏机制')
        for selector in ('.btn', '.btn-sm', 'button', '.topbar .btn'):
            matches = [(selectors, declarations)
                       for selectors, declarations in self.normal + self.forced
                       if selector in [part.strip() for part in selectors.split(',')]]
            self.assertTrue(matches, f'必须检查通用按钮规则：{selector}')
            merged = {}
            for selectors, declarations in matches:
                # 先逐条检查再合并，禁止后面的安全值掩盖前面的隐藏机制覆盖。
                for name in ('display', 'visibility', 'content-visibility', 'opacity'):
                    self.assertNotIn(name, declarations, f'{selectors} 不得覆盖隐藏机制')
                merged.update(declarations)
            if selector in ('.btn', '.btn-sm'):
                # 仅合并这些同优先级的类选择器，按源码顺序应用字体覆盖。
                expected = dict(self.rule(selector, exact=True))
                if selector == '.btn':
                    expected['font-size'] = '13px'
                self.assertEqual(merged, expected)
            for name in ('display', 'visibility', 'content-visibility', 'opacity'):
                self.assertNotIn(name, merged, f'{selector} 合并后不得覆盖隐藏机制')

    def test_forced_colors_normal_uses_system_highlight(self):
        self.assertEqual(len(self.media), 1)
        self.assertEqual(self.rule(BUTTON, forced=True), {
            'background': 'highlight', 'border-color': 'highlight', 'color': 'highlighttext'})

    def test_forced_colors_interaction_uses_system_highlight(self):
        for selector in (HOVER, ACTIVE):
            with self.subTest(selector=selector):
                self.assertEqual(self.rule(selector, forced=True), {
                    'background': 'highlight', 'border-color': 'highlight',
                    'color': 'highlighttext'})

    def test_forced_colors_focus_keeps_outline_geometry(self):
        self.assertEqual(self.rule(FOCUS, forced=True), {'outline-color': 'highlight'})
        self.assertEqual(self.rule(FOCUS)['outline-offset'], '3px')
        self.assertEqual(self.rule(FOCUS)['outline'], '3px solid #93c5fd')

    def test_forced_colors_disabled_uses_system_disabled_palette(self):
        # 系统色随用户高对比配色变化，不伪造固定 RGB 或数值对比度。
        self.assertEqual(self.rule(DISABLED, forced=True), {
            'background': 'buttonface', 'border-color': 'graytext', 'color': 'graytext'})

    def test_normal_text_contrast_wcag_aa(self):
        self.assert_contrast(BUTTON)

    def test_hover_text_contrast_wcag_aa(self):
        self.assert_contrast(HOVER)

    def test_active_text_contrast_wcag_aa(self):
        self.assert_contrast(ACTIVE)

    def test_focus_text_contrast_wcag_aa(self):
        self.assert_contrast(FOCUS)

    def test_disabled_text_contrast_meets_requested_threshold(self):
        # 禁用控件通常豁免 WCAG 文字要求，这里仍按本次需求验证 4.5。
        self.assert_contrast(DISABLED)

    def test_numeric_wcag_formula_reference_values(self):
        self.assertAlmostEqual(luminance('#000000'), 0.0)
        self.assertAlmostEqual(luminance('#ffffff'), 1.0)
        self.assertAlmostEqual(contrast('#000000', '#ffffff'), 21.0)
        self.assertAlmostEqual(contrast('#2563eb', '#2563eb'), 1.0)
        self.assertAlmostEqual(luminance('#0a0a0a'), (10 / 255) / 12.92)
        self.assertAlmostEqual(luminance('#0b0b0b'), ((11 / 255 + 0.055) / 1.055) ** 2.4)

    def test_reviewed_theme_rules_explicitly_exclude_download_button(self):
        for selector, expected in THEME_EXCLUSIONS.items():
            with self.subTest(selector=selector):
                matches = [declarations for selectors, declarations in self.normal
                           if selectors == selector]
                self.assertEqual(matches, [expected])
        self.assertFalse(any(selector in THEME_EXCLUSIONS
                             for selector, _ in self.forced))

    def test_reviewed_eight_theme_variable_snapshot(self):
        # 八个根规则、旧 WebView2 的语义状态实色回退及支持混色时的增强块。
        # dark/light 与 git HEAD 的逐项比较由 test_ui_themes 单独锁定。
        # New soft palettes have separate contrast/persistence tests. Preserve the
        # reviewed eight-theme digest after removing only the three new scopes.
        component_tokens = [(selector, name) for selector, declarations in self.legacy_rules
                            if selector in RECOVERY_TOKEN_SCOPES for name in declarations if name.startswith('--')]
        self.assertEqual({selector for selector, _ in component_tokens}, RECOVERY_TOKEN_SCOPES)
        self.assertTrue(all(name.startswith('--rc-') for _, name in component_tokens))
        themes = [(legacy_theme_selector(selector), {name: value for name, value in declarations.items()
                              if name.startswith('--')})
                  for selector, declarations in self.legacy_rules
                  if any(name.startswith('--') for name in declarations) and selector not in SOFT_THEME_ROOTS | RECOVERY_TOKEN_SCOPES]
        self.assertEqual(len(themes), 10)
        self.assertEqual(digest(themes),
                         '6e5a500055a3c3b0e2de23fc2e33f3856ad1aa8f3568c70a16700fad9c9a90ba')

    def test_reviewed_other_button_rule_snapshot(self):
        # v2.16 保留字体继承，移除统一 14px 覆盖，顶栏回到 13px。
        # 下载按钮普通/交互/禁用/强制颜色的精确声明与对比度断言保持不变。
        for selector, expected in FONT_OVERRIDES.items():
            with self.subTest(selector=selector):
                self.assertEqual(self.rule(selector, exact=True), expected)
                self.assertFalse(any(selectors == selector
                                     for selectors, _ in self.forced))
        self.assertEqual(self.rule('.topbar .btn', exact=True), {
            'white-space': 'nowrap', 'padding': '6px 9px', 'font-size': '13px'})
        # Customer-copy toast adds its own click target without changing existing buttons.
        self.assertEqual(self.rule('.toast .t-actions .btn', exact=True), {'min-height': '32px'})
        for selector, expected in FEATURE_BUTTON_RULES.items():
            self.assertEqual(self.rule(selector, exact=True), expected)
        buttons = [(legacy_theme_selector(selector), declarations) for selector, declarations in self.legacy_rules
                   if ('btn' in selector or 'button' in selector) and selector != '.toast .t-actions .btn'
                   and selector not in FEATURE_BUTTON_RULES]
        # Native caption controls add eight scoped interaction/icon rules.
        # Verified the remaining button/theme declarations against the prior snapshot.
        self.assertEqual(len(buttons), 47)
        self.assertEqual(digest(buttons),
                         '700aff26a76b74a8db201c8bac5d50292a4a5f434839867abdea291d2669c7d4')


class FocusWorkspaceCssBoundaryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        css = re.sub(r'/\*.*?\*/', '', STYLE.read_text(encoding='utf-8'), flags=re.S)
        cls.rules = parse_rules(css)
        cls.focus_rules = [rule for rule in cls.rules if is_focus_rule(rule[0])]

    def test_new_rules_have_a_root_scope_download_exclusion_and_private_variables(self):
        self.assertTrue(self.focus_rules, 'Workspace UI must provide its scoped styles')
        for selector, declarations in self.focus_rules:
            with self.subTest(selector=selector):
                validate_focus_rule(selector, declarations)

    def test_new_variables_do_not_shadow_any_existing_theme_variable(self):
        legacy_variables = {name for selector, declarations in self.rules if not is_focus_rule(selector)
                            for name in declarations if name.startswith('--')}
        for selector, declarations in self.focus_rules:
            with self.subTest(selector=selector):
                self.assertFalse(set(declarations) & legacy_variables)

    def test_scope_guard_rejects_global_sibling_and_misplaced_exclusions(self):
        for selector in (
            '.focus-workspace .btn',
            '.focus-workspace .btn' + DOWNLOAD_EXCLUSION + ', .btn',
            '.focus-workspace + .btn' + DOWNLOAD_EXCLUSION,
            '.focus-workspace ~ .btn' + DOWNLOAD_EXCLUSION,
            '.focus-workspace-sibling .btn' + DOWNLOAD_EXCLUSION,
            '.focus-workspace' + DOWNLOAD_EXCLUSION + ' .btn',
            '.focus-workspace :is(.btn' + DOWNLOAD_EXCLUSION + ', button)',
        ):
            with self.subTest(selector=selector), self.assertRaises(ValueError):
                validate_focus_rule(selector, {'font-size': '12px'})
        with self.assertRaisesRegex(ValueError, 'theme variables'):
            validate_focus_rule('body.focus-workspace', {'--primary': '#000000'})

    def test_scoped_function_commas_and_subject_exclusion_are_accepted(self):
        for selector in (
            '.focus-workspace :is(.saved-item, .session-item)',
            '.focus-workspace :is(.btn, button)' + DOWNLOAD_EXCLUSION + ':focus-visible',
            '.focus-workspace .btn' + DOWNLOAD_EXCLUSION + ':hover',
            '.focus-workspace .btn-icon svg',
            'body.focus-workspace',
        ):
            with self.subTest(selector=selector):
                validate_focus_rule(selector, {'--focus-accent': 'var(--ok)'})


if __name__ == '__main__':
    unittest.main(verbosity=2)

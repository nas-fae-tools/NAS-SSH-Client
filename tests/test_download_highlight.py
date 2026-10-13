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

    def rule(self, selector, forced=False):
        rules = self.forced if forced else self.normal
        matches = [declarations for selectors, declarations in rules
                   if selector in [part.strip() for part in selectors.split(',')]]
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
                if BUTTON not in selectors:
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
            if BUTTON in selectors:
                for name in ('display', 'visibility', 'content-visibility', 'opacity'):
                    self.assertNotIn(name, declarations, f'{selectors} 不得覆盖隐藏机制')
        self.assertNotIn('display', self.rule('.btn'))
        self.assertNotIn('display', self.rule('.btn-sm'))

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

    def test_existing_theme_variables_unchanged(self):
        # 基线取自新增高亮前 git HEAD 的真实 CSS，运行时不依赖 git 或当前 HEAD。
        themes = [(selector, {name: value for name, value in declarations.items()
                              if name.startswith('--')})
                  for selector, declarations in self.all_rules
                  if any(name.startswith('--') for name in declarations)]
        self.assertEqual(len(themes), 10)
        self.assertEqual(digest(themes),
                         '57ce33b8c87f386d0ecea445b9c468fadbd10285d70a529a787fe3db2e6f9288')

    def test_existing_other_button_rules_unchanged(self):
        buttons = [(selector, declarations) for selector, declarations in self.all_rules
                   if 'btn' in selector or 'button' in selector]
        self.assertEqual(len(buttons), 31)
        self.assertEqual(digest(buttons),
                         '939f7c15773195f3478206c0c693ecca68c27e79be325c46bf19773e08edf883')


if __name__ == '__main__':
    unittest.main(verbosity=2)

"""通知工作流隔离回归：只拦截HTTP载荷，不向真实钉钉发送测试消息。"""
import contextlib
import copy
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / '.github/workflows/dingtalk-notify.yml'


def workflow_code():
    text = WORKFLOW.read_text(encoding='utf-8')
    body = text.split("          python3 - <<'PY'\n", 1)[1].rsplit('          PY', 1)[0]
    return '\n'.join(line[10:] if line.startswith('          ') else line for line in body.splitlines())


def render(event, name='push', response=None, webhook='https://example.invalid/test'):
    captured = []
    env = {'GITHUB_EVENT_NAME': name, 'GITHUB_REPOSITORY': 'nas-fae-tools/ugreen-nas-ssh-client',
           'GITHUB_ACTOR': 'AKA-wqt', 'GITHUB_REF': 'refs/heads/dev', 'WEBHOOK': webhook}
    def send(request, timeout):
        captured.append(request)
        return io.BytesIO(json.dumps(response if response is not None else {'errcode': 0}).encode())
    with tempfile.TemporaryDirectory(prefix='notify-test-') as directory:
        path = Path(directory) / 'event.json'
        path.write_text(json.dumps(event), encoding='utf-8')
        env['GITHUB_EVENT_PATH'] = str(path)
        with mock.patch.dict(os.environ, env), mock.patch('urllib.request.urlopen', send), contextlib.redirect_stdout(io.StringIO()):
            exec(compile(workflow_code(), str(WORKFLOW), 'exec'), {})
    return json.loads(captured[0].data), captured[0]


PUSH = {'ref': 'refs/heads/dev', 'compare': 'https://github.com/nas-fae-tools/ugreen-nas-ssh-client/compare/a...b',
        'commits': [{'id': '34524f9d02c52f6', 'message': 'v2.10: 新增局域网签名在线更新\n详细说明'}]}
PR = {'action': 'opened', 'pull_request': {'number': 12, 'title': '新增更新功能', 'draft': False,
      'user': {'login': 'author'}, 'head': {'ref': 'feat/update'}, 'base': {'ref': 'dev'},
      'html_url': 'https://github.com/nas-fae-tools/ugreen-nas-ssh-client/pull/12', 'merged': False}}


class NotifyTests(unittest.TestCase):
    def test_push_real_paragraphs(self):
        payload, request = render(PUSH)
        text = payload['markdown']['text']
        self.assertIn('### GitHub · 代码已推送\n\n**项目：**', text)
        self.assertIn('\n\n**分支：** dev\n\n', text)
        self.assertNotIn('\\n', text)
        self.assertIn('- 34524f9 · v2.10:', text)
        self.assertNotIn('详细说明', text)
        self.assertEqual(request.get_method(), 'POST')
        self.assertEqual(payload['msgtype'], 'markdown')

    def test_pr_states_and_full_branch(self):
        for action, merged, draft, expected in [('opened', False, False, '待审查'),
                ('opened', False, True, '草稿'), ('closed', True, False, '已合并'),
                ('closed', False, False, '已关闭（未合并）')]:
            event = copy.deepcopy(PR)
            event['action'] = action
            event['pull_request'].update(merged=merged, draft=draft, merged_by={'login': 'reviewer'})
            text = render(event, 'pull_request')[0]['markdown']['text']
            self.assertIn(expected, text)
            self.assertIn('feat/update → dev', text)
            if merged:
                self.assertIn('**操作人：** reviewer', text)

    def test_special_text_not_shell_or_markdown(self):
        event = copy.deepcopy(PUSH)
        event['commits'][0]['message'] = '"$(touch /tmp/injected)" [点我](https://evil.invalid)\\n'
        text = render(event)[0]['markdown']['text']
        self.assertIn('\\[点我\\]', text)
        self.assertIn('\\(https://evil.invalid\\)', text)
        self.assertIn('$(touch /tmp/injected)', text.replace('\\', ''))
        self.assertIn('\\\\n', text)

    def test_commits_limit_and_empty(self):
        event = copy.deepcopy(PUSH)
        event['commits'] *= 7
        text = render(event)[0]['markdown']['text']
        self.assertEqual(text.count('- 34524f9'), 5)
        self.assertIn('其余 2 个', text)
        event['commits'] = []
        self.assertIn('未包含提交明细', render(event)[0]['markdown']['text'])
        event['commits'] = [{'id': 'abcdefg', 'message': '\n'}]
        self.assertIn('无提交说明', render(event)[0]['markdown']['text'])

    def test_invalid_link_refused(self):
        event = copy.deepcopy(PUSH)
        for url in ['http://github.com/x', 'https://github.com.evil.invalid/x', 'https://user@github.com/x']:
            event['compare'] = url
            with self.assertRaises(ValueError):
                render(event)

    def test_api_error_is_failure(self):
        with self.assertRaisesRegex(RuntimeError, '错误码：310000'):
            render(PUSH, response={'errcode': 310000})

    def test_missing_webhook_and_unsupported_event(self):
        with self.assertRaisesRegex(ValueError, 'Webhook'):
            render(PUSH, webhook='')
        with self.assertRaisesRegex(ValueError, '不支持'):
            render(PUSH, name='release')

    def test_root_copy_matches_and_no_event_shell_interpolation(self):
        actual = WORKFLOW.read_bytes()
        self.assertEqual(actual, (ROOT / 'dingtalk-notify.yml').read_bytes())
        self.assertNotIn(b'${{ github.event.', actual)
        self.assertIn(b'contents: read', actual)


if __name__ == '__main__':
    unittest.main()

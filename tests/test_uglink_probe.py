"""UGLink探针隔离测试，不联网、不读取NAS或发布凭据。"""
import io
import json
from pathlib import Path
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'extracted'))
import probe_uglink_updates as probe


class Response(io.BytesIO):
    def __init__(self, data=b'', code=200, headers=None):
        super().__init__(data)
        self.code = code
        self.headers = headers or {}


class Opener:
    def __init__(self, responses):
        self.responses = responses
        self.requests = []

    def open(self, req, timeout):
        self.requests.append((req, timeout))
        return self.responses.pop(0)


def lookup(node='cn73', **changes):
    value = {'code': 200, 'data': {'alias': probe.ALIAS, 'relayDomain': node + '.ug.link'}}
    value['data'].update(changes)
    return json.dumps(value).encode()


class ProbeTests(unittest.TestCase):
    def test_dynamic_node_changes(self):
        for node in ['cn73', 'cn44']:
            data = probe.resolve_data(json.loads(lookup(node)))
            self.assertEqual(data['base_url'], f'https://app-8788-kfnas-8800p.{node}.ugdocker.link/ssh-client/')

    def test_alias_and_domain_boundary(self):
        for changes in [{'alias': 'other-device'}, {'relayDomain': 'cn73.ug.link.evil.invalid'},
                        {'relayDomain': 'cn73.ugdocker.link'}, {'relayDomain': 'cn0.ug.link'},
                        {'relayDomain': 'https://cn73.ug.link'}, {'relayDomain': 'cn73.ug.link/path'},
                        {'relayDomain': None}]:
            with self.subTest(changes=changes), self.assertRaises(probe.ProbeError):
                probe.resolve_data(json.loads(lookup(**changes)))

    def test_login_barrier_no_follow_no_credentials(self):
        op = Opener([Response(lookup()), Response(code=302, headers={
            'Location': 'http://kfnas-8800p.cn73.ug.link/desktop/#/login/account', 'Content-Type': 'text/html'})])
        result = probe.run_probe(op)
        self.assertEqual(result['status'], 'authentication_required')
        self.assertFalse(result['anonymous_updates_available'])
        self.assertEqual(len(op.requests), 2)
        self.assertEqual(op.requests[0][0].get_method(), 'POST')
        self.assertEqual(json.loads(op.requests[0][0].data), {'alias': probe.ALIAS})
        self.assertEqual(op.requests[1][0].get_method(), 'GET')
        for req, timeout in op.requests:
            self.assertNotIn('Authorization', req.headers)
            self.assertNotIn('Cookie', req.headers)
            self.assertEqual(timeout, 10)

    def test_untrusted_login_redirect(self):
        for location in ['https://evil.invalid/login', 'https://user@kfnas-8800p.cn73.ug.link/desktop/#/login',
                         'https://kfnas-8800p.cn44.ug.link/desktop/#/login', 'https://kfnas-8800p.cn73.ug.link/other/#/login']:
            op = Opener([Response(lookup()), Response(code=302, headers={'Location': location})])
            self.assertEqual(probe.run_probe(op)['status'], 'untrusted_redirect')
            self.assertEqual(len(op.requests), 2)

    def test_json_size_duplicates_and_html_refused(self):
        for value in [b'x' * (probe.LIMIT + 1), b'<html>login</html>', b'{"code":200,"code":200}']:
            with self.subTest(value=value[:30]), self.assertRaises(probe.ProbeError):
                probe.read_json(value)

    def test_missing_signature_never_valid(self):
        op = Opener([Response(lookup()), Response(b'{"version":"2.11"}')])
        with self.assertRaises(ValueError):
            probe.run_probe(op)
        self.assertEqual(len(op.requests), 2)

    def test_verified_manifest_only_head_not_upload(self):
        manifest = {'version': '2.11', 'package': '2.11/ugreen-NAS-SSH-Client-v2.11.exe'}
        op = Opener([Response(lookup()), Response(b'{}'), Response(code=200)])
        with mock.patch.object(probe.updater, 'verify_manifest', return_value=manifest) as verify:
            result = probe.run_probe(op)
        verify.assert_called_once_with({})
        self.assertEqual(result['status'], 'manifest_verified')
        self.assertFalse(result['full_package_download_verified'])
        self.assertFalse(result['upload_attempted'])
        self.assertEqual(op.requests[2][0].get_method(), 'HEAD')

    def test_redirect_handler_never_follows(self):
        self.assertIsNone(probe.NoRedirect().redirect_request(None, None, 302, '', {}, 'https://evil.invalid'))

    def test_lookup_error(self):
        with self.assertRaises(probe.ProbeError):
            probe.run_probe(Opener([Response(code=503)]))
        with self.assertRaises(probe.ProbeError):
            probe.resolve_data({'code': 401})


if __name__ == '__main__':
    unittest.main()

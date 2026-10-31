"""Execute production credential/persistence handlers with isolated SSH and storage."""
import ast
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock

MAIN = Path(__file__).resolve().parents[1] / 'source/main.py'


def handlers():
    names = {'_normalize_conn_credentials', '_encrypt_conn', '_decrypt_conn',
             'api_saved_save', 'api_saved_replace', 'api_session_create', 'api_session_edit_info'}
    tree = ast.parse(MAIN.read_text(encoding='utf-8-sig'))
    nodes = [node for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
             and node.name in names]
    assert len(nodes) == len(names)
    env = dict(web=SimpleNamespace(Request=object, Response=object),
               _SECRET_FIELDS=('password', 'privateKey', 'passphrase'),
               encrypt_secret=lambda value: 'encrypted:' + value,
               decrypt_secret=lambda value: value.removeprefix('encrypted:'),
               json_ok=lambda data: {'ok': True, 'data': data},
               json_err=lambda message, **kwargs: {'ok': False, 'message': message},
               load_saved_conns=Mock(return_value=[]), save_saved_conns=Mock(),
               boot_log=Mock(), _sftp_auto_setting=lambda: True)
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(MAIN), 'exec'), env)
    return env


def request(body):
    return SimpleNamespace(json=AsyncMock(return_value=body), match_info={'sid': 'fixture'})


class CredentialNormalizationTests(unittest.TestCase):
    def setUp(self):
        self.env = handlers()

    def test_only_edges_are_trimmed_and_input_is_not_mutated(self):
        record = {'username': ' \tfirst last\u3000', 'password': '\n a  b\tc \r\n'}
        self.assertEqual(self.env['_normalize_conn_credentials'](record),
                         {'username': 'first last', 'password': 'a  b\tc'})
        self.assertEqual(record['password'], '\n a  b\tc \r\n')

    def test_missing_none_and_empty_credentials_keep_their_shape(self):
        for record in ({}, {'password': None}, {'password': ''}, None):
            self.assertEqual(self.env['_normalize_conn_credentials'](record), record)

    def test_legacy_private_key_and_passphrase_are_preserved_exactly(self):
        record = {'username': ' root ', 'password': ' secret ',
                  'privateKey': '\nfixture-key\n', 'passphrase': ' key  phrase '}
        encrypted = self.env['_encrypt_conn'](record)
        self.assertEqual(encrypted['password'], 'encrypted:secret')
        restored = self.env['_decrypt_conn'](encrypted)
        self.assertEqual(restored['privateKey'], record['privateKey'])
        self.assertEqual(restored['passphrase'], record['passphrase'])
        self.assertEqual(restored['username'], 'root')

    def test_saved_ciphertext_is_decrypted_before_trimming(self):
        value = {'username': ' root ', 'password': 'encrypted:  a b  '}
        self.assertEqual(self.env['_decrypt_conn'](value)['password'], 'a b')

    def test_legacy_plaintext_is_trimmed_on_read(self):
        self.assertEqual(self.env['_decrypt_conn']({'password': '  a b  '})['password'], 'a b')


class CredentialRouteTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.env = handlers()
        self.body = {'host': '192.0.2.7', 'port': 22, 'username': ' first last ',
                     'password': '  a  b  '}

    async def test_new_connection_receives_trimmed_credentials(self):
        session = SimpleNamespace(sid='fixture', connect=AsyncMock(), to_dict=lambda: {})
        manager = SimpleNamespace(create=Mock(return_value=session))
        self.env['manager'] = manager
        result = await self.env['api_session_create'](request(self.body))
        self.assertTrue(result['ok'])
        self.assertEqual(manager.create.call_args.args[3:5], ('first last', 'a  b'))
        session.connect.assert_awaited_once()

    async def test_whitespace_username_does_not_attempt_connection(self):
        self.env['manager'] = Mock()
        self.body['username'] = ' \t '
        self.assertFalse((await self.env['api_session_create'](request(self.body)))['ok'])
        self.env['manager'].create.assert_not_called()

    async def test_whitespace_password_becomes_no_password_on_create(self):
        session = SimpleNamespace(sid='fixture', connect=AsyncMock(), to_dict=lambda: {})
        self.env['manager'] = SimpleNamespace(create=Mock(return_value=session))
        self.body.update(password=' \t ', privateKey='fixture-key', passphrase=' phrase ')
        await self.env['api_session_create'](request(self.body))
        self.assertEqual(self.env['manager'].create.call_args.args[4:7], (None, 'fixture-key', ' phrase '))

    async def edit(self, password):
        original = SimpleNamespace(name='fixture', host='192.0.2.7', port=22, password='old  password')
        updated = SimpleNamespace(to_dict=lambda: {})
        self.env['get_session'] = lambda sid: original
        self.env['manager'] = SimpleNamespace(edit_and_reconnect=AsyncMock(return_value=(updated, None)))
        self.body['password'] = password
        self.assertTrue((await self.env['api_session_edit_info'](request(self.body)))['ok'])
        return self.env['manager'].edit_and_reconnect.call_args.args

    async def test_edit_trims_edges_preserving_internal_spaces(self):
        self.assertEqual((await self.edit('  a  b  '))[3:], ('first last', 'a  b'))

    async def test_blank_edit_keeps_original_password(self):
        for value in (None, '', ' \t\n '):
            with self.subTest(value=value):
                self.assertEqual((await self.edit(value))[-1], 'old  password')

    async def test_saved_edit_uses_old_identity_and_stores_normalized_credentials(self):
        self.env['load_saved_conns'].return_value = [dict(self.body, username='old-user')]
        result = await self.env['api_saved_save'](request({'conn': self.body, 'oldKey': '192.0.2.7:22:old-user'}))
        self.assertEqual(result['data']['count'], 1)
        stored = self.env['save_saved_conns'].call_args.args[0]
        self.assertEqual((stored[0]['username'], stored[0]['password']), ('first last', 'a  b'))

    async def test_saved_whitespace_username_rejected(self):
        self.body['username'] = ' \t '
        self.assertFalse((await self.env['api_saved_save'](request({'conn': self.body})))['ok'])
        self.env['save_saved_conns'].assert_not_called()

    async def test_reorder_normalizes_valid_records_and_retains_old_key(self):
        self.body['privateKey'] = 'fixture-key'
        self.body['passphrase'] = ' phrase '
        result = await self.env['api_saved_replace'](request({'conns': [self.body, dict(self.body, username=' '), None]}))
        self.assertEqual(result['data']['count'], 1)
        stored = self.env['save_saved_conns'].call_args.args[0][0]
        self.assertEqual(stored['password'], 'a  b')
        self.assertEqual(stored['privateKey'], 'fixture-key')
        self.assertEqual(stored['passphrase'], ' phrase ')


if __name__ == '__main__':
    unittest.main()

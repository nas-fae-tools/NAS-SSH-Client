"""Exercise saved-connection edits against the production disk persistence handlers."""
import ast
import json
from pathlib import Path
import tempfile
import unittest

from test_connection_credentials import handlers, request, MAIN


class SavedOrderTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.env = handlers()
        self.env.update(json=json, SAVED_CONN_FILE=Path(self.temp.name) / 'saved.json')
        tree = ast.parse(MAIN.read_text('utf-8-sig'))
        nodes = [n for n in tree.body if isinstance(n, ast.FunctionDef)
                 and n.name in ('load_saved_conns', 'save_saved_conns')]
        exec(compile(ast.Module(body=nodes, type_ignores=[]), str(MAIN), 'exec'), self.env)
        self.rows = [dict(name=f'NAS {n}', host=f'192.0.2.{n}', port=22,
                          username='root', password='test-only') for n in range(1, 6)]
        self.env['save_saved_conns'](self.rows)

    async def edit(self, index, **changes):
        old = self.rows[index]
        conn = dict(old, **changes)
        result = await self.env['api_saved_save'](request({
            'conn': conn, 'oldKey': f"{old['host']}:{old['port']}:{old['username']}"}))
        self.assertTrue(result['ok'])
        saved = self.env['load_saved_conns']()
        self.assertEqual(result['data']['conns'], saved)
        self.assertTrue(all(r['password'].startswith('encrypted:')
                            for r in json.loads(self.env['SAVED_CONN_FILE'].read_text())))
        return saved

    async def test_edit_name_and_password_keeps_middle_position_after_reload(self):
        saved = await self.edit(2, name='Renamed', password='new-secret')
        self.assertEqual([r['host'] for r in saved], [r['host'] for r in self.rows])
        self.assertEqual(saved[2]['name'], 'Renamed')
        self.assertEqual(saved[2]['password'], 'new-secret')

    async def test_edit_each_identity_field_retains_position(self):
        for changes in ({'host': '198.51.100.2'}, {'port': 2222}, {'username': 'other'}):
            with self.subTest(changes=changes):
                self.env['save_saved_conns'](self.rows)
                saved = await self.edit(1, **changes)
                self.assertEqual([r['name'] for r in saved], [r['name'] for r in self.rows])
                self.assertEqual(saved[1], dict(self.rows[1], **changes))

    async def test_first_and_last_stay_at_their_positions(self):
        for index in (0, 4):
            self.env['save_saved_conns'](self.rows)
            saved = await self.edit(index, host='198.51.100.50')
            self.assertEqual(saved[index]['name'], self.rows[index]['name'])
            self.assertEqual(len(saved), 5)

    async def test_duplicate_target_merges_at_edited_slot_in_both_directions(self):
        for source, target in ((1, 4), (3, 0)):
            self.env['save_saved_conns'](self.rows)
            saved = await self.edit(source, host=self.rows[target]['host'])
            expected = [r['name'] for i, r in enumerate(self.rows) if i != target]
            self.assertEqual([r['name'] for r in saved], expected)
            self.assertEqual(len({r['host'] for r in saved}), 4)

    async def test_reordered_list_survives_subsequent_edit(self):
        ordered = [self.rows[i] for i in (3, 1, 4, 0, 2)]
        await self.env['api_saved_replace'](request({'conns': ordered}))
        saved = await self.edit(1, name='Edited in order', port=2222)
        self.assertEqual([r['host'] for r in saved], [r['host'] for r in ordered])
        self.assertEqual(saved[1]['port'], 2222)

    async def test_new_connection_appends(self):
        added = dict(self.rows[0], host='198.51.100.100')
        await self.env['api_saved_save'](request({'conn': added}))
        self.assertEqual(self.env['load_saved_conns'](), self.rows + [added])


class ConnectionErrorTests(unittest.TestCase):
    def test_remote_close_is_error_only(self):
        source = MAIN.with_name('ssh_core.py')
        tree = ast.parse(source.read_text('utf-8-sig'))
        method = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)
                      and n.name == '_closed_by_remote_hint')
        method.decorator_list = []
        from typing import Optional
        env = {'Optional': Optional}
        exec(compile(ast.Module(body=[method], type_ignores=[]), str(source), 'exec'), env)
        for error in (ConnectionError('Connection lost'), ConnectionResetError('reset by peer'), EOFError()):
            text = env['_closed_by_remote_hint'](error)
            self.assertIn('Connection closed', text)
            self.assertNotIn('请检查', text)
            self.assertNotIn('控制面板', text)
        self.assertIsNone(env['_closed_by_remote_hint'](ConnectionRefusedError('Connection refused')))


if __name__ == '__main__':
    unittest.main()

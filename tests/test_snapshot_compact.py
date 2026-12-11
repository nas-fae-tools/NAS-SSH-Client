"""Fold complete command outputs without removing bytes, commands or search hits."""
from pathlib import Path
import sys
import tempfile
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'source'))
import term_snapshot as ts


class CompactTests(unittest.TestCase):
    def test_multiple_commands_live_tail_and_full_search_export_remain_intact(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder); (root / 'host').mkdir()
            text = 'login\n\x1b[?2004hroot@nas:~# dmesg\r\n\x1b[?2004l'
            text += ''.join('kernel-' + str(i) + '\r\n' for i in range(350))
            text += '\x1b[?2004hroot@nas:~# cat /tmp/log\r\n\x1b[?2004l'
            text += ''.join('log-' + str(i) + '\r\n' for i in range(210))
            text += '\x1b[?2004hroot@nas:~# '
            original = text.encode()
            path = root / 'host/test.snap'; path.write_bytes(original)
            full = ts.text_page(root, 'host', 'test.snap')
            page = ts.text_page(root, 'host', 'test.snap', compact=True)
            self.assertEqual([f['count'] for f in page['folds'].values()], [250, 110])
            self.assertIn('root@nas:~# dmesg', page['lines'])
            self.assertIn('root@nas:~# cat /tmp/log', page['lines'])
            self.assertNotIn('kernel-249', page['lines'])
            self.assertIn('kernel-250', page['lines'])
            self.assertIn('log-110', page['lines'])
            self.assertEqual(page['source_total_lines'], full['total_lines'])
            self.assertIn('kernel-0', ts.to_text(path.read_bytes()))
            self.assertTrue(ts.search(root, 'host', 'test.snap', 'kernel-0')['matches'])
            for text, number in zip(page['lines'], page['line_numbers']):
                if text: self.assertEqual(full['lines'][number - 1], text)
            self.assertEqual(path.read_bytes(), original)

    def test_old_shells_and_unknown_output(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder); (root / 'host').mkdir()
            path = root / 'host/test.snap'
            output = '\n'.join(str(i) for i in range(300))
            path.write_text('root@nas:/# cat log\n' + output, encoding='utf-8')
            self.assertEqual(next(iter(ts.text_page(root, 'host', 'test.snap', compact=True)['folds'].values()))['count'], 200)
            path.write_text('application # header\n' + output, encoding='utf-8')
            self.assertEqual(ts.text_page(root, 'host', 'test.snap', compact=True)['folds'], {})


if __name__ == '__main__': unittest.main()

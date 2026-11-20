from pathlib import Path
import sys
import tempfile
import unittest
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'source'))
import term_snapshot as ts
import record_archive as archive

BEGIN = b'\x1b[?2004h'
END = b'\x1b[?2004l\r'


class TranscriptTest(unittest.TestCase):
    def test_readline_erase_history_insert_delete_and_echo(self):
        stream = BEGIN + b'$ wrong\r\x1b[K$ ls fl\b\x1b[1@i\x1b[C\x1b[1@eX\b\x1b[P\r\n' + END + b'file\r\n'
        self.assertEqual(ts.to_text(stream), '$ ls file\nfile\n')

    def test_completion_list_and_similarly_shaped_command_output(self):
        stream = BEGIN + b'$ ls f\x07\r\nfoo/   foobar/\r\n$ ls foo/\r\n' + END + b'foo/   foobar/\r\n'
        self.assertEqual(ts.to_text(stream), '$ ls foo/\nfoo/   foobar/\n')

    def test_pending_cancel_literal_and_broadcast(self):
        self.assertEqual(ts.to_text(BEGIN + b'$ not-finished'), '')
        self.assertEqual(ts.to_text(BEGIN + b'$ draft\r\nBroadcast message\r\nDisconnected\r\n'), 'Broadcast message\nDisconnected\n')
        self.assertEqual(ts.to_text(BEGIN + b'$ rejected^C' + END), '$ ^C')
        self.assertEqual(ts.to_text(BEGIN + b'$ echo ^C\r\n' + END + b'^C\r\n'), '$ echo ^C\n^C\n')
        stream = BEGIN + b'$ draft\r\nNOTICE\r\n$ final\r\n' + END
        self.assertEqual(ts.to_text(stream), 'NOTICE\n$ final\n')

    def test_multiline_redraw_and_actual_multiline_command(self):
        stream = BEGIN + b'$ old\r\ncontinued\r\x1b[K\x1b[A\r\x1b[2C\x1b[Knew\r\n' + END + b'ok\r\n'
        self.assertEqual(ts.to_text(stream), '$ new\nok\n')
        stream = BEGIN + b'$ first\\\r\n> second\r\n' + END + b'ok\r\n'
        self.assertEqual(ts.to_text(stream), '$ first\\\n> second\nok\n')

    def test_no_editor_markers_and_output_whitespace(self):
        self.assertEqual(ts.to_text(b'$ date\b\b\x1b[Kta\r\n\tcolumn 1  \r\n100%\rDone\r\n'), '$ data\n\tcolumn 1  \nDone\n')
        self.assertEqual(ts.to_text('看中\x1b[2D\x1b[K完\r\n'.encode()), '看完\n')
        self.assertEqual(ts.to_text('e\u0301\b\x1b[Kx'.encode()), 'x')
        self.assertEqual(ts.to_text(b'\x1b]0;title\x07good\x1b[999999999C'), 'good')

    def test_all_text_entry_points_use_same_logical_lines(self):
        raw = BEGIN + b'$ open f\x07\r\nfileA  fileB\r\n$ open fileB\r\n' + END + b'ok\r\n'
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            host = root / 'host'
            host.mkdir()
            path = host / 'rec.snap'
            path.write_bytes(raw)
            expected = '$ open fileB\nok\n'
            dest = root / 'out.txt'
            ts.export_to(root, 'host', path.name, str(dest))
            self.assertEqual(dest.read_bytes(), expected.encode())
            self.assertEqual(ts.text_page(root, 'host', path.name)['lines'], expected.split('\n'))
            self.assertEqual(ts.search(root, 'host', path.name, 'fileA')['total'], 0)
            self.assertEqual(ts.search(root, 'host', path.name, 'ok')['hits'], [2])
            z = root / 'out.zip'
            archive.build_bundle(path, z, {'filename_stem':'rec'}, archive.signature(path, True))
            with zipfile.ZipFile(z) as bundle:
                self.assertEqual(bundle.read('rec.txt'), expected.encode())
                self.assertEqual(bundle.read('rec.snap'), raw)
            self.assertEqual(path.read_bytes(), raw)

"""Linux-only filesystem tests. No real mounts, LVM commands or device access."""
import concurrent.futures
import hashlib
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'source'))
from remote import snapshot_image as image


@unittest.skipUnless(sys.platform == 'linux', 'requires Linux dir_fd, xattrs and posix_fallocate')
class SnapshotFiles(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / 'volume2'
        self.path.mkdir()
        self.data = self.path / '重要文件.txt'
        self.data.write_bytes(os.urandom(16384))
        self.original = self.signature(self.data)

    def tearDown(self):
        self.assertEqual(self.signature(self.data), self.original)

    @staticmethod
    def signature(path):
        return path.stat().st_ino, hashlib.sha256(path.read_bytes()).hexdigest()

    def create(self, name=''):
        return image.allocate(image.resolve(str(self.path / name)), 8192, 0)

    def test_directory_and_explicit_basename(self):
        self.assertEqual(image.resolve(str(self.path) + '/')['name'], 'snap.img')
        for arg, expected in [('', 'snap.img'), ('', 'snap-1.img'), ('snap.img', 'snap-2.img'),
                              ('A b.盘.IMG', 'A b.盘.IMG'), ('A b.盘.IMG', 'A b.盘-1.IMG')]:
            out = self.create(arg)
            self.assertEqual(out['image'], str(self.path / expected))
            self.assertEqual(os.stat(out['image']).st_size, 8192)
            image.execute('verify', out)

    def test_exact_filename_and_gaps(self):
        originals = {}
        for name in ['snap.img.old','backup.img.bak','backup-2.img','backup2.img']:
            path = self.path / name
            path.write_bytes(os.urandom(123))
            originals[path] = self.signature(path)
        out = self.create('backup.img')
        self.assertFalse(out['renamed'])
        self.assertEqual(self.create('backup.img')['image'], str(self.path/'backup-1.img'))
        self.assertEqual(self.create('backup.img')['image'], str(self.path/'backup-3.img'))
        self.assertEqual(originals, {p:self.signature(p) for p in originals})

    def test_concurrent_creators_and_out_of_order_removals(self):
        os.link(self.data, self.path / 'snap.img')
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            created = list(pool.map(lambda _:self.create(), range(24)))
        self.assertEqual({p['image'] for p in created}, {str(self.path / ('snap-%d.img' % n)) for n in range(1,25)})
        self.assertEqual(len({p['image_identity'] for p in created}),24)
        for p in reversed(created[::2]):image.execute('remove',p)
        for p in created[1::2]:image.execute('verify',p)
        self.assertEqual(self.signature(self.path / 'snap.img'), self.original)

    def test_exact_collision_between_check_and_open(self):
        orig = os.open
        def race(name, flags, *a, **kw):
            if name == 'snap.img' and flags & os.O_EXCL:
                (self.path/name).write_bytes(b'won by another session')
            return orig(name,flags,*a,**kw)
        with patch.object(os,'open',race):out = self.create()
        self.assertEqual(Path(out['image']).name, 'snap-1.img')
        self.assertEqual((self.path / 'snap.img').read_bytes(), b'won by another session')

    def test_directory_link_special_and_traversal_stop(self):
        (self.path / 'link').symlink_to(self.path)
        (self.path / 'file.img').symlink_to(self.data)
        (self.path / 'dangling.img').symlink_to(self.path / 'missing')
        (self.path / 'dir.img').mkdir()
        os.mkfifo(self.path / 'pipe.img')
        for name in ['link/file.img','link','missing','file.img','dangling.img','dir.img','pipe.img','../outside.img','important.txt','missing/x.img']:
            with self.subTest(name=name), self.assertRaises((ValueError,OSError)): self.create(name)
        for name in ['/','relative.img','/volume2/../x.img','//volume2','/volume2/./test','/volume2/a\n.img']:
            with self.assertRaises(ValueError): image.parts(name)
        self.assertFalse((self.path / 'missing').exists())

    def test_exhaustion_and_no_space_never_use_an_existing_file(self):
        for n in range(1000):os.link(self.data,self.path / ('snap-%d.img'%n if n else 'snap.img'))
        with self.assertRaisesRegex(ValueError,'同名镜像过多'):self.create()
        with self.assertRaisesRegex(ValueError,'空间不足'): image.allocate(image.resolve(str(self.path / 'new.img')),8192,2**62)
        self.assertFalse((self.path / 'new.img').exists())

    def test_changed_parent_never_writes(self):
        target = image.resolve(str(self.path))
        old = self.path.with_name('old')
        self.path.rename(old);self.path.mkdir()
        try:
            with self.assertRaises(ValueError):image.allocate(target,8192,0)
            self.assertEqual(list(self.path.iterdir()),[])
        finally:
            self.path.rmdir();old.rename(self.path)

    def test_rollback_after_partial_allocation(self):
        def fail(fd, start, length):
            os.write(fd, b'partial');raise OSError('disk full')
        with patch.object(os,'posix_fallocate',fail), self.assertRaises(OSError):self.create()
        self.assertEqual(list(self.path.iterdir()),[self.data])

    def test_replaced_before_and_during_remove(self):
        out=self.create();path=Path(out['image']);old=path.with_suffix('.other')
        with self.assertRaises(ValueError):image.execute('remove',dict(out,stamp='other'))
        os.link(path,self.path/'extra');
        with self.assertRaises(ValueError):image.execute('remove',out)
        (self.path/'extra').unlink()
        original_rename=os.rename
        def swap(src,*a,**kw):
            original_rename(path,old);path.write_bytes(b'unrelated')
            return original_rename(src,*a,**kw)
        with patch.object(os,'rename',swap),self.assertRaises(ValueError):image.execute('remove',out)
        self.assertEqual(path.read_bytes(),b'unrelated');self.assertEqual(old.stat().st_size,8192)
        with self.assertRaises(ValueError):image.execute('remove',out)
        self.assertEqual(path.read_bytes(),b'unrelated')


if __name__ == '__main__':
    unittest.main()

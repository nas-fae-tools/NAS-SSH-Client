"""Run as root in a private mount namespace with the bundled recovery helper."""
import json
import os
import subprocess
import tempfile
from pathlib import Path
import bcache_recovery as r

with tempfile.TemporaryDirectory(prefix='nssh-dir-qa-') as tmp:
    base = Path(tmp)
    r.MOUNTS, r.ROOT = base/'views', base/'jobs'
    r.ROOT.mkdir(mode=0o700)
    assert r.cleanup_validation_dirs()
    r.MOUNTS.mkdir(mode=0o755)
    def make(n, state='done'):
        key = f'{n:024x}'
        p = r.MOUNTS/key
        p.mkdir(mode=0o700)
        if state:
            (r.ROOT/(key+'.json')).write_text(json.dumps({'id':key,'stage':state}))
        return p
    old, current = make(1), make(2)
    assert r.cleanup_validation_dirs() and not r.MOUNTS.exists()
    r.MOUNTS.mkdir(mode=0o755)
    old, active, unknown, nonempty, symlink, bound, permissive = (make(3),make(4,'flushing'),make(5,None),make(6),make(7),make(8),make(9))
    original = base/'original'; original.mkdir(); (original/'proof').write_text('original')
    symlink.rmdir(); symlink.symlink_to(original,target_is_directory=True)
    (nonempty/'.hidden').write_text('preserve');os.chmod(permissive,0o777)
    unrelated = r.MOUNTS/'other'; unrelated.mkdir()
    empty_source = base/'empty'; empty_source.mkdir(mode=0o700)
    subprocess.run(['mount','--bind',str(empty_source),str(bound)],check=True)
    try:
        assert not r.cleanup_validation_dirs()
        assert not old.exists() and all(p.is_dir() for p in (active,unknown,nonempty,symlink,bound,permissive,unrelated))
        assert symlink.is_symlink() and (original/'proof').read_text()=='original' and (nonempty/'.hidden').read_text()=='preserve'
        assert r.mount_info(bound)
    finally:
        subprocess.run(['umount',str(bound)],check=True)
    subprocess.run(['mount','--bind',str(empty_source),str(r.MOUNTS)],check=True)
    try:
        assert not r.cleanup_validation_dirs() and r.mount_info(r.MOUNTS)
    finally:
        subprocess.run(['umount',str(r.MOUNTS)],check=True)
    actual = r.MOUNTS; r.MOUNTS = base/'alias'; r.MOUNTS.symlink_to(actual,target_is_directory=True)
    assert not r.cleanup_validation_dirs() and r.MOUNTS.is_symlink()
print('PASS completed/history, root removal, active, unknown, hidden file, symlink, child and root bind mounts, permissions, original target')

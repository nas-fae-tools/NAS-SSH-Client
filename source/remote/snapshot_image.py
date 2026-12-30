"""Single-request Linux helper. No shell interpolation and no fallback to a default path."""
import contextlib
import json
import os
import stat
import sys
import uuid

STAMP = "user.nssh.snapshot"


def identity(st):
    if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
        raise ValueError('镜像不是独立普通文件，已停止')
    return '%d:%d:%d' % (st.st_dev, st.st_ino, st.st_size)


def parts(path):
    if (not path.startswith('/') or path == '/' or path.strip() != path or
            any(ord(c) < 32 or ord(c) == 127 for c in path)):
        raise ValueError('请填写已有目录或以 .img 结尾的绝对路径')
    items = path.rstrip('/').split('/')[1:]
    if not items or any(x in ('', '.', '..') for x in items):
        raise ValueError('镜像路径不能包含空目录、. 或 ..')
    return items


@contextlib.contextmanager
def directory(path, expected=None):
    # Walk from the root without ever following an intermediate symlink.
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open('/', flags)
    try:
        for name in parts(path) if path != '/' else ():
            nxt = os.open(name, flags, dir_fd=fd)
            os.close(fd)
            fd = nxt
        st = os.fstat(fd)
        key = '%d:%d' % (st.st_dev, st.st_ino)
        if expected is not None and expected != key:
            raise ValueError('镜像目录或挂载已变化，请重新探测')
        yield fd, key
    finally:
        os.close(fd)


def resolve(path):
    names = parts(path)
    name = names[-1]
    parent = '/' + '/'.join(names[:-1])
    with directory(parent) as (fd, key):
        try:
            entry = os.stat(name, dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            entry = None
        if entry and stat.S_ISDIR(entry.st_mode) and (path.endswith('/') or not name.lower().endswith('.img')):
            parent = path.rstrip('/')
            name = 'snap.img'
            with directory(parent) as (_, key):
                pass
        elif path.endswith('/') or not name.lower().endswith('.img') or parent == '/':
            raise ValueError('目录不存在或不可用，请填写已有目录或完整的 .img 文件路径')
    return {'parent': parent, 'name': name, 'directory_id': key}


def check(fd, name, expected, stamp=None):
    if identity(os.stat(name, dir_fd=fd, follow_symlinks=False)) != expected:
        raise ValueError('镜像身份已变化，已停止清理')
    if stamp:
        # Even a new file that reuses the old inode and size is not ours.
        image = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        try:
            if identity(os.fstat(image)) != expected or os.getxattr(image, STAMP) != stamp.encode('ascii'):
                raise ValueError('镜像标识不一致，已保留文件')
        finally:
            os.close(image)


def remove_owned(fd, name, expected, stamp=None):
    # Linux lacks unlink-if-inode. Move into a private directory on this FS,
    # then check the moved entry again. Never unlink the public path by name.
    check(fd, name, expected, stamp)
    tmp = '.snap-check-' + uuid.uuid4().hex
    os.mkdir(tmp, 0o700, dir_fd=fd)
    box = os.open(tmp, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
    try:
        private = os.fstat(box)
        if private.st_uid != os.geteuid() or private.st_mode & 0o077:
            raise ValueError('无法建立安全清理目录，已保留镜像')
        # The only rename destination is a new empty, owner-only directory.
        # In the public folder, even rollback must refuse to overwrite a file.
        if os.listdir(box):
            raise ValueError('清理目录非空，已停止')
        os.rename(name, 'image', src_dir_fd=fd, dst_dir_fd=box)
        try:
            check(box, 'image', expected, stamp)
        except Exception:
            try:
                os.link('image', name, src_dir_fd=box, dst_dir_fd=fd, follow_symlinks=False)
                os.unlink('image', dir_fd=box)
            except OSError as exc:
                raise ValueError('同名文件发生变化，未删除，已保留在 ' + tmp + '/image') from exc
            raise
        os.unlink('image', dir_fd=box)
    finally:
        os.close(box)
        with contextlib.suppress(OSError):
            os.rmdir(tmp, dir_fd=fd)


def allocate(target, size, reserve):
    parent, base = target['parent'], target['name']
    if '/' in base or not base.lower().endswith('.img') or size <= 0 or reserve < 0:
        raise ValueError('无效的镜像参数')
    with directory(parent, target['directory_id']) as (fd, key):
        space = os.fstatvfs(fd)
        if space.f_bavail * space.f_frsize < size + reserve:
            raise ValueError('镜像目录空间不足，请改用其他独立存储空间')
        for i in range(1000):
            name = base if i == 0 else base[:-4] + '-' + str(i) + base[-4:]
            # A matching regular file, not a prefix match or an unrelated
            # access error, is the only reason to change the candidate name.
            try:
                match = os.stat(name, dir_fd=fd, follow_symlinks=False)
            except FileNotFoundError:
                match = None
            if match is not None:
                if not stat.S_ISREG(match.st_mode):
                    raise ValueError(name + ' 已被目录、链接或特殊文件占用，请更换镜像名')
                continue
            try:
                image = os.open(name, os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_RDWR, 0o600, dir_fd=fd)
                break
            except FileExistsError:
                # Another creator won between the lookup and O_EXCL.
                if not stat.S_ISREG(os.stat(name, dir_fd=fd, follow_symlinks=False).st_mode):
                    raise ValueError(name + ' 已被非普通文件占用，已停止')
                continue
        else:
            raise ValueError('同名镜像过多，请更换目录或文件名；未覆盖任何文件')
        try:
            stamp = uuid.uuid4().hex
            os.setxattr(image, STAMP, stamp.encode('ascii'), os.XATTR_CREATE)
            os.posix_fallocate(image, 0, size)
            os.fsync(image)
            st = os.fstat(image)
            if st.st_size != size or st.st_blocks * 512 < size:
                raise ValueError('镜像空间未完整预留')
            token = identity(st)
            check(fd, name, token, stamp)
            with directory(parent, key):
                pass
            return {'image': os.path.join(parent, name), 'image_identity': token, 'directory_id': key,
                    'stamp': stamp, 'renamed': bool(i)}
        except Exception as exc:
            try:
                remove_owned(fd, name, identity(os.fstat(image)))
            except Exception as cleanup:
                raise ValueError('预留失败，未确认清理：%s/%s：%s' % (parent, name, cleanup)) from exc
            raise
        finally:
            os.close(image)


def execute(action, args):
    if action == 'resolve':
        return resolve(args['path'])
    if action == 'allocate':
        return allocate(args['target'], args['size'], args['reserve'])
    path = args['image']
    name = parts(path)[-1]
    with directory(os.path.dirname(path), args.get('directory_id')) as (fd, _):
        if action == 'verify':
            check(fd, name, args['image_identity'], args.get('stamp'))
        elif action == 'remove':
            remove_owned(fd, name, args['image_identity'], args.get('stamp'))
        else:
            raise ValueError('未知镜像操作')
    return {'ok': True}


if __name__ == '__main__':
    try:
        print(json.dumps(execute(sys.argv[1], json.loads(sys.argv[2]))))
    except Exception as error:
        sys.exit('镜像操作已停止：' + str(error))

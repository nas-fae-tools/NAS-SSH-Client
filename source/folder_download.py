"""Folder and multi-selection downloads: one SSH stream, no archive on either end."""
import asyncio
import json
import os
import posixpath
import re
import shlex
import struct
import tempfile
import uuid


# Frames: type, UTF-8 path length, file size (or skip count for the end frame),
# then path and exactly size bytes for regular files. Never change cwd to a volume.
_SENDER = r'''
import json, os, stat, struct, sys
out = sys.stdout.buffer

def frame(kind, name, size=0):
    path = name.encode('utf-8')
    out.write(struct.pack('!cIQ', kind, len(path), size) + path)

def send(parent, name, rel, device=None, expected_dir=None):
    global skipped
    st = os.stat(name, dir_fd=parent, follow_symlinks=False)
    directory = stat.S_ISDIR(st.st_mode)
    if not (directory or stat.S_ISREG(st.st_mode)) or (device is not None and st.st_dev != device):
        if expected_dir is not None:
            raise ValueError('请选择实际文件或目录，不支持直接下载链接或特殊文件：' + rel)
        skipped += 1
        return
    if expected_dir is not None and directory != expected_dir:
        raise ValueError('文件类型已变化，请刷新：' + rel)
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    fd = os.open(name, flags | (os.O_DIRECTORY if directory else 0), dir_fd=parent)
    try:
        if not os.path.samestat(st, os.fstat(fd)):
            raise ValueError('下载期间文件已更换：' + rel)
        if directory:
            frame(b'D', rel)
            with os.scandir(fd) as children:
                for child in children:
                    send(fd, child.name, rel + '/' + child.name, st.st_dev)
        else:
            frame(b'F', rel, st.st_size)
            left = st.st_size
            while left:
                chunk = os.read(fd, min(left, 131072))
                if not chunk:
                    sys.exit(2)  # truncated body: never append a frame inside a file
                out.write(chunk)
                left -= len(chunk)
            after = os.fstat(fd)
            if (st.st_size, st.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                raise ValueError('下载期间文件已修改：' + rel)
    finally:
        os.close(fd)

skipped = 0
try:
    base, entries = json.load(sys.stdin.buffer)
    for name, directory in entries:
        path = os.path.join(base, name)
        real = os.path.realpath(path)
        if real == '/' or real.split('/')[1] in ('proc', 'dev', 'sys'):
            raise ValueError('不支持批量下载系统虚拟目录：' + name)
        send(None, path, name, expected_dir=directory)
    frame(b'E', '', skipped)
except (OSError, ValueError, RecursionError) as exc:
    frame(b'X', str(exc).encode('utf-8', 'replace').decode('utf-8')[:1000])
    sys.exit(1)
'''

_HEADER = struct.Struct('!cIQ')
_INVALID = re.compile(r'[\x00-\x1f<>:"/\\|?*\ud800-\udfff]')
_DEVICE = re.compile(r'(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[0-9¹²³])', re.I)


def _component(name):
    if (not isinstance(name, str) or not name or name.endswith((' ', '.')) or _INVALID.search(name)
            or _DEVICE.fullmatch(name.partition('.')[0].rstrip())):
        raise ValueError(f'Windows 无法安全保存此名称：{name!r}')
    return name


async def disk_call(fn, *args):
    # A cancelled write must release the staging file before cleanup starts.
    task = asyncio.create_task(asyncio.to_thread(fn, *args))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await asyncio.gather(task, return_exceptions=True)
        raise


def _publish(source, parent, name, directory):
    stem, ext = (name, '') if directory else os.path.splitext(name)
    for i in range(10000):
        target = os.path.join(parent, f'{stem} ({i}){ext}' if i else name)
        if os.path.lexists(target):
            continue
        try:
            # Windows rename rejects existing destinations, including a racing download.
            os.rename(source, target)
            return target, bool(i)
        except FileExistsError:
            continue
    raise FileExistsError('重名项目过多，请换一个保存目录')


async def _receive(stream, staging, entries, check, progress):
    total = files = 0
    roots = {name: os.path.join(staging, str(i)) for i, name in enumerate(entries)}
    received = set()
    while True:
        check()
        header = await asyncio.wait_for(stream.readexactly(_HEADER.size), 120)
        kind, length, size = _HEADER.unpack(header)
        if length > 32768:
            raise IOError('下载路径过长或远端响应无效')
        path = (await asyncio.wait_for(stream.readexactly(length), 30)).decode('utf-8') if length else ''
        if kind == b'X':
            raise IOError(path)
        if kind == b'E':
            if path or received != entries.keys() or await asyncio.wait_for(stream.read(1), 30):
                raise IOError('远端下载清单不完整或响应异常')
            return roots, {'bytes': total, 'files': files, 'skipped': size}
        head, *parts = map(_component, path.split('/'))
        if kind not in (b'D', b'F') or head not in entries or (kind == b'D' and size):
            raise IOError('远端返回了未选择的项目或无效类型')
        if not parts:
            if entries[head] != (kind == b'D') or head in received:
                raise IOError('远端文件类型不符或重复')
            received.add(head)
        elif head not in received or not entries[head]:
            raise IOError('远端子目录无效')
        target = os.path.join(roots[head], *parts)
        # Only create directories or new files, never links, aliases or overwrites.
        try:
            if kind == b'D':
                os.mkdir(target)
                continue
            with open(target, 'xb') as output:
                left = size
                while left:
                    check()
                    chunk = await asyncio.wait_for(stream.readexactly(min(left, 131072)), 120)
                    if await disk_call(output.write, chunk) != len(chunk):
                        raise IOError('本地文件写入不完整')
                    total += len(chunk)
                    left -= len(chunk)
                    progress(total, files)
            files += 1
            progress(total, files)
        except FileExistsError as exc:
            raise IOError('本地文件名冲突（可能仅大小写不同）：' + path) from exc


async def download_selection(session, base, items, destination, *, cancel_ev, progress):
    check = session._guard_transfer(cancel_ev)
    if not isinstance(base, str) or not posixpath.isabs(base) or '\0' in base:
        raise ValueError('远端目录必须是绝对路径')
    if not os.path.isabs(destination) or not os.path.isdir(destination):
        raise ValueError('请选择有效的本地保存目录')
    if not isinstance(items, list) or not items:
        raise ValueError('未选择要下载的项目')
    entries = {}
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get('directory'), bool):
            raise ValueError('无效的下载项目')
        name = _component(item.get('name'))
        if name in entries:
            raise ValueError('下载项目重复')
        entries[name] = item['directory']

    # A cached sudo may leave the password line unread. Discard through the marker
    # before handing the JSON request to Python. No names or credentials in argv.
    marker = uuid.uuid4().hex
    script = (f'while IFS= read -r line; do [ "$line" != {marker} ] || break; done; '
              f'[ "$line" = {marker} ] && exec python3 -IB -c ' + shlex.quote(_SENDER))
    command = session._file_command(script)
    request = session._file_input() + marker + '\n' + json.dumps([base, list(entries.items())])
    conn = session.conn

    async def stream_to(staging):
        async with conn.create_process(command, encoding=None) as proc:
            check()
            proc.stdin.write(request.encode())
            proc.stdin.write_eof()
            try:
                result = await _receive(proc.stdout, staging, entries, check, progress)
            except asyncio.IncompleteReadError as exc:
                raise IOError('下载流中断，请检查连接、读取权限及 NAS 的 Python 3 环境') from exc
            await asyncio.wait_for(proc.wait_closed(), 30)
            if proc.returncode != 0:
                raise IOError('远端读取失败，未保存本次下载')
            return result

    with tempfile.TemporaryDirectory(dir=destination, prefix='.nssh-') as staging:
        task = asyncio.create_task(stream_to(staging))
        try:
            while not task.done():
                await asyncio.wait([task], timeout=0.25)
                check()  # also interrupt an idle stream on cancellation/reconnect
            roots, result = task.result()
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        check()
        renamed = 0
        for name, source in roots.items():
            check()
            path, changed = _publish(source, destination, name, entries[name])
            renamed += changed
        return dict(result, path=path if len(entries) == 1 else destination, renamed=renamed)

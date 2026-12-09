"""Linux-side task agent. Invoked over SSH; workers persist independently."""
import json
from contextlib import contextmanager
import os
from pathlib import Path
import re
import shutil
import shlex
import signal
import stat
import subprocess
import sys
import time
import uuid

PROC = Path('/proc')
MAX_LOG = 65536
WORK_DIRECTORY = '/root'


def enter_working_directory():
    # Leave the SSH login directory first; never pin a home/volume mount.
    os.chdir('/')
    os.chdir(WORK_DIRECTORY)


def atomic(path, value):
    temporary = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
    try:
        with temporary.open('x', encoding='utf-8') as stream:
            os.chmod(str(temporary), 0o600)
            json.dump(value, stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(str(temporary), str(path))
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


def read(path):
    try:
        with path.open(encoding='utf-8') as stream:
            value = json.load(stream)
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def process(pid):
    try:
        directory = PROC / str(int(pid))
        raw = (directory / 'stat').read_text()
        fields = raw[raw.rindex(')') + 2:].split()
        command = (directory / 'cmdline').read_bytes().replace(b'\0', b' ').decode('utf-8', 'replace').strip()
        return {'pid': int(pid), 'state': fields[0], 'ppid': int(fields[1]),
                'pgid': int(fields[2]), 'session': int(fields[3]), 'tty': int(fields[4]),
                'foreground': int(fields[5]), 'ticks': int(fields[19]),
                'uid': directory.stat().st_uid, 'command': command}
    except (OSError, ValueError, IndexError):
        return None


def boot_id():
    return (PROC / 'sys/kernel/random/boot_id').read_text().strip()


def root_directory(create=False):
    directory = Path.home() / '.local/state/nas-ssh-client/jobs'
    legacy = Path.home() / '.local/state/ugreen-nas-ssh/jobs'
    # Keep the existing registry in place while old workers are still running.
    if not directory.exists() and (legacy.exists() or legacy.is_symlink()):
        directory = legacy
    if directory.is_symlink():
        raise ValueError('任务目录不能是符号链接')
    if create:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(str(directory), 0o700)
    if directory.is_symlink():
        raise ValueError('任务目录不能是符号链接')
    return directory


def recorded_boot(directory, meta):
    return meta.get('boot') or read(directory / 'run.json').get('boot')


def boot_started():
    for line in (PROC / 'stat').read_text().splitlines():
        if line.startswith('btime '):
            return int(line.split()[1])
    raise ValueError('无法读取 NAS 启动时间')


def remove_record(directory, protected_logs=()):
    # Never recursively remove a job folder: it may contain legacy/custom logs.
    known = {'task.json', 'run.json', 'exit.json', 'stop.json', 'agent.py'}
    for path in directory.iterdir():
        temporary = re.fullmatch(r'(task|run|exit|stop)\.json\.[0-9a-f]{32}\.tmp', path.name)
        if (path.name in known or temporary) and str(path) not in protected_logs:
            if path.is_file() and not path.is_symlink():
                path.unlink()
    try:
        directory.rmdir()
    except OSError:
        pass


def registry_entries(root):
    rows = []
    for child in root.iterdir():
        if not re.fullmatch('[0-9a-f]{32}', child.name) or child.is_symlink() or not child.is_dir():
            continue
        if (child / 'task.json').is_symlink():
            continue
        meta = read(child / 'task.json')
        if meta.get('id') == child.name:
            rows.append((child, meta))
    return rows


def clean_previous_boot(root):
    current = boot_id()
    if read(root / '.boot.json').get('boot') == current:
        return
    rows = registry_entries(root)
    protected = {str(Path(meta['log_path'])) for _, meta in rows if isinstance(meta.get('log_path'), str)}
    started = None
    for directory, meta in rows:
        previous = recorded_boot(directory, meta)
        if previous:
            stale = previous != current
        else:
            if started is None:
                started = boot_started()
            created = meta.get('created')
            stale = isinstance(created, (int, float)) and created < started
        if stale:
            remove_record(directory, protected)
    atomic(root / '.boot.json', {'boot': current})


@contextmanager
def registry():
    # All requests for a NAS share this lock, including multiple SSH sessions.
    import fcntl
    root = root_directory(True)
    descriptor = os.open(str(root / '.lock'), os.O_RDWR | os.O_CREAT | getattr(os, 'O_NOFOLLOW', 0), 0o600)
    with os.fdopen(descriptor, 'a+b') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        clean_previous_boot(root)
        yield root


def prepare_command(command):
    """Only repair one existing literal absolute path; never run shell for discovery."""
    match = re.fullmatch(
        r'([ \t]*(?:sudo[ \t]+)?(?:command[ \t]+)?(?:/[\w.+-]+/)*'
        r'(?:rm|rmdir|unlink|du|ls|cat|stat|tail|head|file|wc|chmod|chown)'
        r'(?:[ \t]+--?[\w=,+.-]+)*[ \t]+)(/[^\r\n]*?)([ \t]*)', command)
    if not match:
        return {'command': command, 'changed': False}
    prefix, candidate, trailing = match.groups()
    # Already quoted operands and ordinary glob/pipeline syntax are preserved.
    if not re.search(r'[\s&()\'"$`\\;|<>]', candidate):
        return {'command': command, 'changed': False}
    try:
        words = shlex.split(candidate)
    except ValueError:
        words = []
    bare, quote, escaped = [], '', False
    for char in candidate:
        if escaped:
            escaped = False
        elif char == '\\' and quote != "'":
            escaped = True
        elif quote:
            if char == quote:
                quote = ''
        elif char in "\"'":
            quote = char
        else:
            bare.append(char)
    unquoted = ''.join(bare)
    controls = re.search(r'[;|<>]', candidate)
    multiple = re.search(r'\s+(?:/|\./|\.\./|~/|--?\w)', candidate)
    glob = re.search(r'[*?\[]', candidate)
    compound = re.search(r'\s[;|<>]|[;|<>]\s', candidate)
    if not compound and not multiple and not glob and os.path.lexists(candidate):
        return {'command': prefix + shlex.quote(candidate) + trailing, 'changed': True}
    if len(words) == 1 and words[0] != candidate and not re.search(r'[&()$`;|<>]', unquoted):
        return {'command': command, 'changed': False}
    # A plain list of paths remains a list, even when some do not yet exist.
    if words and len(words) > 1 and all(word.startswith('/') for word in words) and not re.search(r'[&()\'"$`\\]', candidate):
        return {'command': command, 'changed': False}
    if controls or glob:
        first = re.split(r'[;|<>]', candidate, maxsplit=1)[0].strip()
        if not re.search(r'\s|[&()]', first) or glob and not re.search(r'\s', first):
            return {'command': command, 'changed': False}
    if words and not re.search(r'[&()$`;|<>]', unquoted) and all(os.path.lexists(word) for word in words):
        return {'command': command, 'changed': False}
    raise ValueError('路径包含空格或特殊字符，无法确认完整路径。请给每个路径分别加引号后重试；多路径、通配符和管道命令不会自动合并')


def job_directory(identifier, create_root=False):
    if not isinstance(identifier, str) or not re.fullmatch('[0-9a-f]{32}', identifier):
        raise ValueError('任务编号无效')
    directory = root_directory(create_root) / identifier
    if directory.is_symlink():
        raise ValueError('任务目录无效')
    return directory


def active(directory, run):
    if run.get('boot') != boot_id():
        return None
    info = process(run.get('pid', 0))
    if not info or info['state'] == 'Z' or info['ticks'] != run.get('ticks'):
        return None
    if info['uid'] != os.geteuid() or info['pgid'] != info['pid'] or info['session'] != info['pid']:
        return None
    # Pin both kernel identity and the persisted runner path before any signal.
    if str(directory / 'agent.py') not in info['command'] or '--worker' not in info['command']:
        return None
    return info


def can_clear(directory, meta):
    run = read(directory / 'run.json')
    if run and run.get('boot') == boot_id():
        info = process(run.get('pid', 0))
        if info and info['state'] != 'Z' and info['ticks'] == run.get('ticks'):
            return False
    end = read(directory / 'exit.json')
    return end.get('state') in ('completed', 'failed', 'stopped') or bool(run and read(directory / 'stop.json'))


def default_log(meta):
    return '/tmp/nas-ssh-task-' + meta['id'] + '.log'


def clear_tasks(request):
    root = root_directory()
    rows = registry_entries(root)
    selected = rows if request.get('completed') is True else [(d, m) for d, m in rows if m['id'] == request.get('id')]
    if request.get('completed') is not True and not selected:
        raise ValueError('任务不存在，请刷新列表')
    protected = {str(Path(m['log_path'])) for _, m in rows if isinstance(m.get('log_path'), str)}
    result = {'removed': 0, 'logs_removed': 0, 'logs_kept': 0, 'skipped': 0}
    for directory, meta in selected:
        if not can_clear(directory, meta):
            result['skipped'] += 1
            continue
        path = Path(meta.get('log_path') or directory / 'output.log')
        removed = False
        if str(path) in (default_log(meta), '/tmp/ugreen-ssh-task-' + meta['id'] + '.log') and not path.is_symlink():
            try:
                info = path.lstat()
                identity = meta.get('log_identity')
                matches = (info.st_dev == identity.get('device') and info.st_ino == identity.get('inode')) if identity else info.st_mtime >= meta.get('created', float('inf')) - 2
                if stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid() and info.st_nlink == 1 and matches:
                    path.unlink()
                    result['logs_removed'] += 1
                    removed = True
            except FileNotFoundError:
                pass
        if not removed and path.exists():
            result['logs_kept'] += 1
        remove_record(directory, protected)
        result['removed'] += 1
    return result


def describe(directory):
    meta = read(directory / 'task.json')
    if not meta:
        return None
    run = read(directory / 'run.json')
    end = read(directory / 'exit.json')
    stop = read(directory / 'stop.json')
    info = active(directory, run) if run else None
    state = ('stopping' if stop else 'running') if info else (
        end.get('state') or ('stopped' if stop else
        'starting' if not run and time.time() - meta.get('created', 0) < 15 else 'unknown'))
    return dict(meta, state=state, pid=run.get('pid'), exit_code=end.get('exit_code'),
                ended=end.get('ended'), error=end.get('error', ''),
                log_path=meta.get('log_path') or str(directory / 'output.log'), can_stop=bool(info),
                can_clear=can_clear(directory, meta))


def other_processes(excluded):
    rows = []
    own_group = os.getpgrp()
    for entry in PROC.iterdir():
        if not entry.name.isdigit():
            continue
        info = process(entry.name)
        if not info or info['pid'] <= 1 or info['uid'] != os.geteuid() or not info['command']:
            continue
        if info['pgid'] in excluded or info['pgid'] == own_group:
            continue
        if info['tty'] and info['pgid'] == info['foreground']:
            continue
        rows.append({key: info[key] for key in ('pid', 'pgid', 'state', 'ticks')})
        rows[-1]['command'] = info['command'][:2000]
    rows.sort(key=lambda row: row['ticks'], reverse=True)
    return rows[:100], len(rows) > 100


def list_tasks():
    directory = root_directory()
    jobs, excluded = [], set()
    if directory.exists():
        for child in directory.iterdir():
            if not re.fullmatch('[0-9a-f]{32}', child.name) or not child.is_dir() or child.is_symlink():
                continue
            item = describe(child)
            if item:
                jobs.append(item)
                if item['can_stop']:
                    excluded.add(item['pid'])
    jobs.sort(key=lambda item: item['created'], reverse=True)
    rows, truncated = other_processes(excluded)
    return {'jobs': jobs[:200], 'jobs_truncated': len(jobs) > 200,
            'processes': rows, 'processes_truncated': truncated,
            'user': os.environ.get('USER') or str(os.geteuid()),
            'uid': os.geteuid(), 'directory': str(directory), 'now': time.time()}


def start_task(request):
    command = request.get('command')
    if not isinstance(command, str) or not command.strip() or len(command) > 16000 or '\0' in command:
        raise ValueError('请输入有效命令（最多 16000 字符）')
    name = request.get('name', '').strip() or command.strip().splitlines()[0][:80]
    if len(name) > 100:
        raise ValueError('任务名称最多 100 字符')
    cwd = WORK_DIRECTORY
    if not os.path.isabs(cwd) or not Path(cwd).is_dir():
        raise ValueError('/root 工作目录不存在或无法访问')
    cwd = str(Path(cwd).resolve())
    log_path = request.get('log_path', '').strip() or default_log(request)
    if len(log_path) > 4096 or '\0' in log_path or not os.path.isabs(log_path):
        raise ValueError('日志文件须使用远端绝对路径，默认保存在 /tmp')
    log = Path(log_path)
    if not log.parent.is_dir() or not log.name or log.name in ('.', '..'):
        raise ValueError('日志父目录不存在，请填写完整的远端日志文件路径')
    log_path = str(log)
    directory = job_directory(request.get('id'), True)
    try:
        directory.mkdir(mode=0o700)
    except FileExistsError:
        previous = read(directory / 'task.json')
        if previous and all(previous.get(key) == value for key, value in
                            [('command', command), ('cwd', cwd), ('name', name), ('log_path', log_path)]):
            return describe(directory)
        raise ValueError('此任务正在创建或编号已使用，请刷新任务列表')
    meta = {'id': request['id'], 'name': name, 'command': command, 'cwd': cwd,
            'log_path': log_path, 'created': time.time(), 'uid': os.geteuid(), 'boot': boot_id()}
    atomic(directory / 'task.json', meta)
    nohup = shutil.which('nohup')
    if not nohup:
        atomic(directory / 'exit.json', {'state': 'failed', 'error': '远端未安装 nohup', 'ended': time.time()})
        raise ValueError('远端未安装 nohup，无法启动后台任务')
    agent = directory / 'agent.py'
    agent.write_text(AGENT_SOURCE, encoding='utf-8')
    os.chmod(str(agent), 0o600)
    try:
        # Exclusive creation prevents sudo from truncating/following an existing file.
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_CLOEXEC', 0)
        try:
            descriptor = os.open(log_path, flags, 0o600)
        except FileExistsError:
            raise ValueError('日志路径已存在，为避免覆盖请更换文件名')
        with os.fdopen(descriptor, 'ab', buffering=0) as output:
            identity = os.fstat(output.fileno())
            meta['log_identity'] = {'device': identity.st_dev, 'inode': identity.st_ino}
            atomic(directory / 'task.json', meta)
            subprocess.Popen([nohup, sys.executable, '-I', str(agent), '--worker'],
                             cwd=cwd, stdin=subprocess.DEVNULL, stdout=output,
                             stderr=subprocess.STDOUT, start_new_session=True, close_fds=True)
    except Exception as error:
        atomic(directory / 'exit.json', {'state': 'failed', 'error': str(error), 'ended': time.time()})
        raise
    for _ in range(40):
        if (directory / 'run.json').exists() or (directory / 'exit.json').exists():
            break
        time.sleep(0.05)
    return describe(directory)


def stop_task(request):
    directory = job_directory(request.get('id'))
    if not read(directory / 'task.json'):
        raise ValueError('任务不存在')
    run = read(directory / 'run.json')
    info = active(directory, run)
    if not info:
        return describe(directory)
    atomic(directory / 'stop.json', {'requested': time.time(), 'force': request.get('force') is True})
    # Recheck after writing the request: a finished/reused PID is never a target.
    info = active(directory, run)
    if info:
        try:
            os.killpg(info['pid'], signal.SIGKILL if request.get('force') is True else signal.SIGTERM)
        except ProcessLookupError:
            pass
    return describe(directory)


def task_log(request):
    directory = job_directory(request.get('id'))
    if not read(directory / 'task.json'):
        raise ValueError('任务不存在')
    meta = read(directory / 'task.json')
    log = Path(meta.get('log_path') or directory / 'output.log')
    if log.is_symlink():
        raise ValueError('日志路径无效')
    try:
        with log.open('rb') as stream:
            size = stream.seek(0, 2)
            stream.seek(max(0, size - MAX_LOG))
            data = stream.read(MAX_LOG)
    except FileNotFoundError:
        size, data = 0, b''
    return {'id': request['id'], 'text': data.decode('utf-8', 'replace'), 'bytes': size,
            'truncated': size > MAX_LOG, 'path': str(log)}


def worker(directory):
    enter_working_directory()
    stopping = [False]
    signal.signal(signal.SIGHUP, signal.SIG_IGN)
    signal.signal(signal.SIGTERM, lambda *_: stopping.__setitem__(0, True))
    meta = read(directory / 'task.json')
    info = process(os.getpid())
    if not info:
        raise RuntimeError('无法读取任务进程身份')
    atomic(directory / 'run.json', {'pid': info['pid'], 'ticks': info['ticks'], 'boot': boot_id()})
    try:
        if stopping[0] or (directory / 'stop.json').exists():
            rc = -signal.SIGTERM
        else:
            shell = shutil.which('bash') or '/bin/sh'
            child = subprocess.Popen([shell, '-c', meta['command']], cwd=meta['cwd'],
                                     stdin=subprocess.DEVNULL, close_fds=True)
            if stopping[0] or (directory / 'stop.json').exists():
                os.killpg(os.getpgrp(), signal.SIGTERM)
            rc = child.wait()
            # A command may fork background children itself. Keep the owner
            # process alive until its original group has no remaining workers.
            while any((item and item['pid'] != os.getpid() and item['pgid'] == os.getpgrp() and item['state'] != 'Z')
                      for item in (process(p.name) for p in PROC.iterdir() if p.name.isdigit())):
                time.sleep(0.25)
        state = 'stopped' if (directory / 'stop.json').exists() else 'completed' if rc == 0 else 'failed'
        atomic(directory / 'exit.json', {'state': state, 'exit_code': rc, 'ended': time.time()})
    except Exception as error:
        atomic(directory / 'exit.json', {'state': 'failed', 'error': str(error), 'ended': time.time()})


def handle(request):
    if sys.platform != 'linux' or not PROC.is_dir():
        raise ValueError('后台任务目前支持安装了 Python 3 的 Linux 设备')
    if os.geteuid() != 0:
        raise ValueError('后台任务必须以 root 运行，请检查 sudo 权限')
    enter_working_directory()
    action = request.get('action')
    if action == 'prepare':
        return prepare_command(request['command'])
    with registry():
        if action == 'list':
            return list_tasks()
        if action == 'start':
            return start_task(request)
        if action == 'log':
            return task_log(request)
        if action == 'stop':
            return stop_task(request)
        if action == 'clear':
            return clear_tasks(request)
    raise ValueError('未知后台任务操作')


if __name__ == '__main__':
    if len(sys.argv) > 1 and sys.argv[1] == '--worker':
        worker(Path(__file__).resolve().parent)
    else:
        try:
            print(json.dumps({'ok': True, 'data': handle(REQUEST)}, ensure_ascii=False))
        except Exception as error:
            print(json.dumps({'ok': False, 'message': str(error)}, ensure_ascii=False))

"""Run over the existing SSH connection using the NAS Python standard library."""
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import time

ROOT = Path('/root')
PID = Path('/run/wake_io.pid')
PROGRAM = ROOT / '.nas-ssh-wake_io'
FILES = {'plain': 'wake.log', 'evidence': 'evidence.jsonl'}
LIMIT = 1024 ** 3


def regular(path):
    try:
        st = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(st.st_mode):
        raise ValueError('文件类型异常，已拒绝访问 ' + path.name)
    return st


def export_logs(out):
    """Pin both files and their initial lengths before streaming. No NAS staging."""
    from contextlib import ExitStack
    import struct
    import zlib

    with ExitStack() as stack:
        entries = []
        for key in ('plain', 'evidence'):
            path = ROOT / FILES[key]
            st = regular(path)
            if st is None:
                entries.append((None, 0))
                continue
            flags = getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0)
            f = stack.enter_context(open(path, 'rb', opener=lambda p, mode: os.open(p, mode | flags)))
            actual = os.fstat(f.fileno())
            if not os.path.samestat(st, actual) or not stat.S_ISREG(actual.st_mode) or actual.st_nlink != 1:
                raise ValueError('日志文件已改变或存在异常链接')
            entries.append((f, actual.st_size))
        sizes = [size for _, size in entries]
        out.write(b'WAKELOG1\n' + struct.pack('>QQ', *sizes))
        if sum(sizes) > 2 * LIMIT:
            return
        for stream, remaining in entries:
            while remaining:
                size = min(remaining, 256 * 1024)
                data = stream.read(size)
                if len(data) != size:
                    raise ValueError('导出时日志被截断')
                block = zlib.compress(data, 1)
                out.write(struct.pack('>I', len(block)) + block)
                remaining -= size


def version_key(build):
    return tuple(int(part) for part in build.split('.'))


def identify(path, spec, live=False, display_only=False):
    # Never run an unrecognised program to ask it for a version. Embedded text
    # on its own is only a hint, never permission to replace or run a file.
    try:
        st = path.stat() if live else path.lstat()
    except FileNotFoundError:
        return 'missing', '', ''
    if (not spec or not stat.S_ISREG(st.st_mode) or not 0 < st.st_size <= 16 << 20 or
            (not display_only and (st.st_uid != 0 or st.st_mode & 0o022 or not st.st_mode & 0o100))):
        return 'unknown', '', ''
    with path.open('rb') as f:
        if not os.path.samestat(st, os.fstat(f.fileno())):
            raise ValueError('程序文件已改变，请刷新')
        data = f.read(st.st_size+1)
    sha = hashlib.sha256(data).hexdigest()
    for build, digest in spec['known'].items():
        if digest == sha:
            state = 'current' if sha == spec['sha'] else (
                'older' if version_key(build) < version_key(spec['build']) else 'newer')
            return state, build, sha
    marker = re.search(rb'WAKE_IO_BUILD=([0-9]{1,6}(?:\.[0-9]{1,6}){3});SCHEMA=[0-9]{1,4};',data)
    if marker and version_key(marker[1].decode()) > version_key(spec['build']):
        return 'newer_hint', marker[1].decode(), sha
    return 'unknown', '', sha


def uptime_ms():
    return int(float(Path('/proc/uptime').read_text().split()[0])*1000)


def resume_deadline(args, born):
    # Resume only a known client launch. Never replay flags from /proc.
    if (len(args) not in (10,12) or args[1:5] != ['start','-out',str(ROOT),'-duration'] or
            args[6:10] != ['-on-full','stop','-max-mb','1024']):
        return 0
    m = re.fullmatch(r'([1-9][0-9]{0,8})(ms|s|m|h)',args[5])
    if not m:
        return 0
    duration = int(m[1])*{'ms':1,'s':1000,'m':60000,'h':3600000}[m[2]]
    deadline = born + min(172800000,duration)
    if len(args)==12:
        if args[10]!='-until-ms' or not re.fullmatch('[0-9]{1,15}',args[11]):
            return 0
        deadline = min(deadline,uptime_ms()+int(args[11])-int(time.time()*1000))
    return deadline


def standalone_options(argv, born):
    # Recognise a small, explicit subset. Never replay arbitrary /proc arguments.
    args = list(argv[1:])
    if args[:1] == ['start']:
        args.pop(0)
    options = {}
    while args:
        arg = args.pop(0)
        if arg.startswith('-'):
            name, sep, value = arg.partition('=')
            if name not in ('-out', '-duration', '-disks') or (not sep and not args):
                return 0, ''
            if not sep:
                value = args.pop(0)
        else:
            name, value = '-disks', arg
        if name in options:
            return 0, ''
        options[name] = value
    disks = options.get('-disks', 'auto')
    if (not argv or options.get('-out', str(ROOT)) != str(ROOT) or len(disks)>512 or
            not re.fullmatch(r'auto|(?:sd|vd|xvd)[a-z]+(?:,(?:sd|vd|xvd)[a-z]+)*', disks)):
        return 0, ''
    duration = options.get('-duration', '0')
    if duration == '0':
        return born + 172800000, disks
    match = re.fullmatch(r'([1-9][0-9]{0,8})(ms|s|m|h)', duration)
    if not match:
        return 0, ''
    ms = int(match[1])*{'ms':1,'s':1000,'m':60000,'h':3600000}[match[2]]
    return born + min(ms, 172800000), disks


def running(spec):
    empty = dict(run='', owned=False, active_build='', elapsed=0, deadline=0,
                 standalone='', standalone_sha='', disk_sha='', replaced=False, disks='')
    st = regular(PID)
    if not st:
        return empty
    unknown = dict(empty, run='unknown')
    if st.st_size > 4096 or st.st_uid != 0 or st.st_mode & 0o022:
        return unknown
    proc = None
    try:
        pid,ticks,out = PID.read_text().strip().split(' ',2)
        if not pid.isdigit() or int(pid)<2 or not ticks.isdigit():
            return unknown
        proc = Path('/proc')/pid
        fields = (proc/'stat').read_text().rsplit(')',1)[1].split()
        if fields[19] != ticks:
            return empty
        born = int(ticks)*1000//os.sysconf('SC_CLK_TCK')
        state,build,sha = identify(proc/'exe',spec,live=True)
        live = dict(empty, run=pid+'-'+ticks, active_build=build, elapsed=max(0,(uptime_ms()-born)//1000))
        if state not in ('older','current') or out != str(ROOT):
            return live
        args = (proc/'cmdline').read_bytes().decode('utf8','replace').rstrip('\0').split('\0')
        if PROGRAM.is_file() and os.path.samefile(proc/'exe',PROGRAM):
            disks = 'auto'
            if args[-2:-1] == ['-disks']:
                _, disks = standalone_options([args[0], *args[-2:]], born)
                args = args[:-2]
            return dict(live, owned=True, disks=disks, deadline=resume_deadline(args,born) if disks else 0)
        for name in ('wake_io.'+spec['suffix'], 'wake_io'):
            path = ROOT/name
            if not path.is_file():
                continue
            same = os.path.samefile(proc/'exe',path)
            # Atomic replacement leaves the old executable accessible via /proc.
            # Only accept the kernel's exact original path and a trusted replacement.
            if not same and os.readlink(proc/'exe') != str(path)+' (deleted)':
                continue
            disk_state,_,disk_sha = identify(path,spec)
            if disk_state not in ('older','current') or (same and sha!=disk_sha):
                continue
            deadline, disks = standalone_options(args, born)
            return dict(live, standalone=name, standalone_sha=sha, disk_sha=disk_sha,
                        replaced=not same, deadline=deadline, disks=disks)
        return live
    except FileNotFoundError:
        return empty if not PID.exists() or (proc is not None and not proc.exists()) else unknown
    except (IndexError, ValueError, OSError):
        return unknown


def probe(spec,arch):
    sizes = {}
    for key,name in FILES.items():
        st = regular(ROOT/name)
        sizes[key] = st.st_size if st else 0
    state,build,sha = identify(PROGRAM,spec)
    live = running(spec)
    active = bool(live['run'])
    if state not in ('older','current') or live['active_build'] != build:
        live['owned'] = False
    # A standalone CLI file is never a target of a client upgrade.
    manual, manual_files = [], []
    can_review = state=='current'
    if spec:
        for name in ('wake_io.'+spec['suffix'],'wake_io'):
            kind,ver,_ = identify(ROOT/name,spec)
            if kind=='missing':
                continue
            if kind=='unknown':
                _,ver,_ = identify(ROOT/name,spec,display_only=True)
            can_review = can_review or kind=='current'
            manual_files.append(dict(name=name,build=ver,state=kind))
            if kind in ('current','older','newer'):
                manual.append(name+' · '+ver)
    idle_file={}
    if spec and not active and state=='missing' and manual_files:
        ready=next((f for f in manual_files if f['state']=='current'),None)
        if not ready and all(f['state']=='older' for f in manual_files):ready=manual_files[0]
        if ready:idle_file=dict(ready,sha=spec['known'][ready['build']])
    resumable = live['deadline']>0 and live['deadline']>uptime_ms()+1000 and sum(sizes.values())+4096 < LIMIT
    migrate = bool(live['standalone']) and state=='missing'
    return dict(ok=True, arch=arch, supported=bool(spec), installed=state=='current', running=active,
                state=state, build=build, bundled=spec['build'] if spec else '', digest=sha,
                conflict=state in ('unknown','newer','newer_hint'), manual=manual, manual_files=manual_files, idle_file=idle_file,
                can_upgrade=state=='older' and (not active or (live['owned'] and resumable)),
                can_review=can_review, can_migrate=migrate, migrate_resume=migrate and resumable,
                sizes=sizes,total=sum(sizes.values()),limit=LIMIT,**live)


def invoke(path,args,pass_fds=()):
    proc = subprocess.run([str(path)]+args, cwd=str(ROOT), stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=35, pass_fds=pass_fds,
        env={'PATH':'/usr/sbin:/usr/bin:/sbin:/bin','HOME':str(ROOT)})
    if proc.returncode:
        raise ValueError('执行未完成，请刷新检查。'+proc.stdout.decode('utf8','replace')[-200:])
    return proc.stdout.strip()


def verify_build(path,spec):
    if identify(path,spec)[0] != 'current':
        raise ValueError('程序写入校验失败')
    expected = 'WAKE_IO_BUILD=%s;SCHEMA=%s; %s' % (spec['build'],spec['schema'],
                 'amd64' if spec['suffix']=='x86' else 'arm64')
    if invoke(path,['--version']) != expected.encode('ascii'):
        raise ValueError('程序版本或架构检查失败')


def receive(spec,marker):
    stream = sys.stdin.buffer
    for _ in range(2):
        if stream.readline(8192).strip() == marker.encode('ascii'):
            break
    else:
        raise ValueError('未识别到上传数据')
    blob = base64.b64decode(stream.readline(spec['size']*2).strip(),validate=True)
    if len(blob)!=spec['size'] or hashlib.sha256(blob).hexdigest()!=spec['sha']:
        raise ValueError('远端校验失败，未更改已有程序')
    return blob


def start_monitor(spec,arch,deadline=0,restore_sha=None,disks='auto'):
    info=probe(spec,arch)
    allowed = (info['state']=='older' and info['digest']==restore_sha) if restore_sha else info['installed']
    if info['running'] or not allowed:
        raise ValueError('运行实例或文件已变化，未启动')
    duration,extra='48h',[]
    if deadline:
        left=deadline-uptime_ms()
        if left<=1000 or info['total']+4096>=LIMIT:
            raise ValueError('已到原时限或容量不足，监测保持停止')
        duration=str(left)+'ms'
        if not restore_sha:
            extra=['-until-ms',str(int(time.time()*1000)+left)]
    if info['total']>=LIMIT:
        raise ValueError('已有日志达到 1 GiB')
    if disks != 'auto':
        extra.extend(['-disks',disks])
    invoke(PROGRAM,['start','-out',str(ROOT),'-duration',duration,'-on-full','stop','-max-mb','1024']+extra)
    result=probe(spec,arch)
    if not result['owned'] or result['digest']!=info['digest']:
        raise ValueError('无法确认监测已启动，请刷新状态')
    return result


def check_idle_file(info,params,state):
    item=info.get('idle_file') or {}
    if (info['running'] or info['state']!='missing' or item.get('state')!=state or
            item.get('name')!=params.get('filename') or item.get('sha')!=params.get('expected')):
        raise ValueError('独立文件已变化，请重新检测')
    return item['name']


def start_independent(spec,arch,info,params):
    name=check_idle_file(info,params,'current')
    if info['total']>=LIMIT:raise ValueError('已有日志达到 1 GiB')
    with (ROOT/name).open('rb') as f:
        fd=f.fileno();pinned=Path('/proc/self/fd')/str(fd)
        if identify(pinned,spec,live=True)[0]!='current':raise ValueError('独立文件已更换')
        check_idle_file(probe(spec,arch),params,'current')
        invoke(pinned,['start','-out',str(ROOT)],pass_fds=(fd,))
    result=probe(spec,arch)
    if result['standalone']!=name or result['standalone_sha']!=spec['sha'] or result['replaced']:
        raise ValueError('独立版启动结果未确认，请刷新')
    return result


def stop_monitor(spec,arch,info,manual=False):
    current=probe(spec,arch)
    if manual:
        if (not current['standalone'] or any(current[k]!=info[k] for k in
                ('run','standalone','standalone_sha','disk_sha','replaced','active_build','deadline','disks'))):
            raise ValueError('独立版实例已改变，未发送停止请求')
        # Pin the verified running inode. Even when the filename now points to
        # another build, the CLI's own start-time and SameFile checks still apply.
        program=Path('/proc')/current['run'].split('-')[0]/'exe'
    else:
        if not current['owned'] or current['run']!=info['run'] or current['digest']!=info['digest']:
            raise ValueError('运行实例已改变，未发送停止请求')
        program=PROGRAM
    if manual:
        with program.open('rb') as handle:
            fd = handle.fileno()
            pinned = Path('/proc/self/fd')/str(fd)
            if (identify(pinned,spec,live=True)[2]!=current['standalone_sha'] or
                    running(spec)['run']!=current['run']):
                raise ValueError('独立版进程已改变，未发送停止请求')
            invoke(pinned,['stop'],pass_fds=(fd,))
    else:
        invoke(program,['stop'])
    if running(spec)['run']:
        raise ValueError('未确认监测已停止，请刷新状态')


def migrate(spec,arch,info,tmp):
    # Install exclusively before stopping the CLI. Never rename, overwrite or
    # remove the independent executable, even on failure.
    if not info['can_migrate']:
        raise ValueError('独立版状态已改变，请刷新')
    os.link(tmp,PROGRAM)
    try:
        verify_build(PROGRAM,spec)
        stop_monitor(spec,arch,info,manual=True)
    except (OSError,ValueError,subprocess.TimeoutExpired):
        if os.path.samestat(tmp.stat(),PROGRAM.lstat()):
            PROGRAM.unlink()
        raise
    result = probe(spec,arch)
    if info['migrate_resume']:
        try:
            result = start_monitor(spec,arch,info['deadline'],disks=info['disks'])
        except (OSError,ValueError,subprocess.TimeoutExpired) as exc:
            raise ValueError('已保留独立版并安装新版，未确认续跑，请刷新状态。'+str(exc)) from exc
    return dict(result,resumed=info['migrate_resume'])


def upgrade(spec,arch,info,tmp):
    # Use an exclusive hard link as the rollback point. It and the staged
    # executable share the destination filesystem. Logs are append-only.
    backup=ROOT/(tmp.parent.name+'.previous')
    deadline=info['deadline'] if info['running'] else 0
    if not info['can_upgrade'] or (info['running'] and not deadline):
        raise ValueError('旧版状态不允许升级，请刷新')
    os.link(PROGRAM,backup)
    replaced=stopped=keep=False
    try:
        if identify(backup,spec)!=('older',info['build'],info['digest']):
            raise ValueError('原程序已改变，取消升级')
        if info['running']:
            stop_monitor(spec,arch,info)
            stopped=True
        if (running(spec)['run'] or not os.path.samefile(backup,PROGRAM) or
                identify(PROGRAM,spec)[2]!=info['digest']):
            raise ValueError('程序或运行状态已改变，取消升级')
        staged=tmp.stat()
        os.replace(tmp,PROGRAM)
        replaced=True
        verify_build(PROGRAM,spec)
        result=probe(spec,arch)
        if stopped:
            result=start_monitor(spec,arch,deadline,disks=info['disks'])
        return dict(result,resumed=stopped)
    except (ValueError,OSError,subprocess.TimeoutExpired) as exc:
        if not replaced and not stopped:
            raise
        try:
            if running(spec)['run'] or (replaced and not os.path.samestat(staged,PROGRAM.lstat())):
                raise ValueError('目标已变化')
            if identify(backup,spec)[2]!=info['digest']:
                raise ValueError('备份校验失败')
            if replaced:
                os.replace(backup,PROGRAM)
            if identify(PROGRAM,spec)[2]!=info['digest']:
                raise ValueError('原程序已改变')
        except (ValueError,OSError) as problem:
            keep=True
            raise ValueError('升级结果待核实，请刷新。请检查原版备份 '+str(backup)) from problem
        note='已恢复原版，监测保持停止。'
        if stopped:
            try:
                start_monitor(spec,arch,deadline,restore_sha=info['digest'],disks=info['disks'])
                note='已恢复原版并按剩余时限继续监测。'
            except (ValueError,OSError,subprocess.TimeoutExpired):
                note='已恢复原版，未确认续跑，请刷新状态。'
        raise ValueError('升级未完成，'+note+str(exc)) from exc
    finally:
        if not keep and backup.exists():
            backup.unlink()


def deploy(spec,arch,params,info):
    updating=params['action']=='upgrade'
    migrating=params['action']=='migrate'
    if migrating:
        if (not info['can_migrate'] or info['standalone_sha']!=params.get('expected') or
                info['migrate_resume']!=params.get('resume')):
            raise ValueError('独立版校验值或续跑条件已改变，请重新检测')
    elif updating:
        if not info['can_upgrade'] or info['digest']!=params.get('expected'):
            raise ValueError('旧版校验值或运行状态已改变，请重新检测')
    elif params['action']=='update_manual':
        check_idle_file(info,params,'older')
    elif info['running'] or info['state']!='missing' or info.get('manual_files'):
        raise ValueError('监测正在运行或目标文件冲突，未覆盖已有程序')
    blob=receive(spec,params['marker'])
    with tempfile.TemporaryDirectory(dir=str(ROOT),prefix='.wake-stage-') as folder:
        tmp=Path(folder)/'wake_io'
        with tmp.open('xb') as f:
            f.write(blob)
            f.flush()
            os.fchmod(f.fileno(),0o700)
            os.fsync(f.fileno())
        verify_build(tmp,spec)
        current=probe(spec,arch)
        if any(current[k]!=info[k] for k in ('run','digest','state','owned',
                'standalone','standalone_sha','disk_sha','replaced','migrate_resume','disks')):
            raise ValueError('上传期间目标已改变，已取消操作')
        if params['action']=='update_manual':check_idle_file(current,params,'older')
        if params['action']=='install' and current.get('manual_files'):
            raise ValueError('检测到独立版，已取消注入')
        if migrating:
            return migrate(spec,arch,current,tmp)
        if updating:
            return upgrade(spec,arch,current,tmp)
        os.link(tmp,PROGRAM)
        return probe(spec,arch)


def local_names():
    found = {}
    try:
        with open('/etc/passwd', encoding='utf-8', errors='replace') as f:
            for line in f:
                parts = line.split(':')
                if len(parts) != 7 or not parts[2].isdigit():
                    continue
                uid, name = parts[2], parts[0]
                if not name or not name.isprintable() or len(name.encode('utf-8')) > 128 or re.search(r'[|（）\ufffd]', name):
                    name = ''
                found[uid] = name if uid not in found or found[uid] == name else ''
    except OSError:
        return {}
    return found


# Keep the raw log for diagnosis. Only explicit commands and app-centre audit
# entries belong in the operator timeline, even when reading older monitors.
CHANGE_TAGS = {'[服务启停] ': 'service', '[应用中心] ': 'app'}
COMMAND_CHANGE = re.compile(r'\[服务启停\] systemctl (?:start|stop|restart) [\w@.:-]{1,255}\.service · 命令记录，结果以系统状态为准')
APP_CHANGE = re.compile(r'\[应用中心\] (?:已启用|已停用|启动失败|停止失败) · [^\r\n]{1,300} · 操作日志')
NEARBY_PREFIX = re.compile(r'^\d\d:\d\d:\d\d\.\d{3} · 首笔前 \d{1,2}\.\d 秒 · ')


def change_origin(msg):
    if COMMAND_CHANGE.fullmatch(msg):return 'sudo'
    if APP_CHANGE.fullmatch(msg):return 'log_serv'
    return ''


def entry(text, names, data=None):
    # Never return raw sample arrays, request arguments, paths, or trace lines.
    text = text.strip()[:4096]
    stamp = text[:23]
    if not re.match(r'^\d{4}-\d\d-\d\d[ T]\d\d:\d\d:\d\d', stamp):
        return None
    msg = text[24:]
    disk = re.search(r'\[((?:sd|vd|xvd)[a-z]+|nvme\d+n\d+|mmcblk\d+)\]', msg)
    for tag,category in CHANGE_TAGS.items():
        if msg.startswith(tag):
            if not change_origin(msg):return None
            return dict(time=stamp,kind=category,disk='',text=msg[len(tag):][:400],user='')
    if '] 确认唤醒' in msg:
        kind = 'wake'
    elif '进入待机' in msg or '已知状态为待机' in msg:
        kind = 'sleep'
    elif '监控已启动' in msg or '监控已停止' in msg or '停止采集' in msg:
        kind = 'run'
    else:
        kind = 'clue'
    parts = msg.split(' | ')
    who = ''
    uid_match = re.search(r' \| UID ([1-9]\d{0,9})(?:（([^（）\r\n]{1,128})）)?$', msg)
    uid, recorded = uid_match.groups() if uid_match else ('', '')
    if isinstance(data, dict) and 'trigger_uid' in data:
        captured = str(data['trigger_uid'])
        if re.fullmatch('[1-9][0-9]{0,9}', captured) and (not uid or uid == captured):
            uid = captured
            recorded = data.get('trigger_username') or recorded
        else:
            uid = ''
    if kind == 'wake' and uid:
        who = 'UID ' + uid
        if not isinstance(recorded, str) or not recorded.isprintable() or len(recorded) > 128 or re.search('[|（）]', recorded):
            recorded = ''
        if recorded:
            who += '（' + recorded + '）'
        elif names.get(uid):
            who += '（' + names[uid] + '，当前映射）'
    if kind == 'wake' and len(parts) >= 3 and parts[2].startswith('原因：'):
        msg = parts[1] + ' · ' + parts[2][3:]
    else:
        msg = ' | '.join(p for p in parts if not re.search(r'UID|用户归属|客户端线索', p))
    if disk:
        msg = re.sub(r'^(\[[^\]]+\] )?' + re.escape(disk[0]) + r'\s*', r'\1', msg, count=1)
    item = dict(time=stamp, kind=kind, disk=disk.group(1) if disk else '', text=msg[:600], user=who)
    if kind=='wake' and not data and len(parts)>=3 and parts[2].startswith('原因：'):
        for label in ('操作人','目标','首轮：','后续：'):
            match=next((part for part in parts if part.startswith(label)), '')
            if match:
                item[{'操作人':'user','目标':'target','首轮：':'lead','后续：':'later'}[label]]=match[:260]
    if data and isinstance(data, dict) and kind in ('wake','clue'):
        annotate(item,data,names)
    return item


def account_label(name,uid,names):
    if not isinstance(name,str) or not re.fullmatch(r'[\w.@-]{1,64}',name):
        return ''
    if re.fullmatch(r'[1-9]\d{0,9}',str(uid)):
        return 'UID '+str(uid)+'（'+name+'）'
    ids=[k for k,v in names.items() if v==name]
    if len(ids)==1 and ids[0]!='0':
        return 'UID '+ids[0]+'（'+name+'，当前映射）'
    return name


def annotate(item,data,names):
    at=str(data.get('first_activity',''))
    event=str(data.get('id',''))
    if item['kind']=='wake' and re.fullmatch(r'[a-f0-9]{8,16}-\d+',event) and re.fullmatch(r'20\d\d-\d\d-\d\dT[0-9:.+-]+Z?',at):
        item['burst']=event.split('-')[0]+'@'+at
        item['event']=event
    item['first']=at[11:23]
    nearby=data.get('nearby_changes')
    if isinstance(nearby,list) and item['kind']=='wake':
        item['nearby']=[v for v in nearby[:6] if isinstance(v,str) and len(v)<=400 and v.isprintable()
                        and change_origin(NEARBY_PREFIX.sub('',v))]
    storage=data.get('storage')
    if isinstance(storage,dict) and isinstance(storage.get('evidence'),list):
        item['storage']=[v[:240] for v in storage['evidence'][:24] if isinstance(v,str) and v.isprintable()]
    op=data.get('operation')
    if isinstance(op,dict) and item['kind']=='wake' and not data.get('partial') and op.get('action') in ('禁用用户','启用用户','修改用户信息'):
        actor=account_label(op.get('actor'),op.get('actor_uid',''),names)
        target=account_label(op.get('target'),op.get('target_uid',''),names)
        if actor and target:
            pid=op.get('control_pid')
            item.update(text='控制面板 · '+op['action'],user='操作人 '+actor,target='目标 '+target,
                        control='ctl_serv.service'+(' (PID '+str(pid)+')' if isinstance(pid,int) and pid>1 else ''),
                        timeline=[label+' '+str(op[key])[11:23] for key,label in [('request_at','请求'),('broadcast_at','ModifyUser 广播'),('audit_at','操作成功')] if op.get(key)])
    attrs=data.get('attribution')
    if not isinstance(attrs,list):
        return
    item['detail']=[]
    for a in attrs[:12]:
        if not isinstance(a,dict):continue
        initial=a.get('first_sample'); exact=isinstance(initial,dict)
        ps=a.get('first_processes' if exact else 'processes') or []
        if not isinstance(ps,list):ps=[]
        parent=bool(a.get('aggregate'))
        if parent and not ps:continue
        role='会话线索' if parent else '首轮' if at and at==a.get('first') else '后续' if at and a.get('first') else '相关'
        amounts=initial if exact else a
        processes=[]
        for proc in ps[:4]:
            if not isinstance(proc,dict):continue
            label=str(proc.get('comm',''))[:40]+' (PID '+str(proc.get('pid',''))[:12]+')'
            if proc.get('new_pid'):label+=' 新进程'
            if re.fullmatch('[1-9][0-9]{0,9}',str(proc.get('scope_uid',''))):label+=' 会话 UID '+str(proc['scope_uid'])
            processes.append(label)
        item['detail'].append(dict(unit=str(a.get('unit',''))[:80],first=str(a.get('first',''))[11:23],
            read=str(amounts.get('read_bytes',0))[:20],write=str(amounts.get('write_bytes',0))[:20],
            role=role,exact=exact,processes=processes))


def review_cases(cases,spec):
    # Use only a catalogued, root-owned binary. No installation, log writes,
    # pidfile, shell, or path derived from the browser or an event.
    if not spec:raise ValueError('此架构不支持本页复核')
    for path in (PROGRAM,ROOT/('wake_io.'+spec['suffix']),ROOT/'wake_io'):
        if identify(path,spec)[0]!='current':continue
        with path.open('rb') as f:
            fd=f.fileno();pinned=Path('/proc/self/fd')/str(fd)
            if identify(pinned,spec,live=True)[0]!='current':break
            payload=json.dumps(cases,ensure_ascii=False,separators=(',',':')).encode()
            if len(payload)>8<<20:raise ValueError('本页证据过大，原报告已保留')
            proc=subprocess.run([str(pinned),'review-page'],cwd='/',input=payload,pass_fds=(fd,),
                stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=30,env={'PATH':'/usr/bin:/bin'})
            if proc.returncode or len(proc.stdout)>8<<20:raise ValueError('复核未完成，原报告已保留')
            results=json.loads(proc.stdout)
            if not isinstance(results,list) or len(results)!=len(cases):raise ValueError('复核结果不完整')
            return results
    raise ValueError('请先注入或升级监测程序，再复核历史证据')


def review_page(rows,items,spec,names):
    if not items:return 0
    results=review_cases([case for _,case in items],spec)
    reviewed=0
    for (index,case),result in zip(items,results):
        if not isinstance(result,dict) or result.get('id')!=case['id']:
            raise ValueError('复核事件不匹配，请刷新报告')
        if not result.get('message'):continue
        row=rows[index]
        row['reviewed']=True
        reviewed+=1
        if not result.get('operation') and not row.get('user') and not row.get('detail'):
            new=entry(row['time']+' '+result['message'],names)
            if new:row['text']=new['text']
        annotate(row,dict(result,first_activity=case.get('first_activity',''),partial=case.get('partial')),names)
    return reviewed


PAGE_SIZE = 100
SCAN_BYTES = 8 << 20
SCAN_RECORDS = 16000


def report_row(line, source, names, pending=None, index=0):
    # None = intentionally hidden, False = damaged, True = count only.
    if not line or line.startswith(b'{"kind":"io",'):
        return None
    if len(line) > 4 << 20:
        return False
    try:
        data = None
        if source == 'evidence':
            rec = json.loads(line)
            if rec.get('kind') == 'io':
                return None
            stamp = rec['time'][:23].split('+')[0].replace('T',' ')[:19]
            frac = re.search(r'\.(\d+)', rec['time'])
            text = stamp + '.' + ((frac.group(1) if frac else '')+'000')[:3] + ' ' + rec['message']
            data = rec.get('data') if rec.get('kind') == 'event' else None
        else:
            text = line[:16384].decode('utf-8','replace')
        # Apply the same rule before counting, indexing or returning a row.
        # Structured sources, if present, must agree with the human log marker.
        msg=text.strip()[24:]
        if msg.startswith(tuple(CHANGE_TAGS)) or (source=='evidence' and rec.get('kind') in ('service','app')):
            origin=change_origin(msg)
            if not origin:return None
            if source=='evidence':
                detail=rec.get('data')
                if isinstance(detail,dict) and detail.get('source',origin)!=origin:return None
        if names is None:
            return bool(re.match(r'^\d{4}-\d\d-\d\d[ T]\d\d:\d\d:\d\d', text.strip()[:23]))
        row=entry(text,names,data)
        if pending is not None and row and row['kind']=='wake' and isinstance(data,dict) and data.get('id') and not data.get('operation') and not data.get('partial'):
            pending.append((index,{key:data[key] for key in ('id','disk','status','standby','wakeup','first_activity','last_activity','physical_total','group_totals','samples','partial','nearby_changes') if key in data}))
        return row or False
    except (ValueError, TypeError, AttributeError, KeyError, IndexError, RecursionError):
        return False


def snapshot(f, source, identity):
    st = os.fstat(f.fileno())
    size = st.st_size
    if identity:
        try:
            size = int(identity.split('-')[2],16)
        except (IndexError, ValueError):
            raise ValueError('日志已更换，请刷新报告')
        if size > st.st_size:
            raise ValueError('日志已截断，请刷新报告')
    # The old tail must still exist at its original offset, even after a
    # truncate-and-refill on the same inode. Appends do not affect the key.
    f.seek(max(0,size-1024))
    tail = hashlib.sha256(source.encode()+f.read(min(size,1024))).hexdigest()[:16]
    key = '%x-%x-%x-%s' % (st.st_dev, st.st_ino, size, tail)
    if identity and identity!=key:
        raise ValueError('日志已更换，请刷新报告')
    return size, key


def page(source, cursor, identity, mode='', count=0, review=False, spec=None):
    # Index in bounded passes. Each offset points just beyond the newest
    # visible record of its page. Only the first page contains row data while
    # indexing. Later jumps request a single page from the same snapshot.
    indexing = mode=='index' or (not mode and not cursor)
    path = ROOT / FILES[source]
    st = regular(path)
    if not st:
        raise ValueError('未找到日志，请刷新设备状态')
    with path.open('rb') as f:
        if not os.path.samestat(st, os.fstat(f.fileno())) or (cursor and not identity):
            raise ValueError('日志已更换，请刷新报告')
        size, key = snapshot(f, source, identity)
        end = cursor or size
        if end>size:
            raise ValueError('日志已更换，请刷新报告')
        start = max(0, end-SCAN_BYTES-1)
        f.seek(start)
        buf = f.read(end-start)
        if len(buf)!=end-start:
            raise ValueError('日志已截断，请刷新报告')
    lo = 0 if not start else buf.find(b'\n')+1
    if start and not lo:
        lo = len(buf)  # overlong line, discard a fragment and continue
    names = local_names() if count<PAGE_SIZE else None
    rows, offsets, skipped = [], [], 0
    pos = len(buf)
    if end<size and not buf.endswith(b'\n'):
        pos = max(lo, buf.rfind(b'\n')+1)
    pending=[] if review and mode=='page' and source=='evidence' else None
    scanned = 0
    next_page = 0
    while pos > lo and scanned < SCAN_RECORDS:
        prev = max(lo, buf.rfind(b'\n',lo,pos-1)+1)
        line = buf[prev:pos].rstrip(b'\r\n')
        row = report_row(line,source,names if count<PAGE_SIZE else None,pending,len(rows))
        scanned += 1
        if row:
            if count%PAGE_SIZE == 0:
                offsets.append(start+pos)
            if count<PAGE_SIZE:
                rows.append(row)
            count += 1
            if count==PAGE_SIZE:
                next_page = start+prev
                if not indexing:
                    pos = prev
                    break
        elif row is False:
            skipped += 1
        pos = prev
    more = start+pos if pos<len(buf) else start
    if not indexing and count>=PAGE_SIZE:
        more = 0
    reviewed=review_page(rows,pending,spec,names) if pending else 0
    return dict(rows=rows, reviewed=reviewed, cursor=next_page, identity=key, skipped=skipped, source=source,
                offsets=offsets, total=count, more=more, pages=(count+PAGE_SIZE-1)//PAGE_SIZE)


# Power queries are limited to directly attached rotational ATA disks. No SMART,
# partition reads, mount scans or USB bridges. Every mutation revalidates diskseq.
BLOCK=Path('/sys/block')
IDLE_LOG=Path('/var/ugreen/log/storage_serv_diskidle.slog')
DEVICES=Path('/dev')
IDLE_RECORD=re.compile(rb'(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)(?:\.(\d+))?.*?disk /dev/(sd[a-z]{1,3}) status is (standby|wakeup)\b')


def attach_sleep_times(disks):
    # Log timestamps are for display only. Never change live power or eligibility.
    waiting={d['name']:d for d in disks if d['state']=='sleep'}
    if not waiting:return
    try:
        boot=time.time_ns()//1_000_000-uptime_ms()
        st=regular(IDLE_LOG)
        if not st:return
        flags=getattr(os,'O_NOFOLLOW',0)|getattr(os,'O_NONBLOCK',0)
        with open(IDLE_LOG,'rb',opener=lambda p,mode:os.open(p,mode|flags)) as log:
            if not os.path.samestat(st,os.fstat(log.fileno())):return
            offset=max(0,st.st_size-131072)
            log.seek(offset)
            lines=log.read(st.st_size-offset).split(b'\n')
    except (OSError,ValueError,IndexError,OverflowError):return
    # Prefer the last complete record. A wake invalidates all earlier sleeps,
    # including when the next standby has not yet reached the log.
    for line in reversed(lines[1 if offset else 0:-1]):
        if not waiting:break
        if b' status is ' not in line or len(line)>4096:continue
        m=IDLE_RECORD.search(line)
        if not m:continue
        name=m[3].decode('ascii');disk=waiting.pop(name,None)
        if not disk:continue
        try:
            stamp=m[1].decode('ascii')
            seconds=time.mktime(time.strptime(stamp,'%Y-%m-%d %H:%M:%S'))
            at=int(seconds)*1000+int(((m[2] or b'')+b'000')[:3])
            # Reject history from a previous boot or a reused /dev/sdX.
            created=(DEVICES/name).stat().st_mtime_ns//1_000_000
            if not max(boot,created)<=at<=disk['sample_ms']:continue
            if m[4]==b'standby':disk.update(sleep_ms=at,sleep_at=stamp)
            else:disk['last_wake_ms']=at
        except (OSError,ValueError,OverflowError):continue

def sys_text(path):
    try:return path.read_text(encoding='ascii',errors='replace').strip()
    except OSError:return ''


def hdparm_path():
    for name in ('/usr/sbin/hdparm','/sbin/hdparm','/usr/bin/hdparm','/bin/hdparm'):
        try:st=os.stat(name)
        except OSError:continue
        if st.st_uid==0 and not st.st_mode&0o022 and stat.S_ISREG(st.st_mode) and os.access(name,os.X_OK):return name
    return ''


def power_state(output):
    # A literal "unknown" is a valid hdparm reply. Do not grant the same
    # permission for an error, missing output, or conflicting status lines.
    lines=re.findall(r'(?im)^[ \t]*drive state is:[ \t]*([^\r\n]*)',output)
    if len(lines)==1:
        state=lines[0].strip().lower()
        if state in ('standby','sleep','sleeping'):return 'sleep'
        if state in ('active/idle','active','idle'):return 'awake'
        if state=='unknown':return 'unknown'
    raise ValueError('无法识别硬盘电源状态')


def disk_key(dev):
    name=dev.name
    if not re.fullmatch(r'sd[a-z]{1,3}',name):return ''
    seq=sys_text(dev/'diskseq');size=sys_text(dev/'size');num=sys_text(dev/'dev')
    boot=sys_text(Path('/proc/sys/kernel/random/boot_id'))
    if not boot or not seq.isdecimal() or not num or not size.isdecimal() or int(size)<=0:return ''
    link=str(dev.resolve())
    if '/usb' in link or sys_text(dev/'removable')!='0' or sys_text(dev/'queue/rotational')!='1' or sys_text(dev/'device/type')!='0':return ''
    if not (sys_text(dev/'device/vendor')=='ATA' or re.search(r'/ata[0-9]+/',link)):return ''
    return hashlib.sha256('|'.join((boot,link,name,seq,num,size)).encode()).hexdigest()


def sleep_blocker(dev):
    # Follow partitions and holders to reject OS disks, active RAID maintenance
    # and degraded arrays. A normal mounted data volume is not unmounted.
    mounts=sys_text(Path('/proc/self/mountinfo')).splitlines()
    system={p[2] for p in map(str.split,mounts) if len(p)>5 and p[4] in ('/','/boot','/boot/efi','/usr','/var','/root','/overlay','/rom','/sysroot')}
    swap={p[0] for p in map(str.split,sys_text(Path('/proc/swaps')).splitlines()[1:]) if p}
    if not mounts:return '系统盘信息不可用'
    try:
        todo=[dev]+[q for q in dev.iterdir() if (q/'partition').is_file()];seen=set()
        while todo:
            node=todo.pop()
            if node.name in seen:continue
            seen.add(node.name)
            if len(seen)>96:return '设备关系过多'
            number=sys_text(node/'dev')
            if not number:return '设备关系已变化'
            if number in system or '/dev/'+node.name in swap:return '系统或交换盘'
            if (node/'md').is_dir():
                action=sys_text(node/'md/sync_action');degraded=sys_text(node/'md/degraded')
                if action not in ('idle','') or degraded not in ('0',''):return '阵列维护中或已降级'
                if not action and sys_text(node/'md/level') not in ('raid0','linear'):return '阵列状态未知'
            todo.extend((node/'holders').iterdir())
        stats=sys_text(dev/'stat').split()
        if len(stats)<9 or stats[8]!='0':return '有读写或状态不明'
    except OSError:return '设备关系不可用'
    return ''


def disk_command(dev,key,op):
    binary=hdparm_path()
    if op not in ('-C','-y') or not binary or not key or disk_key(dev)!=key:raise ValueError('硬盘身份或工具已变化')
    fd=os.open('/dev/'+dev.name,os.O_RDONLY|os.O_NONBLOCK|os.O_NOFOLLOW)
    try:
        st=os.fstat(fd)
        if (not stat.S_ISBLK(st.st_mode) or sys_text(dev/'dev')!=f'{os.major(st.st_rdev)}:{os.minor(st.st_rdev)}'
                or disk_key(dev)!=key):raise ValueError('硬盘已更换')
        if op=='-y':
            # Also reject intermittent I/O between two idle observations.
            before=sys_text(dev/'stat').split();time.sleep(.35)
            if before!=sys_text(dev/'stat').split() or disk_key(dev)!=key:raise ValueError('硬盘活动或身份已变化')
            problem=sleep_blocker(dev)
            if problem:raise ValueError(problem)
        result=subprocess.run([binary,op,'/proc/self/fd/'+str(fd)],pass_fds=(fd,),stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=4 if op=='-y' else 2,
            env={'LC_ALL':'C','PATH':'/usr/sbin:/usr/bin:/sbin:/bin'})
        if result.returncode:raise ValueError('指令失败')
        return power_state(result.stdout.decode('ascii','replace')) if op=='-C' else 'sent'
    finally:os.close(fd)


def disk_status():
    try:disks=sorted(BLOCK.iterdir(),key=lambda d:(len(d.name),d.name))
    except OSError:return []
    result=[];available=bool(hdparm_path());until=time.monotonic()+10
    for dev in disks:
        if not re.fullmatch(r'sd[a-z]{1,3}',dev.name) or sys_text(dev/'queue/rotational')!='1':continue
        state='unknown';reason='';key=''
        try:
            key=disk_key(dev)
            if not key:reason='非直连 SATA 或无法核验硬盘'
            elif not available:reason='未找到 hdparm'
            elif time.monotonic()>=until:reason='状态查询超时'
            else:
                state=disk_command(dev,key,'-C')
                if state in ('awake','unknown'):reason=sleep_blocker(dev)
        except subprocess.TimeoutExpired:reason='状态查询超时'
        except (OSError,ValueError):reason='硬盘状态读取失败'
        result.append(dict(name=dev.name,state=state,key=key,reason=reason,sample_ms=time.time_ns()//1_000_000,
                           can_sleep=bool(key and state in ('awake','unknown') and not reason)))
    attach_sleep_times(result)
    return result


def standby_disks(params):
    raw=params.get('targets','');pairs=raw.split(',')
    if len(pairs)>32 or not all(re.fullmatch(r'sd[a-z]{1,3}:[a-f0-9]{64}(?::unknown)?',x) for x in pairs):raise ValueError('请重新选择硬盘')
    # Only the specific disks marked unknown in the confirmation may be
    # attempted without a confirmed awake state. Never widen the target set.
    targets={name:(key,bool(flag)) for name,key,*flag in (x.split(':') for x in pairs)}
    if len(targets)!=len(pairs):raise ValueError('重复的硬盘')
    # Validate the complete set before the first change. Never expand to new disks.
    for name,(key,_) in targets.items():
        if disk_key(BLOCK/name)!=key:raise ValueError('硬盘已更换，请重新确认')
    notes=[];until=time.monotonic()+25
    for name,(key,allow_unknown) in targets.items():
        dev=BLOCK/name
        try:
            if time.monotonic()>=until:notes.append(name+' 已跳过，操作超时');continue
            state=disk_command(dev,key,'-C')
            if state=='sleep':notes.append(name+' 已休眠');continue
            if state!='awake' and not (state=='unknown' and allow_unknown):
                notes.append(name+' 状态未知，已跳过，请刷新后重新确认');continue
            problem=sleep_blocker(dev)
            if problem:notes.append(name+' '+problem+'，已跳过');continue
            disk_command(dev,key,'-y');time.sleep(.35)
            try:state=disk_command(dev,key,'-C')
            except (ValueError,OSError,subprocess.TimeoutExpired):state='unknown'
            notes.append(name+{'sleep':' 已确认休眠','awake':' 仍处于唤醒状态','unknown':' 已发送休眠指令，未能确认休眠'}[state])
        except (ValueError,OSError,subprocess.TimeoutExpired):notes.append(name+' 操作未确认，请刷新')
    return '，'.join(notes)



def main(params):
    action=params['action']
    machine=os.uname().machine.lower()
    arch={'amd64':'x86_64','arm64':'aarch64'}.get(machine,machine)
    spec=params['assets'].get(arch)
    if action=='report':
        return dict(ok=True,**page(params['source'],params['cursor'],params['identity'],
                                   params.get('mode',''),params.get('count',0),params.get('review',False),spec))
    if action=='info':
        return dict(probe(spec,arch),power=disk_status())
    # Serialize concurrent writers even if two SSH clients manage the same NAS.
    import fcntl
    fd=os.open(str(ROOT),os.O_RDONLY|os.O_DIRECTORY)
    try:
        try:
            fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError('此设备正在执行另一项监测操作，请稍后刷新')
        return dict(change(params,spec,arch),power=disk_status())
    finally:
        os.close(fd)


def change(params,spec,arch):
    action=params['action']
    info=probe(spec,arch)
    if not spec or params['arch']!=arch or params['run']!=info['run']:
        raise ValueError('设备架构或运行实例已改变，请刷新后重试')
    if action=='standby':
        return dict(info,power_result=standby_disks(params))
    if action in ('migrate','stop_manual') and (not info['standalone'] or
            info['disk_sha']!=params.get('expected_disk') or info['standalone_sha']!=params.get('expected')):
        raise ValueError('独立版文件或运行版本已改变，请重新检测')
    if action=='start_manual':return start_independent(spec,arch,info,params)
    if action in ('install','upgrade','migrate','update_manual'):
        return deploy(spec,arch,params,info)
    if action=='start':
        return start_monitor(spec,arch)
    if action in ('stop','stop_manual'):
        manual = action=='stop_manual'
        stop_monitor(spec,arch,info,manual)
        return probe(spec,arch)
    raise ValueError('不支持的操作')



if __name__ == '__main__':
    params = json.loads(sys.argv[1])
    if params.get('action') == 'export':
        import signal
        signal.signal(signal.SIGPIPE, signal.SIG_DFL)
        signal.alarm(3600)
        export_logs(sys.stdout.buffer)
        sys.exit(0)
    try:
        answer = main(params)
    except (ValueError, OSError, subprocess.TimeoutExpired) as exc:
        answer = dict(ok=False, msg=str(exc)[:300])
    print(json.dumps(answer, ensure_ascii=True, separators=(',',':')))

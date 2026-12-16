"""Session-bound disk sleep monitoring; all paths and actions are fixed locally."""
import asyncio
import base64
from contextlib import suppress
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import struct
import tempfile
import time
import uuid
import zipfile
import zlib
from aiohttp import web
from tools_safety import tool_operation, check_connection, _without_home_warning

ROOT = Path(__file__).resolve().parent
ASSETS = {
    'x86_64': (3068052, '6a991aa25071c28d300b98895328b41a7f4ff7647c3be0ca57d49543d518b987', 'x86', 62),
    'aarch64': (3014804, '9e7567eba57520a39bae258e9b298bfa48935f73e882ff57a2b399384d7b4016', 'arm', 183),
}


# Independent monitor build numbers. For pre-marker builds the last component
# records the order in which the archived builds were delivered that day.
BUILD = '2026.12.16.5'
SCHEMA = 1
HISTORY = {
    'x86_64': {
        '2026.12.16.4': '0f440adb50f3726aca44d3fdf7ea81a2fbd066e8aba5edf62c7de221db1e33e4',
        '2026.12.16.3': '3b97d30417da0b900f73ac973099a0709431aaf3a78c71c2db79c9a7df6fb243',
        '2026.12.16.2': '91a105e14818929670503159218479301eb13d2f141f873792926fad3f5df3d8',
        '2026.12.15.1': 'c938e5476826a94481e0836fc93e188ae5b41388c879089bdf9319c3174e8005',
        '2026.12.15.2': 'c942e8b7fef03b276b21674fb9936544870fd5988990235e981cb4150e7db962',
        '2026.12.16.1': 'de5da08279cd48c6d2744ed47a68af80aebe1f66b2aa423ce452de07252447ea',
    },
    'aarch64': {
        '2026.12.16.4': 'e3dae713f9d64dfbb76769bc9125bccb9d5ce610a67051be6d57ffa02f77a77e',
        '2026.12.16.3': '43c3ec9a182c4429223c12e80e28ad3e16f670d7b4aac4a6b359b61a486342ce',
        '2026.12.16.2': '90186f9774676736a4ba4981d93c6bd65c344bb77af9312374c615ccef3306d1',
        '2026.12.15.1': 'b2261e7ce3c7b8c35597f28f038edf1975eff3bd341bbb3e6ba7a1b5c76bf041',
        '2026.12.15.2': 'bc612a40e14280279bec5e371b5f6d42fa3cb785e5b7b8a6b322dbd2f888f55a',
        '2026.12.16.1': '840b862b0686b777da1c0ddbb5013161bd2168fdc2156a4828d780cc773fd6cd',
    },
}


def catalog():
    return {arch: dict(size=v[0], sha=v[1], build=BUILD, schema=SCHEMA,
                       known={**HISTORY[arch], BUILD:v[1]}, suffix=v[2])
            for arch,v in ASSETS.items()}


def payload(arch):
    if arch not in ASSETS:
        raise ValueError('此 CPU 架构暂不支持注入')
    length, digest, suffix, machine = ASSETS[arch]
    data = (ROOT / 'resources' / 'wake' / ('wake_io.' + suffix)).read_bytes()
    marker = f'WAKE_IO_BUILD={BUILD};SCHEMA={SCHEMA};'.encode('ascii')
    if (marker not in data or len(data) != length or data[:6] != b'\x7fELF\x02\x01' or int.from_bytes(data[18:20],'little') != machine
            or hashlib.sha256(data).hexdigest() != digest):
        raise ValueError('内置监控程序校验失败')
    return data


def probe_command(text,params):
    # The 10 s status refresh should not copy the complete Python source into
    # sudo's command log. Keep input on this SSH channel, bound to its digest.
    data=json.dumps([text,params],ensure_ascii=False,separators=(',',':')).encode()
    marker=params['marker']
    loader="""import sys,hashlib,base64,json
stream=sys.stdin.buffer
for _ in range(2):
    if stream.readline(8192).strip()==sys.argv[1].encode():break
else:raise SystemExit(2)
raw=base64.b64decode(stream.readline(524288).strip(),validate=True)
if hashlib.sha256(raw).hexdigest()!=sys.argv[2]:raise SystemExit(2)
source,params=json.loads(raw)
if params.get('action') not in ('info','export'):raise SystemExit(2)
sys.argv=['wake-info',json.dumps(params)]
exec(compile(source,'wake-info','exec'),{'__name__':'__main__'})"""
    cmd="cd / && sudo -S -p '' -- /usr/bin/python3 -IB -c "+shlex.quote(loader)+' '+marker+' '+hashlib.sha256(data).hexdigest()
    return cmd,marker+'\n'+base64.b64encode(data).decode('ascii')+'\n'


def command(action, params):
    arch = params.get('arch','')
    run = params.get('run','')
    expected = params.get('expected','')
    if action == 'upgrade' and (not re.fullmatch('[a-f0-9]{64}', expected) or
                                expected not in HISTORY.get(arch,{}).values()):
        raise ValueError('旧版校验值不匹配，请重新检测')
    expected_disk = params.get('expected_disk','') if action in ('migrate','stop_manual') else ''
    if action in ('migrate','stop_manual') and (not run or arch not in ASSETS or
            any(v not in catalog()[arch]['known'].values() for v in (expected,expected_disk))):
        raise ValueError('独立版校验值不匹配，请重新检测')
    resume = params.get('resume','')
    if action=='migrate' and resume not in ('0','1'):
        raise ValueError('请重新确认接管方式')
    filename=params.get('filename','') if action in ('start_manual','update_manual') else ''
    if action in ('start_manual','update_manual'):
        if (arch not in ASSETS or run or filename not in ('wake_io','wake_io.'+ASSETS[arch][2]) or
            (action=='start_manual' and expected!=ASSETS[arch][1]) or
            (action=='update_manual' and expected not in HISTORY[arch].values())):
            raise ValueError('请重新检测独立版目标')
    source = params.get('source','evidence')
    identity = params.get('identity','')
    cursor = int(params.get('cursor',0))
    mode = params.get('mode','')
    count = int(params.get('count',0))
    review = params.get('review','0')
    if review not in ('0','1') or review=='1' and (action!='report' or mode!='page' or not cursor or not identity or source!='evidence'):
        raise ValueError('复核参数错误，请刷新报告')
    if (action not in ('info','standby','start_manual','update_manual','install','upgrade','migrate','start','stop','stop_manual','report') or source not in ('plain','evidence')
            or not re.fullmatch('[a-zA-Z0-9_-]{0,40}', arch) or not re.fullmatch('[0-9-]{0,48}', run)
            or mode not in ('','index','page') or not 0 <= count <= 2**40
            or not re.fullmatch('[a-f0-9-]{0,80}',identity) or not 0 <= cursor <= 2**48):
        raise ValueError('监测参数错误，请刷新')
    targets=params.get('targets','') if action=='standby' else ''
    if action=='standby':
        pairs=targets.split(',')
        if (arch not in ASSETS or len(pairs)>32 or not all(re.fullmatch(r'sd[a-z]{1,3}:[a-f0-9]{64}(?::unknown)?',x) for x in pairs)
                or len({x.split(':')[0] for x in pairs})!=len(pairs)):
            raise ValueError('休眠目标已变化，请重新选择硬盘')
    marker = uuid.uuid4().hex
    p = dict(action=action, arch=arch, run=run, targets=targets, marker=marker, source=source, identity=identity, cursor=cursor, mode=mode, count=count, review=review=='1',
             filename=filename, expected_disk=expected_disk, expected=expected if action in ('start_manual','update_manual','upgrade','migrate','stop_manual') else '', resume=resume=='1', assets=catalog())
    text = (ROOT / 'remote' / 'wake_monitor.py').read_text(encoding='utf8')
    if action=='info':return probe_command(text,p)
    script = 'cd / && sudo -S -p \'\' -- /usr/bin/python3 -IB -c ' + shlex.quote(text) + ' ' + shlex.quote(json.dumps(p))
    body = marker+'\n'+base64.b64encode(payload(arch)).decode('ascii')+'\n' if action in ('install','upgrade','migrate','update_manual') else ''
    return script, body


async def execute(session, action, params):
    cmd, body = command(action, params)
    check_connection(session)
    result = await session.conn.run(cmd, input=session.password+'\n'+body, check=False, timeout=150 if body and action!='info' else 60 if action=='standby' else 45)
    check_connection(session)
    if result.returncode != 0:
        raise RuntimeError('操作未确认，请检查 SSH、sudo 权限和 NAS 上的 Python 3，然后刷新状态。')
    raw = _without_home_warning(result.stdout).strip()
    if len(raw)>2*1024*1024:
        raise ValueError('报告返回过大，请改用明文日志')
    data = json.loads(raw)
    if not isinstance(data,dict) or not isinstance(data.get('ok'),bool):
        raise ValueError('无法识别监测结果，请重新检测')
    return data


@tool_operation(timeout=60)
async def read_wake(session, action, *, params):
    return await execute(session,action,params)


@tool_operation(mutating=True, timeout=175)
async def change_wake(session, action, *, params):
    return await execute(session,action,params)


class ExportError(Exception):
    pass


def _write_block(entry, compressed, size):
    # Both lengths are bounded locally. Never accept paths or ZIP entries from SSH.
    decoder = zlib.decompressobj()
    block = decoder.decompress(compressed, size + 1)
    if len(block) != size or not decoder.eof or decoder.unused_data:
        raise ExportError('日志数据校验失败，请重新导出')
    entry.write(block)


async def _receive_logs(reader, target, progress, check):
    async with asyncio.timeout(45):
        prefix = b''
        for _ in range(5):
            line = await reader.readline()
            if line == b'WAKELOG1\n':
                break
            if not line or len(line) > 2048:
                raise ExportError('无法读取日志，请检查 sudo 权限和日志文件')
            prefix += line
        else:
            raise ExportError('无法识别日志数据')
        if _without_home_warning(prefix.decode('utf8', 'replace')).strip():
            raise ExportError('日志数据格式异常')
        sizes = struct.unpack('>QQ', await reader.readexactly(16))
    total = sum(sizes)
    if not total:
        raise ExportError('NAS 上暂无可导出的休眠唤醒日志')
    if total > 2 * 1024**3:
        raise ExportError('日志超过 2 GiB，请先在 NAS 上分批备份')
    await progress(0, total)
    done, last = 0, 0
    with zipfile.ZipFile(target, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=1) as archive:
        for name, remaining in zip(('wake.log', 'evidence.jsonl'), sizes):
            if not remaining:
                continue
            with archive.open(name, 'w', force_zip64=True) as entry:
                while remaining:
                    check()
                    size = min(remaining, 256 * 1024)
                    async with asyncio.timeout(60):
                        length, = struct.unpack('>I', await reader.readexactly(4))
                        if not 0 < length <= size + 1024:
                            raise ExportError('日志数据长度异常')
                        compressed = await reader.readexactly(length)
                    # Keep the SSH event loop responsive even on a slow local drive.
                    write = asyncio.create_task(asyncio.to_thread(_write_block, entry, compressed, size))
                    try:
                        await asyncio.shield(write)
                    except asyncio.CancelledError:
                        await write  # do not close the ZIP while the worker owns the entry
                        raise
                    done += size
                    remaining -= size
                    if time.monotonic() - last >= .15 or done == total:
                        await progress(done, total)
                        last = time.monotonic()
    if await asyncio.wait_for(reader.read(1), 15):
        raise ExportError('日志传输异常，请重新导出')
    return total, sum(bool(n) for n in sizes)


async def _transfer_logs(session, target, progress, check):
    # One short-lived exec channel. No SFTP, shell terminal or monitor state changes.
    source = (ROOT / 'remote' / 'wake_monitor.py').read_text(encoding='utf8')
    cmd, body = probe_command(source, {'action':'export', 'marker':uuid.uuid4().hex})
    check()
    proc = await asyncio.wait_for(session.conn.create_process(
        cmd, input=(session.password + '\n' + body).encode(), encoding=None, stderr=asyncio.subprocess.DEVNULL), 30)
    try:
        result = await _receive_logs(proc.stdout, target, progress, check)
        await asyncio.wait_for(proc.wait_closed(), 15)
        if proc.returncode != 0:
            raise ExportError('NAS 未确认日志传输完成，请重试')
        return result
    finally:
        if proc.returncode is None:
            with suppress(Exception):
                proc.terminate()
        proc.close()
        with suppress(Exception):
            await asyncio.wait_for(proc.wait_closed(), 5)


async def _export_logs(request, session, valid, pick_zip):
    stream = web.StreamResponse(headers={'Content-Type':'application/x-ndjson', 'Cache-Control':'no-store'})
    await stream.prepare(request)

    def check():
        if request.transport is None or request.transport.is_closing():
            raise ConnectionResetError()
        if not valid():
            raise ExportError('连接已改变，已停止导出')

    async def send(**data):
        await stream.write((json.dumps(data, ensure_ascii=False)+'\n').encode())

    async def progress(done, total):
        check()
        await send(done=done, total=total)

    temp = None
    try:
        if not session.password:
            raise ExportError('请使用支持 sudo 的密码连接后再导出')
        label = re.sub(r'[^\w.-]+', '_', session.name or session.host)[:48]
        filename = f'硬盘休眠唤醒日志_{label}_{time.strftime("%Y%m%d-%H%M%S")}.zip'
        selected = await asyncio.to_thread(pick_zip, filename)
        check()
        if not selected:
            await send(cancelled=True)
            return stream
        dest = Path(selected)
        if not dest.is_absolute() or dest.suffix.lower() != '.zip' or ':' in dest.name:
            raise ExportError('请选择 .zip 格式的保存文件')
        await send(preparing=True)
        # Only the native picker supplies this path. Keep an existing archive until success.
        with tempfile.NamedTemporaryFile(dir=dest.parent, prefix='.wake-', suffix='.part', delete=False) as out:
            temp = Path(out.name)
            job = asyncio.create_task(_transfer_logs(session, out, progress, check))
            try:
                while not job.done():
                    await asyncio.wait({job}, timeout=.5)
                    check()
                total, count = job.result()
            finally:
                if not job.done():
                    job.cancel()
                await asyncio.gather(job, return_exceptions=True)
        check()
        os.replace(temp, dest)
        temp = None
        await send(ok=True, total=total, count=count, name=dest.name)
    except Exception as exc:
        if isinstance(exc, ExportError):
            msg = str(exc)
        elif isinstance(exc, TimeoutError):
            msg = '日志传输超时，请检查连接后重试'
        elif isinstance(exc, OSError) and exc.errno in (13, 28, 30, 2):
            msg = '无法保存，请检查目标目录、可用空间及写入权限'
        else:
            msg = '导出未完成，请检查 SSH 连接、日志和保存路径'
        with suppress(ConnectionError, RuntimeError):
            await send(ok=False, message=msg)
    finally:
        if temp:
            temp.unlink(missing_ok=True)
    return stream


def install(app, get_session, pick_zip=None):
    exporting = set()
    async def route(request):
        action = request.match_info['action']
        read = action in ('info','report')
        if action not in ('info','report','export','standby','start_manual','update_manual','install','upgrade','migrate','start','stop','stop_manual') or request.method != ('GET' if read else 'POST'):
            raise web.HTTPNotFound()
        sid = request.query.get('sid','')
        session = get_session(sid)
        token = request.query.get('token','')
        conn = session.conn
        def valid():
            return (token and get_session(sid) is session and conn is not None and session.conn is conn
                    and session.status=='connected' and session.tool_token==token)
        def response(data, status=200):
            return web.json_response({'ok':data['ok'],'message':data.get('msg',''),'data':data},status=status,
                                     headers={'Cache-Control':'no-store'})
        stale = {'ok':False,'msg':'连接已改变，请重新检测'}
        if not valid():
            return response(stale,409)
        if action == 'export':
            if not pick_zip or request.headers.get('X-Wake-Export') != '1' or set(request.query) != {'sid','token'}:
                raise web.HTTPBadRequest()
            key = (sid, token)
            if key in exporting:
                return response({'ok':False,'msg':'此会话正在导出日志'},409)
            exporting.add(key)
            try:
                return await _export_logs(request, session, valid, pick_zip)
            finally:
                exporting.discard(key)
        op = read_wake if read else change_wake
        data = await op(session,action,params=request.query)
        if not valid():
            return response(stale,409)
        data.pop('task',None)
        return response(data)
    app.router.add_route('*','/api/wake/{action}',route)

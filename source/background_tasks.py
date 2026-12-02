"""Background-task API. All work is executed on the selected SSH connection."""
import asyncio
import base64
import json
import hashlib
import hmac
from pathlib import Path
import re
import secrets
import shlex
import time
from urllib.parse import urlsplit

from aiohttp import web

AGENT = (Path(__file__).resolve().parent / 'remote/background_jobs.py').read_text('utf-8')
BOOTSTRAP = ("import base64,json,sys; s=base64.b64decode(sys.argv[1]).decode('utf-8'); "
             "r=json.loads(base64.b64decode(sys.argv[2])); "
             "exec(compile(s,'<background-jobs>','exec'),"
             "{'__name__':'__main__','AGENT_SOURCE':s,'REQUEST':r})")


def destructive_reason(command):
    """Conservative hints for common literal deletion/erase commands, not a shell sandbox."""
    # Scan quoted shell snippets too (bash -c, eval, substitutions and find -exec).
    text = command.replace('\\\n', '')
    rules = [
        (r'(?<![\w.-])(?:/[\w.+-]+/)*(rm|rmdir|unlink|shred|srm|wipe|trash-put)(?![\w.-])', '删除文件或目录'),
        (r'(?<![\w.-])find\b[\s\S]*?(?<!\w)-delete\b', 'find -delete 删除'),
        (r'(?<![\w.-])rsync\b[\s\S]*?--delete(?:\b|-)', 'rsync 删除目标文件'),
        (r'(?<![\w.-])git\s+(?:-[^\s]+\s+)*clean\b', 'git clean 清理文件'),
        (r'(?<![\w.-])(?:mkfs(?:\.[\w]+)?|wipefs|blkdiscard|pvremove|lvremove|vgremove)(?![\w.-])', '擦除或移除存储数据'),
        (r'\b(?:rmtree|remove|unlink)\s*\(', '脚本删除文件或目录'),
    ]
    return '、'.join(dict.fromkeys(label for pattern, label in rules if re.search(pattern, text)))


def install(app, get_session):
    confirmation_secret = secrets.token_bytes(32)

    def signature(sid, token, payload, expires):
        content = json.dumps([sid, token, payload, expires], ensure_ascii=False, sort_keys=True).encode('utf-8')
        return hmac.new(confirmation_secret, content, hashlib.sha256).hexdigest()

    async def endpoint(request):
        def error(message, status=400, code=None):
            return web.json_response({'ok': False, 'message': message, **({'code': code} if code else {})}, status=status)
        if request.headers.get('X-SSH-Tasks') != '1':
            return error('请从后台任务窗口操作', 403)
        origin = request.headers.get('Origin')
        if origin and urlsplit(origin).netloc != request.host:
            return error('请求来源无效', 403)
        try:
            body = dict(request.query) if request.method == 'GET' else await request.json()
            if not isinstance(body, dict):
                raise ValueError('请求格式无效')
            session = get_session(body.get('sid', ''))
            if session.status != 'connected' or session.conn is None or session.conn.is_closed():
                return error('SSH 连接已断开，请重新连接后再操作', 409, 'connection_changed')
            token = session.tool_token
            connection = session.conn
            if request.headers.get('X-Tool-Token') != token:
                return error('连接已变更，请刷新后台任务窗口', 409, 'connection_changed')

            async def remote(payload):
                if session.tool_token != token or session.conn is not connection or session.status != 'connected':
                    return error('连接已变更，请重新刷新任务列表', 409, 'connection_changed')
                encoded = [base64.b64encode(item.encode('utf-8')).decode('ascii') for item in
                           (AGENT, json.dumps(payload, ensure_ascii=False))]
                command = 'python3 -I -c ' + shlex.quote(BOOTSTRAP) + ' ' + ' '.join(map(shlex.quote, encoded))
                stdin = None
                if session.username != 'root':
                    if session.password:
                        command = "sudo -S -p '' -H -u root -- " + command
                        stdin = session.password + '\n'
                    else:
                        command = 'sudo -n -H -u root -- ' + command
                command = 'cd / && ' + command
                response = await asyncio.wait_for(connection.run(command, input=stdin, check=False, timeout=18), 20)
                if session.tool_token != token or session.conn is not connection:
                    return error('连接已变更，请重新刷新任务列表', 409, 'connection_changed')
                if response.exit_status != 0:
                    message = (response.stderr or '').strip()[-600:]
                    return error('远端后台任务操作失败，请确认 Python 3、nohup 和执行权限。' + ('\n' + message if message else ''), 502)
                try:
                    result = json.loads(response.stdout)
                    if not isinstance(result, dict) or not isinstance(result.get('ok'), bool):
                        raise ValueError()
                except (ValueError, TypeError):
                    return error('远端未返回有效任务状态，请刷新后重试', 502)
                if not result['ok']:
                    return error(result.get('message') or '远端后台任务操作失败')
                return result

            action = ('list' if request.method == 'GET' else 'start') if request.path == '/api/background-tasks' else (
                'clear' if request.path.endswith('/clear') else 'log' if request.method == 'GET' else 'stop')
            payload = {'action': action}
            if action in ('start', 'stop', 'log') or action == 'clear' and body.get('completed') is not True:
                identifier = body.get('id')
                if not isinstance(identifier, str) or not re.fullmatch('[0-9a-f]{32}', identifier):
                    raise ValueError('任务编号无效')
                payload['id'] = identifier
            if action == 'start':
                for field, limit in (('command', 16000), ('name', 100), ('log_path', 4096)):
                    value = body.get(field, '')
                    if not isinstance(value, str) or len(value) > limit or '\0' in value:
                        raise ValueError('命令、名称或日志路径无效')
                    payload[field] = value.replace('\r\n', '\n') if field == 'command' else value
                if not payload['command'].strip():
                    raise ValueError('请输入要后台执行的命令')
                payload['cwd'] = '/root'
                prepared = await remote({'action': 'prepare', 'command': payload['command']})
                if isinstance(prepared, web.StreamResponse):
                    return prepared
                data = prepared.get('data', {})
                if not isinstance(data.get('command'), str) or not data['command'].strip() or len(data['command']) > 16000 or '\0' in data['command']:
                    return error('远端未返回有效的命令预检结果', 502)
                changed = data['command'] != payload['command']
                payload['command'] = data['command']
                reason = destructive_reason(payload['command'])
                if reason or changed:
                    supplied = body.get('confirmation', '')
                    valid = False
                    if isinstance(supplied, str) and re.fullmatch(r'\d{10}\.[0-9a-f]{64}', supplied):
                        expiry, digest = supplied.split('.')
                        expiry = int(expiry)
                        valid = time.time() <= expiry <= time.time() + 301 and hmac.compare_digest(
                            digest, signature(body.get('sid'), token, payload, expiry))
                    if not valid:
                        expiry = int(time.time()) + 300
                        return web.json_response({'ok': False, 'code': 'confirmation_required',
                            'message': ('已为核实存在的完整路径补充引号。' if changed else '') +
                                       ('检测到' + reason + '。' if reason else '') + '将以 root 执行，请核对实际命令后确认',
                            'normalized_command': payload['command'],
                            'confirmation': str(expiry) + '.' + signature(body.get('sid'), token, payload, expiry)}, status=409)
            if action == 'stop':
                payload['force'] = body.get('force') is True
            if action == 'clear':
                payload['completed'] = body.get('completed') is True
            result = await remote(payload)
            return result if isinstance(result, web.StreamResponse) else web.json_response(result)
        except web.HTTPException:
            return error('SSH 会话不存在，请重新选择连接', 404)
        except (ValueError, TypeError) as exc:
            return error(str(exc) or '请求格式无效')
        except asyncio.TimeoutError:
            return error('操作超时，任务可能已启动。请先刷新列表核对，再决定是否重试', 504)
        except Exception:
            return error('SSH 操作失败，请检查连接后刷新。已启动的任务会继续在远端运行', 502)

    app.router.add_get('/api/background-tasks', endpoint)
    app.router.add_post('/api/background-tasks', endpoint)
    app.router.add_get('/api/background-tasks/log', endpoint)
    app.router.add_post('/api/background-tasks/stop', endpoint)
    app.router.add_post('/api/background-tasks/clear', endpoint)

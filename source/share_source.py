"""SSH 客户端固定匿名分享传输层；签名、哈希和 PE 产品验证由 updater 负责。

导入阶段仅依赖标准库。每次操作重新发现节点、建立内存匿名 CookieJar
和下载任务；包流不自动重试，上层必须丢弃部分输出后重新调用。
"""
from __future__ import annotations

import asyncio
import inspect
import json
import math
import re
from urllib.parse import urlsplit

ALIAS = 'kfnas-8800p'
SHARE_ID = '507fbf878365489e9125aa10db5d7502'
DEFAULT_SHARE_SOURCE = (
    'https://ug.link/kfnas-8800p/filemgr/share-download/?id=' + SHARE_ID)
_LOOKUP = 'https://api.ugnas.com/api/p2p/v2/ta/nodeInfo/byAlias'
_ROOT = '/volume1/docker/nasdiag-updates-lan/data/ssh-client'
_COOKIE = 'share_cookie_' + SHARE_ID
_API = '/ugreen/v1/filemgr/'
_MAX_MANIFEST = 64 * 1024
_MAX_API = 2 * 1024 * 1024
_MAX_PACKAGE = 512 * 1024 * 1024
_CHUNK = 64 * 1024
_PACKAGE = re.compile(
    r'((?:0|[1-9][0-9]{0,4})\.[0-9]{1,5})/'
    r'ugreen-NAS-SSH-Client-v\1\.exe\Z')


class ShareError(ValueError):
    """匿名分享的输入、协议或传输失败；不包含 Cookie 或临时任务 URL。"""


def validate_share_source(url: str) -> str:
    if (not isinstance(url, str) or len(url) > 2048
            or any(ord(c) <= 32 or ord(c) >= 127 for c in url)
            or any(c in url for c in ('%', '\\', '#'))):
        raise ShareError('分享地址格式无效')
    try:
        parsed = urlsplit(url)
    except ValueError:
        raise ShareError('分享地址格式无效') from None
    if (parsed.scheme != 'https' or parsed.netloc not in ('ug.link', 'www.ug.link')
            or parsed.path != '/' + ALIAS + '/filemgr/share-download/'
            or parsed.query != 'id=' + SHARE_ID):
        raise ShareError('只允许 SSH 客户端固定匿名分享地址')
    return DEFAULT_SHARE_SOURCE


def _decode(data):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ShareError('响应 JSON 存在重复字段')
            result[key] = value
        return result

    def constant(_):
        raise ShareError('响应 JSON 包含非有限数值')

    try:
        value = json.loads(data.decode('utf-8'), object_pairs_hook=unique,
                           parse_constant=constant)
    except (UnicodeError, ValueError, RecursionError):
        raise ShareError('分享响应不是有效 JSON') from None
    if not isinstance(value, dict):
        raise ShareError('分享响应必须是 JSON 对象')
    return value


def _data(value):
    if type(value.get('code')) is not int or value['code'] != 200:
        raise ShareError('分享 API 未成功')
    data = value.get('data')
    if not isinstance(data, dict):
        raise ShareError('分享 API 数据无效')
    return data


def _checkpoint(cancelled, deadline):
    if cancelled():
        raise asyncio.CancelledError()
    if asyncio.get_running_loop().time() >= deadline:
        raise ShareError('分享操作超过总时间预算')


def _budget(timeout, maximum):
    if (type(timeout) not in (int, float) or not math.isfinite(timeout)
            or timeout <= 0):
        raise ShareError('分享操作时间预算无效')
    return min(timeout, maximum)


class ShareSource:
    """仅提供固定 SSH 分享的读取接口，没有自定义公网主机或认证参数。"""

    label = 'SSH 客户端匿名分享（WAN）'

    def __init__(self, source=DEFAULT_SHARE_SOURCE):
        self.source = validate_share_source(source)
        self.node = ''
        self.host = ''
        self._state = 'idle'

    def status(self):
        return {'state': self._state, 'label': self.label,
                'node': self.node, 'host': self.host}

    async def _read(self, session, method, url, *, headers, limit, cancelled,
                    deadline, consumer, expected=None, media=('application/json',), **kwargs):
        _checkpoint(cancelled, deadline)
        async with session.request(method, url, headers=headers, allow_redirects=False,
                                   proxy=None, **kwargs) as response:
            actual, wanted = urlsplit(str(response.url)), urlsplit(url)
            if (response.history or actual.scheme != 'https'
                    or actual.netloc != wanted.netloc or actual.path != wanted.path):
                raise ShareError('拒绝分享响应重定向或主机变更')
            if response.status != 200:
                raise ShareError('分享服务器 HTTP 异常，不接受重定向')
            if response.headers.get('Content-Encoding', 'identity').lower() != 'identity':
                raise ShareError('不接受压缩分享响应')
            content_type = response.headers.get('Content-Type', '').split(';', 1)[0].strip().lower()
            if content_type not in media:
                raise ShareError('分享响应类型不匹配，拒绝网页或登录页')
            length = response.content_length
            if length is not None and (length < 0 or length > limit
                                       or (expected is not None and length != expected)):
                raise ShareError('分享响应长度不匹配或超出限制')
            total = 0
            async for chunk in response.content.iter_chunked(_CHUNK):
                _checkpoint(cancelled, deadline)
                total += len(chunk)
                if total > limit:
                    raise ShareError('分享响应超过允许大小')
                consumed = consumer(chunk, total)
                if inspect.isawaitable(consumed):
                    if inspect.iscoroutine(consumed):
                        consumed.close()
                    raise ShareError('分享流消费者必须同步执行')
                _checkpoint(cancelled, deadline)
            _checkpoint(cancelled, deadline)
            if ((length is not None and total != length)
                    or (expected is not None and total != expected)):
                raise ShareError('分享响应不完整或文件长度已改变')
            return total

    async def _json(self, session, method, url, headers, cancelled, deadline, **kwargs):
        body = bytearray()
        await self._read(session, method, url, headers=headers, limit=_MAX_API,
                         cancelled=cancelled, deadline=deadline,
                         consumer=lambda chunk, _: body.extend(chunk), **kwargs)
        return _data(_decode(bytes(body)))

    async def _open_share(self, session, jar, cancelled, deadline):
        from yarl import URL

        data = await self._json(
            session, 'POST', _LOOKUP,
            {'Content-Type': 'application/json', 'lang': 'zh-CN',
             'Origin': 'https://www.ug.link', 'Accept-Encoding': 'identity',
             'User-Agent': 'UGREEN-NAS-SSH-Client/ShareSource'},
            cancelled, deadline, json={'alias': ALIAS})
        relay = data.get('relayDomain')
        if (data.get('alias') != ALIAS or not isinstance(relay, str)
                or len(relay) > 253 or not re.fullmatch(r'cn[1-9][0-9]*\.ug\.link', relay)):
            raise ShareError('节点发现返回未授权的别名或中继域名')
        host = 'https://' + ALIAS + '.' + relay
        self.node, self.host = relay.split('.')[0], host
        jar.share_host = urlsplit(host).hostname
        jar.clear()
        headers = {'Content-Type': 'application/json', 'Origin': host,
                   'Referer': host + '/filemgr/share-download/?id=' + SHARE_ID,
                   'UG-Agent': 'PC/WEB', 'X-Specify-Language': 'zh-CN',
                   'User-Agent': 'UGREEN-NAS-SSH-Client/ShareSource',
                   'Accept-Encoding': 'identity'}
        info = await self._json(session, 'GET', host + _API + 'queryShareInfo',
                                headers, cancelled, deadline, params={'share_id': SHARE_ID})
        if (any(info.get(key) is not False for key in
                ('expired', 'visit_limit_reached', 'file_not_exist', 'has_password'))
                or type(info.get('share_type')) is not int or info['share_type'] != 2
                or info.get('has_download') is not True
                or type(info.get('expired_time')) is not int or info['expired_time'] != 0
                or any(info.get(key, False) is not False for key in ('has_upload', 'has_write'))):
            raise ShareError('只允许未过期、无密码、仅下载的公开分享')
        verified = await self._json(
            session, 'POST', host + _API + 'externalVerifySharePassword',
            headers, cancelled, deadline,
            json={'share_id': SHARE_ID, 'password': '', 'no_count': False})
        roots = verified.get('file_info')
        if (type(verified.get('status')) is not int or verified['status'] != 0
                or not isinstance(roots, list) or len(roots) != 1
                or not isinstance(roots[0], dict)):
            raise ShareError('分享根目录缺失或存在多根歧义')
        root = roots[0]
        if (root.get('path') != _ROOT or root.get('name') != 'ssh-client'
                or type(root.get('file_type')) is not int or root['file_type'] != 1
                or ('permission_mask' in root and
                    (type(root['permission_mask']) is not int or root['permission_mask'] != 4))):
            raise ShareError('分享根目录不属于只读 SSH 客户端产品')
        cookie = jar.filter_cookies(URL(host)).get(_COOKIE)
        if cookie is None or not cookie.value:
            raise ShareError('匿名分享 Cookie 缺失')
        return host, headers

    async def _list_file(self, session, host, headers, directory, name, file_type,
                         cancelled, deadline, size=None):
        data = await self._json(
            session, 'POST', host + _API + 'getShearDirFileList', headers, cancelled, deadline,
            json={'token': '', 'share_id': SHARE_ID, 'password': '', 'path': directory,
                  'page': 1, 'limit': 1000, 'sort_type': 1, 'as_dir': False,
                  'reverse': True, 'file_exts': []})
        files, count = data.get('files'), data.get('total')
        if (type(data.get('status')) is not int or data['status'] != 0
                or not isinstance(files, list) or type(count) is not int
                or count != len(files) or not 0 <= count <= 1000
                or any(not isinstance(file, dict) for file in files)):
            raise ShareError('分享目录不完整或格式无效')
        path = directory + '/' + name
        matches = [file for file in files if file.get('name') == name or file.get('path') == path]
        if len(matches) != 1:
            raise ShareError('分享目标文件缺失或名称存在歧义')
        file = matches[0]
        if (file.get('path') != path or file.get('name') != name
                or type(file.get('file_type')) is not int or file['file_type'] != file_type):
            raise ShareError('分享目标文件路径或类型错误')
        if file_type == 0:
            actual_size = file.get('size')
            if (type(actual_size) is not int or actual_size <= 0
                    or (size is not None and actual_size != size)
                    or (size is None and actual_size > _MAX_MANIFEST)):
                raise ShareError('分享目标文件大小不匹配或超出限制')
            return actual_size

    async def _download(self, session, host, headers, path, size, consumer,
                        cancelled, deadline, manifest):
        data = await self._json(
            session, 'POST', host + _API + 'addPathsByShareId', headers, cancelled, deadline,
            json={'paths': [path], 'share_id': SHARE_ID})
        task = data.get('result')
        if not isinstance(task, str) or not re.fullmatch(r'[a-zA-Z0-9_-]{1,128}', task):
            raise ShareError('匿名下载任务格式无效')
        return await self._read(
            session, 'GET', host + _API + 'shareDownloadFile', headers=headers,
            limit=size, expected=size, consumer=consumer, cancelled=cancelled, deadline=deadline,
            media=('application/json', 'text/plain', 'application/octet-stream') if manifest
            else ('application/octet-stream',),
            params={'coding': 'true', 'share_id': SHARE_ID, 'password': '', 'task_id': task})

    async def _run(self, package, size, consumer, timeout, cancelled):
        # 不能在模块顶层导入 aiohttp，冻结更新助手可能在 webview 之前导入本模块。
        import aiohttp

        class AnonymousJar(aiohttp.CookieJar):
            share_host = None

            def update_cookies(self, cookies, response_url=None):
                if (response_url is None or response_url.scheme != 'https'
                        or response_url.host != self.share_host or response_url.port != 443):
                    return
                cookies = dict(cookies)
                if _COOKIE in cookies:
                    super().update_cookies({_COOKIE: cookies[_COOKIE]}, response_url)

        budget = _budget(timeout, 20 if package is None else 300)
        deadline = asyncio.get_running_loop().time() + budget
        self._state = 'reading' if package is None else 'downloading'
        try:
            async with asyncio.timeout(budget):
                _checkpoint(cancelled, deadline)
                jar = AnonymousJar()
                async with aiohttp.ClientSession(
                        cookie_jar=jar, trust_env=False, auto_decompress=False,
                        timeout=aiohttp.ClientTimeout(total=budget)) as session:
                    host, headers = await self._open_share(session, jar, cancelled, deadline)
                    if package is None:
                        size = await self._list_file(session, host, headers, _ROOT, 'latest.json',
                                                     0, cancelled, deadline)
                        path = _ROOT + '/latest.json'
                    else:
                        version, filename = package.split('/')
                        await self._list_file(session, host, headers, _ROOT, version,
                                              1, cancelled, deadline)
                        await self._list_file(session, host, headers, _ROOT + '/' + version,
                                              filename, 0, cancelled, deadline, size=size)
                        path = _ROOT + '/' + package
                    result = await self._download(session, host, headers, path, size, consumer,
                                                  cancelled, deadline, package is None)
                    self._state = 'ready'
                    return result
        except asyncio.CancelledError:
            self._state = 'cancelled'
            raise
        except TimeoutError:
            self._state = 'error'
            self.node = self.host = ''
            raise ShareError('分享操作超过总时间预算') from None
        except aiohttp.ClientError:
            self._state = 'error'
            self.node = self.host = ''
            # aiohttp 原始异常可能包含临时任务 URL，不能向上暴露。
            raise ShareError('匿名分享连接失败；部分输出必须丢弃后重新调用') from None
        except BaseException:
            self._state = 'error'
            raise

    async def read_manifest(self, timeout=20, cancelled=lambda: None) -> bytes:
        """最多 20 秒读取原始清单；返回后必须由 updater 验签。"""
        body = bytearray()
        await self._run(None, None, lambda chunk, _: body.extend(chunk), timeout, cancelled)
        result = bytes(body)
        try:
            _decode(result)
        except ShareError:
            self._state = 'error'
            raise
        return result

    async def stream_package(self, package, size, consumer, timeout=300,
                             cancelled=lambda: None) -> int:
        """consumer(chunk, total) 必须同步；失败后不重试或追加第二条流。

        上层先验签，再传入 package/size，并负责哈希、PE 产品验证及部分文件清理。
        task.cancel() 可立即中断等待；cancelled 回调可返回真值或抛出上层取消异常。
        """
        match = _PACKAGE.fullmatch(package) if isinstance(package, str) else None
        if match is None or any(int(part) > 65535 for part in match[1].split('.')):
            raise ShareError('下载路径必须是版本目录下的固定 SSH 客户端 EXE')
        if type(size) is not int or not 0 < size <= _MAX_PACKAGE or not callable(consumer):
            raise ShareError('下载大小或同步消费者无效')
        return await self._run(package, size, consumer, timeout, cancelled)

"""局域网优先、固定匿名分享回落的签名更新；入口及 health 写入由主程序负责。

助手入口必须放在 main 的第三方导入之前。本模块导入时只使用标准库。
清单签名原文为 UTF-8 紧凑 JSON 数组：
[product, version, package, size, sha256, notes]，ECDSA P-256/SHA-256 P1363。
"""
from __future__ import annotations

import asyncio
import base64
import ctypes
from ctypes import wintypes
from datetime import datetime
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import stat
import subprocess
import sys
import threading
import time
from urllib.parse import urlsplit

DEFAULT_SOURCE = 'http://192.168.101.41:8788/ssh-client/'
# SSH 客户端独立产品公钥；私钥仅存发布端，不进入仓库或程序。
PUBLIC_KEY = ('MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEBY14t7ZyxHDJ7pedgVlVJuM/'
              '+DlMdHBCQ4MurwWaTOHbg2TOs3dpArSVEOzhX+P2fAJWo7pRAArBig4Nx+GYtg==')
PRODUCT = 'nas-ssh-client'
# 旧签名清单和旧助手交接协议仍须可读；产品公钥与签名原文规则保持一致。
LEGACY_PRODUCT = 'ugreen-nas-ssh-client'
PE_PRODUCT = 'NAS SSH Client'
MAX_MANIFEST_BYTES = 64 * 1024
MAX_PACKAGE_BYTES = 512 * 1024 * 1024
MAX_JOB_BYTES = 128 * 1024
CHECK_TIMEOUT = 5
SHARE_CHECK_TIMEOUT = 20
DOWNLOAD_TIMEOUT = 300
READY_TIMEOUT = 30
COMMIT_TIMEOUT = 90
EXIT_TIMEOUT = 90
HEALTH_TIMEOUT = 60
HEALTH_STABLE_SECONDS = 3
CHUNK_SIZE = 64 * 1024
_VERSION = re.compile(r'(0|[1-9][0-9]{0,4})\.([0-9]{1,5})(?:\.(0|[1-9][0-9]{0,4}))?\Z')
# v2.13: 放宽目标名——允许分发场景把客户端改名为 NAS-SSH-Client*.exe（ugreen- 前缀可选）；
# 交接安全性由「sys.executable == target + 包验签 + job 目标一致」保证，不依赖文件名前缀。
_TARGET = re.compile(r'(?:ugreen-)?NAS-SSH-Client(?:-v[0-9]+\.[0-9]+(?:\.[0-9]+)?)?\.exe\Z', re.I)
_FIELDS = ('product', 'version', 'package', 'size', 'sha256', 'notes')


class UpdateError(ValueError):
    """更新输入、协议或验证失败。"""


class _MissingPath(UpdateError):
    """本次路径检查时尚未出现，不依赖后续 exists() 推断该次结果。"""


class _ProcessError(UpdateError):
    """Keep the native error before any cleanup/snapshot overwrites GetLastError."""
    def __init__(self, operation, pid, winerror):
        self.pid, self.winerror = pid, winerror
        super().__init__(f'{operation}：{pid}（Windows 错误码 {winerror}）')


class UpdateCancelled(UpdateError):
    """用户取消更新。"""


class _UnsafeLaunch(UpdateError):
    """新进程无法确认退出；必须保留新目标及旧备份，不允许覆盖。"""


def parse_version(value: str) -> tuple[int, ...]:
    """保留两段元组兼容性；零 patch 归一为两段，所有比较使用此结果。"""
    if not isinstance(value, str) or not _VERSION.fullmatch(value):
        raise UpdateError('版本必须是数字 major.minor 或 major.minor.patch，例如 2.15 或 2.15.1')
    result = tuple(int(p) for p in value.split('.'))
    if any(p > 65535 for p in result):
        raise UpdateError('版本段超出 PE 范围')
    return result[:2] if len(result) == 3 and result[2] == 0 else result


def _json_bytes(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'),
                      allow_nan=False).encode('utf-8')


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise UpdateError('JSON 不允许重复字段')
        result[key] = value
    return result


def _decode_json(data: bytes):
    try:
        return json.loads(data.decode('utf-8'), object_pairs_hook=_unique_object,
                          parse_constant=lambda _: (_ for _ in ()).throw(
                              UpdateError('JSON 不允许非有限数值')))
    except (UnicodeError, ValueError, RecursionError) as exc:
        raise UpdateError('JSON 格式无效') from exc


def verify_manifest(manifest: dict, public_key=PUBLIC_KEY) -> dict:
    if not isinstance(manifest, dict) or set(manifest) != set((*_FIELDS, 'sig')):
        raise UpdateError('清单必须包含固定字段及签名 sig')
    try:
        if len(_json_bytes(manifest)) > MAX_MANIFEST_BYTES:
            raise UpdateError('清单过大')
    except (TypeError, UnicodeError) as exc:
        raise UpdateError('清单类型无效') from exc
    if manifest['product'] not in (PRODUCT, LEGACY_PRODUCT):
        raise UpdateError('清单产品不匹配')
    version = manifest['version']
    parse_version(version)
    prefix = 'ugreen-' if manifest['product'] == LEGACY_PRODUCT else ''
    expected = f'{version}/{prefix}NAS-SSH-Client-v{version}.exe'
    if manifest['package'] != expected:
        raise UpdateError('包路径必须与版本和产品精确匹配')
    if type(manifest['size']) is not int or not 0 < manifest['size'] <= MAX_PACKAGE_BYTES:
        raise UpdateError('包大小无效或超出限制')
    if not isinstance(manifest['sha256'], str) or not re.fullmatch('[0-9a-f]{64}', manifest['sha256']):
        raise UpdateError('SHA256 必须是 64 位小写十六进制')
    if not isinstance(manifest['notes'], str) or len(manifest['notes'].encode('utf-8')) > 8192:
        raise UpdateError('更新说明无效或过长')
    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec, utils
        sig = base64.b64decode(manifest['sig'], validate=True)
        if len(sig) != 64:
            raise UpdateError('签名必须是 64 字节 P1363')
        key = serialization.load_der_public_key(base64.b64decode(public_key, validate=True))
        if not isinstance(key, ec.EllipticCurvePublicKey) or not isinstance(key.curve, ec.SECP256R1):
            raise UpdateError('公钥必须是 ECDSA P-256 SPKI')
        der = utils.encode_dss_signature(int.from_bytes(sig[:32], 'big'),
                                        int.from_bytes(sig[32:], 'big'))
        key.verify(der, _json_bytes([manifest[k] for k in _FIELDS]), ec.ECDSA(hashes.SHA256()))
    except (InvalidSignature, ValueError, TypeError) as exc:
        raise UpdateError('清单签名无效') from exc
    return {k: manifest[k] for k in (*_FIELDS, 'sig')}


def validate_source(source: str) -> str:
    if not isinstance(source, str) or len(source) > 2048 or any(ord(c) <= 32 for c in source):
        raise UpdateError('更新源格式无效')
    try:
        url = urlsplit(source)
        address = ipaddress.IPv4Address(url.hostname or '')
        port = url.port
    except ValueError as exc:
        raise UpdateError('更新源必须使用局域网 IPv4 字面地址') from exc
    lan = any(address in ipaddress.IPv4Network(net) for net in
              ('10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16', '127.0.0.0/8'))
    if (url.scheme not in ('http', 'https') or not lan or url.username is not None
            or url.password is not None or '?' in source or '#' in source
            or '\\' in source or '%' in source or (port is not None and not 1 <= port <= 65535)):
        raise UpdateError('仅允许无凭据、无查询参数的 RFC1918/loopback 更新源')
    if not re.fullmatch(r'/(?:[A-Za-z0-9_-]+/)*', url.path):
        raise UpdateError('更新源路径必须是无穿越的目录并以 / 结尾')
    return source


def _safe_path(value, *, exists=False, directory=False) -> Path:
    path = Path(os.path.abspath(os.fspath(value)))
    for component in (*reversed(path.parents), path):
        try:
            info = component.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
            raise UpdateError('拒绝符号链接、junction 或 reparse 路径')
    if exists and not path.exists():
        raise _MissingPath('路径不存在')
    if path.exists() and (path.is_dir() if not directory else not path.is_dir()):
        raise UpdateError('路径类型错误')
    return path


def _hash_file(path) -> str:
    path = _safe_path(path, exists=True)
    if not 0 < path.stat().st_size <= MAX_PACKAGE_BYTES:
        raise UpdateError('文件大小超出限制')
    digest = hashlib.sha256()
    total = 0
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(CHUNK_SIZE), b''):
            total += len(chunk)
            if total > MAX_PACKAGE_BYTES:
                raise UpdateError('读取中文件大小超出限制')
            digest.update(chunk)
    return digest.hexdigest()


def _matches_manifest(path, manifest) -> bool:
    """v2.13: 大小 + SHA-256 双校验；任何异常/不一致一律 False（绝不复用坏包）。"""
    try:
        if path.stat().st_size != manifest['size']:
            return False
        return _hash_file(path) == manifest['sha256']
    except Exception:  # noqa: BLE001
        return False


def _reuse_cached_package(final, manifest, public_key) -> bool:
    """v2.13: 已存在同内容下载包时直接复用——重复点击「下载更新」不再整包重拉。

    与正常下载完成后完全同级的校验（size + SHA-256 + 签名级 verify_package），
    任何一步失败都返回 False，由本次下载流程重新拉取并覆盖。
    """
    if not final.is_file():
        return False
    if not _matches_manifest(final, manifest):
        return False
    try:
        verify_package(final, manifest, public_key)
    except Exception:  # noqa: BLE001
        return False
    return True


def _cleanup_duplicate_packages(final, manifest) -> None:
    """v2.13: 清理 downloads 目录中与当前包字节完全相同的其它副本。

    历史版本用随机后缀命名下载包，重复下载会在目录里堆积多个 20MB 副本；
    这里只删除「大小 + SHA-256 与当前清单完全一致」的冗余文件，其它内容保守保留。
    """
    try:
        for cand in final.parent.glob('NAS-SSH-Client-*.exe'):
            if cand == final or not cand.is_file():
                continue
            if _matches_manifest(cand, manifest):
                cand.unlink()
    except OSError:
        pass


def _read_pe_info(path) -> dict:
    path = _safe_path(path, exists=True)
    if not 0 < path.stat().st_size <= MAX_PACKAGE_BYTES:
        raise UpdateError('PE 文件过大或为空')
    with path.open('rb') as stream:
        header = stream.read(64)
        if len(header) != 64 or header[:2] != b'MZ':
            raise UpdateError('文件不是 PE')
        offset = int.from_bytes(header[60:64], 'little')
        if offset < 64 or offset + 24 > path.stat().st_size:
            raise UpdateError('PE 头偏移无效')
        stream.seek(offset)
        if stream.read(4) != b'PE\0\0':
            raise UpdateError('PE 头无效')
    if os.name != 'nt':
        raise UpdateError('PE 版本资源检查仅支持 Windows')
    lib = ctypes.WinDLL('version', use_last_error=True)
    lib.GetFileVersionInfoSizeW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD)]
    lib.GetFileVersionInfoSizeW.restype = wintypes.DWORD
    lib.GetFileVersionInfoW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID]
    lib.GetFileVersionInfoW.restype = wintypes.BOOL
    lib.VerQueryValueW.argtypes = [wintypes.LPCVOID, wintypes.LPCWSTR,
                                 ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.UINT)]
    lib.VerQueryValueW.restype = wintypes.BOOL
    ignored = wintypes.DWORD()
    length = lib.GetFileVersionInfoSizeW(str(path), ctypes.byref(ignored))
    if not 0 < length <= 1024 * 1024:
        raise UpdateError('PE 版本资源缺失或过大')
    buffer = ctypes.create_string_buffer(length)
    if not lib.GetFileVersionInfoW(str(path), 0, length, buffer):
        raise UpdateError('无法读取 PE 版本资源')

    def query(key):
        ptr, count = ctypes.c_void_p(), wintypes.UINT()
        if not lib.VerQueryValueW(buffer, key, ctypes.byref(ptr), ctypes.byref(count)):
            raise UpdateError('PE 版本字段缺失')
        return ptr, count.value

    ptr, count = query('\\VarFileInfo\\Translation')
    if not count or count % 4 or count > 256:
        raise UpdateError('PE 翻译表无效')
    translations = ctypes.string_at(ptr, count)
    results = []
    for n in range(0, count, 4):
        lang = int.from_bytes(translations[n:n + 2], 'little')
        codepage = int.from_bytes(translations[n + 2:n + 4], 'little')
        info = {}
        for key in ('FileVersion', 'ProductName', 'FileDescription'):
            ptr, chars = query(f'\\StringFileInfo\\{lang:04x}{codepage:04x}\\{key}')
            if not 1 <= chars <= 512:
                raise UpdateError('PE 字符串资源长度无效')
            info[key] = ctypes.wstring_at(ptr, chars).rstrip('\0')
        results.append(info)
    if any(info != results[0] for info in results):
        raise UpdateError('PE 多语言版本资源不一致')
    return results[0]


def read_pe_version(path) -> str:
    return _read_pe_info(path)['FileVersion']


def _pe_short(version: str) -> tuple[int, ...]:
    if not isinstance(version, str):
        raise UpdateError('PE FileVersion 格式无效')
    # 旧版：major.minor.YYYY.MDD[-HHMM]，年份绝不能当作 patch。
    legacy = re.fullmatch(r'([0-9]{1,5}\.[0-9]{1,5})\.([0-9]{4})\.([0-9]{3,4})(?:-([0-9]{4}))?', version)
    # v2.12–v2.14 also used major.minor.YYYYMMDD-HHMM. Both dated
    # forms validate the full calendar/time; the date is never a version segment.
    dated = re.fullmatch(r'([0-9]{1,5}\.[0-9]{1,5}(?:\.[0-9]{1,5})?)\.([0-9]{8})-([0-9]{4})', version)
    try:
        if legacy:
            short, year, month_day, clock = legacy.groups()
            day, clock = month_day.zfill(4), clock or '0000'
            datetime(int(year), int(day[:2]), int(day[2:]), int(clock[:2]), int(clock[2:]))
            return parse_version(short)
        if dated:
            short, day, clock = dated.groups()
            datetime(int(day[:4]), int(day[4:6]), int(day[6:]), int(clock[:2]), int(clock[2:]))
            return parse_version(short)
        return parse_version(version)
    except ValueError as exc:
        raise UpdateError('PE FileVersion 格式或日期无效') from exc


def pe_version(version: str) -> str:
    """从已验证的 PE 字符串提取发布版本，保留旧 minor 的前导零显示。"""
    parts = _pe_short(version)
    return '.'.join(version.split('.')[:len(parts)])


def _product_info(path) -> dict:
    info = _read_pe_info(path)
    if info['ProductName'] != PE_PRODUCT or info['FileDescription'] != PE_PRODUCT:
        raise UpdateError('PE 产品名称或描述不匹配')
    _pe_short(info['FileVersion'])
    return info


def verify_package(path, manifest, public_key=PUBLIC_KEY):
    manifest = verify_manifest(manifest, public_key)
    path = _safe_path(path, exists=True)
    if path.stat().st_size != manifest['size']:
        raise UpdateError('包长度与清单不符')
    if _hash_file(path) != manifest['sha256']:
        raise UpdateError('包 SHA256 与清单不符')
    if _pe_short(_product_info(path)['FileVersion']) != parse_version(manifest['version']):
        raise UpdateError('PE FileVersion 与清单版本不符')


class UpdateClient:
    def __init__(self, source=DEFAULT_SOURCE, current='2.09', directory=None,
                 public_key=PUBLIC_KEY, *, share_source=None):
        self.source = validate_source(source)
        self.share_source = None
        self._share = None
        if share_source is not None:
            from share_source import ShareError, ShareSource
            try:
                self._share = ShareSource(share_source)
            except ShareError as exc:
                raise UpdateError(f'匿名分享更新源无效：{exc}') from exc
            self.share_source = self._share.source
        self.selected_source = None
        self.selected_label = ''
        self.current = parse_version(current)
        if directory is None:
            raise UpdateError('必须提供更新专用目录')
        self.directory = _safe_path(directory, directory=True)
        self.public_key = public_key
        self.manifest = None
        self.downloaded_path = None
        self._gate = threading.Lock()
        self._cancel = threading.Event()
        self._loop = None
        self._task = None
        self._status = dict(busy=False, state='idle', message='尚未检查更新',
                            progress=0.0, available=False, version='', notes='',
                            source='', source_label='', selected_source='', selected_label='',
                            configured_lan=self.source, configured_share=self.share_source or '',
                            warning='', error='', source_errors={})

    def status(self) -> dict:
        return dict(self._status, source_errors=dict(self._status['source_errors']))

    def _actual_source(self, source):
        label = '在线更新（局域网源）' if source == self.source else self._share.label
        self._status.update(source=source, source_label=label)
        return label

    def _select_source(self, source):
        self.selected_source = source
        self.selected_label = self._actual_source(source)
        self._status.update(selected_source=source, selected_label=self.selected_label)

    def _fallback(self, exc):
        self._cancelled()
        warning = f'在线更新失败：{exc}；正在回落到备用源（匿名分享）'
        self._status.update(message=warning, warning=warning)
        self._status['source_errors'][self.source] = str(exc)

    async def _read_manifest(self, source):
        self._cancelled()
        self._actual_source(source)
        if source == self.source:
            data = bytearray()
            await self._stream(self.source + 'latest.json', MAX_MANIFEST_BYTES,
                               CHECK_TIMEOUT, lambda chunk, _: data.extend(chunk))
            data = bytes(data)
        else:
            from share_source import ShareError
            try:
                data = await self._share.read_manifest(
                    timeout=SHARE_CHECK_TIMEOUT, cancelled=self._cancel.is_set)
            except ShareError as exc:
                raise UpdateError(f'匿名分享清单读取失败：{exc}') from exc
        self._cancelled()
        if len(data) > MAX_MANIFEST_BYTES:
            raise UpdateError('清单过大')
        manifest = verify_manifest(_decode_json(data), self.public_key)
        self._cancelled()
        return manifest

    def cancel(self):
        self._cancel.set()
        if self._loop and self._task:
            task = self._task
            try:
                self._loop.call_soon_threadsafe(task.cancel)
            except RuntimeError:
                pass

    def _begin(self, state, message):
        if not self._gate.acquire(blocking=False):
            raise UpdateError('已有更新操作正在进行')
        self._cancel.clear()
        self._loop = asyncio.get_running_loop()
        self._task = asyncio.current_task()
        self._status.update(busy=True, state=state, message=message, progress=0.0,
                            source='', source_label='', warning='', error='', source_errors={})

    def _end(self):
        self._task = None
        self._loop = None
        self._status['busy'] = False
        self._gate.release()

    def _cancelled(self):
        if self._cancel.is_set():
            raise UpdateCancelled('更新已取消')
        if self._task is not None and self._task.cancelling():
            raise asyncio.CancelledError()

    async def _stream(self, url, limit, timeout, consumer):
        import aiohttp
        connector = aiohttp.TCPConnector(limit=1)
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout),
                                         trust_env=False, auto_decompress=False,
                                         connector=connector) as session:
            async with session.get(url, allow_redirects=False, proxy=None,
                                   headers={'Accept-Encoding': 'identity'}) as response:
                if response.status != 200:
                    raise UpdateError(f'更新服务器返回 HTTP {response.status}，不接受重定向')
                if response.headers.get('Content-Encoding', 'identity').lower() != 'identity':
                    raise UpdateError('不接受压缩响应')
                length = response.content_length
                if length is not None and (length < 0 or length > limit):
                    raise UpdateError('响应长度超出限制')
                total = 0
                async for chunk in response.content.iter_chunked(CHUNK_SIZE):
                    self._cancelled()
                    total += len(chunk)
                    if total > limit:
                        raise UpdateError('响应超过允许大小')
                    consumer(chunk, total)
                self._cancelled()
                if length is not None and total != length:
                    raise UpdateError('响应不完整')
                return total

    async def check(self):
        self._begin('checking', '正在检查在线更新')
        self.manifest = None
        self.downloaded_path = None
        self.selected_source = None
        self.selected_label = ''
        self._status.update(available=False, version='', notes='',
                            selected_source='', selected_label='')
        try:
            source = self.source
            try:
                manifest = await self._read_manifest(source)
            except (asyncio.CancelledError, UpdateCancelled):
                raise
            except Exception as exc:
                self._cancelled()
                if self._share is None:
                    raise
                self._fallback(exc)
                source = self.share_source
                manifest = await self._read_manifest(source)
            self._cancelled()
            self.manifest = manifest
            self._select_source(source)
            available = parse_version(manifest['version']) > self.current
            self._status.update(state='available' if available else 'current',
                                message='发现新版本' if available else '无需更新',
                                available=available, version=manifest['version'], notes=manifest['notes'],
                                error='', source_errors={})
            return dict(manifest)
        except (asyncio.CancelledError, UpdateCancelled):
            self._status.update(state='cancelled', message='检查已取消')
            raise
        except Exception as exc:
            self._status['source_errors'][self._status['source']] = str(exc)
            self._status.update(state='error', message=f'检查失败：{exc}', error=str(exc))
            raise
        finally:
            self._end()

    async def _download_attempt(self, source, manifest):
        self._cancelled()
        self._actual_source(source)
        self._status['progress'] = 0.0
        _safe_path(self.directory, directory=True)
        self.directory.mkdir(parents=True, exist_ok=True)
        # v2.13: 下载包按清单 SHA-256 确定性命名——同一个包永远落在同一文件名上。
        # 重复点击「下载更新」时直接复用已验证的本地包，不再整包重拉、不再堆积随机名副本。
        name = f'NAS-SSH-Client-v{manifest["version"]}-{manifest["sha256"][:32]}.exe'
        final = _safe_path(self.directory / name)
        partial = _safe_path(self.directory / (name + '.part'))
        partial.unlink(missing_ok=True)
        if _reuse_cached_package(final, manifest, self.public_key):
            self._status['progress'] = 1.0
            _cleanup_duplicate_packages(final, manifest)
            return str(final)
        digest = hashlib.sha256()
        received = 0
        created = False
        try:
            with partial.open('xb') as output:
                created = True

                def consume(chunk, total):
                    nonlocal received
                    self._cancelled()
                    received += len(chunk)
                    if received > manifest['size'] or total != received:
                        raise UpdateError('下载响应长度超出限制或累计长度不符')
                    output.write(chunk)
                    digest.update(chunk)
                    self._status['progress'] = received / manifest['size']

                if source == self.source:
                    # 哈希缓存键由客户端生成，不接受清单提供任意 URL 或凭据。
                    package_url = self.source + manifest['package'] + '?sha256=' + manifest['sha256']
                    total = await self._stream(package_url, manifest['size'],
                                               DOWNLOAD_TIMEOUT, consume)
                else:
                    from share_source import ShareError
                    try:
                        total = await self._share.stream_package(
                            manifest['package'], manifest['size'], consume,
                            timeout=DOWNLOAD_TIMEOUT, cancelled=self._cancel.is_set)
                    except ShareError as exc:
                        raise UpdateError(f'匿名分享下载失败：{exc}') from exc
                self._cancelled()
                output.flush()
                os.fsync(output.fileno())
            if (total != manifest['size'] or received != manifest['size']
                    or digest.hexdigest() != manifest['sha256']):
                raise UpdateError('下载包长度或 SHA256 不符')
            # 完整同步验证后才允许改名，取消不会遗留验证线程或未验证 EXE。
            verify_package(partial, manifest, self.public_key)
            self._cancelled()
            _safe_path(partial, exists=True)
            _safe_path(final)
            os.replace(partial, final)
            # v2.13: 顺手清掉历史随机名残留的同内容副本（含旧版堆积）
            _cleanup_duplicate_packages(final, manifest)
            return str(final)
        finally:
            if created:
                partial.unlink(missing_ok=True)

    async def download(self):
        self._begin('downloading', '正在下载更新')
        self.downloaded_path = None
        try:
            self._cancelled()
            if self.manifest is None:
                raise UpdateError('请先检查更新')
            manifest = verify_manifest(self.manifest, self.public_key)
            if parse_version(manifest['version']) <= self.current:
                raise UpdateError('禁止同版更新或降级')
            source = self.selected_source or self.source
            try:
                result = await self._download_attempt(source, manifest)
            except (asyncio.CancelledError, UpdateCancelled):
                raise
            except Exception as exc:
                self._cancelled()
                if source != self.source or self._share is None:
                    raise
                self._fallback(exc)
                self._status['progress'] = 0.0
                remote = await self._read_manifest(self.share_source)
                if any(remote[key] != manifest[key] for key in _FIELDS):
                    raise UpdateError('匿名分享清单与已选清单不一致，拒绝替换本次更新包')
                self._cancelled()
                source = self.share_source
                result = await self._download_attempt(source, manifest)
            self.downloaded_path = result
            self._select_source(source)
            self._status.update(state='downloaded', message='下载及验证成功', progress=1.0,
                                error='', source_errors={})
            return result
        except (asyncio.CancelledError, UpdateCancelled):
            self._status.update(state='cancelled', message='下载已取消')
            raise
        except Exception as exc:
            self._status['source_errors'][self._status['source']] = str(exc)
            self._status.update(state='error', message=f'下载失败：{exc}', error=str(exc))
            raise
        finally:
            self._end()


def _write_json(path, value):
    path = _safe_path(path)
    data = _json_bytes(value)
    if len(data) > MAX_JOB_BYTES:
        raise UpdateError('交接文件过大')
    temporary = path.with_name(path.name + '.' + secrets.token_hex(8) + '.tmp')
    try:
        with temporary.open('xb') as output:
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
        _safe_path(path)
        _atomic_replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _read_json(path, limit=MAX_JOB_BYTES):
    path = _safe_path(path, exists=True)
    with path.open('rb') as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise UpdateError('交接文件超过限制')
    return _decode_json(data)


class _Windows:
    """句柄均为指针宽度；旧进程只等待，新进程单独置入 Job Object。"""
    def __init__(self):
        if os.name != 'nt':
            raise UpdateError('更新助手仅支持 Windows')
        self.k = ctypes.WinDLL('kernel32', use_last_error=True)
        prototypes = {
            'OpenProcess': ([wintypes.DWORD, wintypes.BOOL, wintypes.DWORD], wintypes.HANDLE),
            'CloseHandle': ([wintypes.HANDLE], wintypes.BOOL),
            'WaitForSingleObject': ([wintypes.HANDLE, wintypes.DWORD], wintypes.DWORD),
            'GetProcessTimes': ([wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4, wintypes.BOOL),
            'QueryFullProcessImageNameW': ([wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                           ctypes.POINTER(wintypes.DWORD)], wintypes.BOOL),
            'CreateToolhelp32Snapshot': ([wintypes.DWORD, wintypes.DWORD], wintypes.HANDLE),
            'CreateJobObjectW': ([wintypes.LPVOID, wintypes.LPCWSTR], wintypes.HANDLE),
            'AssignProcessToJobObject': ([wintypes.HANDLE, wintypes.HANDLE], wintypes.BOOL),
            'TerminateJobObject': ([wintypes.HANDLE, wintypes.UINT], wintypes.BOOL),
            'SetInformationJobObject': ([wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD], wintypes.BOOL),
            'QueryInformationJobObject': ([wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID,
                                          wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)], wintypes.BOOL),
        }
        for name, (args, result) in prototypes.items():
            function = getattr(self.k, name)
            function.argtypes, function.restype = args, result

    def close(self, handle):
        if handle:
            self.k.CloseHandle(handle)

    def open(self, pid):
        handle = self.k.OpenProcess(0x100000 | 0x1000, False, pid)
        if not handle:
            raise _ProcessError('无法捕获进程句柄', pid, ctypes.get_last_error())
        return handle

    def identity(self, handle):
        creation, exit_time, kernel, user = (wintypes.FILETIME() for _ in range(4))
        if not self.k.GetProcessTimes(handle, ctypes.byref(creation), ctypes.byref(exit_time),
                                      ctypes.byref(kernel), ctypes.byref(user)):
            raise UpdateError(f'无法读取进程创建时间（Windows 错误码 {ctypes.get_last_error()}）')
        return (creation.dwHighDateTime << 32) | creation.dwLowDateTime

    def image(self, handle):
        buffer, length = ctypes.create_unicode_buffer(32768), wintypes.DWORD(32768)
        if not self.k.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(length)):
            raise UpdateError(f'无法核对进程映像路径（Windows 错误码 {ctypes.get_last_error()}）')
        return Path(os.path.abspath(buffer.value))

    def exited(self, handle):
        result = self.k.WaitForSingleObject(handle, 0)
        if result not in (0, 258):
            raise UpdateError('等待进程句柄失败')
        return result == 0

    def parents(self):
        class Entry(ctypes.Structure):
            _fields_ = [('dwSize', wintypes.DWORD), ('cntUsage', wintypes.DWORD),
                        ('th32ProcessID', wintypes.DWORD), ('th32DefaultHeapID', ctypes.c_size_t),
                        ('th32ModuleID', wintypes.DWORD), ('cntThreads', wintypes.DWORD),
                        ('th32ParentProcessID', wintypes.DWORD), ('pcPriClassBase', wintypes.LONG),
                        ('dwFlags', wintypes.DWORD), ('szExeFile', wintypes.WCHAR * 260)]
        for name in ('Process32FirstW', 'Process32NextW'):
            function = getattr(self.k, name)
            function.argtypes = [wintypes.HANDLE, ctypes.POINTER(Entry)]
            function.restype = wintypes.BOOL
        snapshot = self.k.CreateToolhelp32Snapshot(2, 0)
        if snapshot == ctypes.c_void_p(-1).value or not snapshot:
            raise UpdateError('无法读取父进程快照')
        result = {}
        try:
            entry = Entry()
            entry.dwSize = ctypes.sizeof(entry)
            success = self.k.Process32FirstW(snapshot, ctypes.byref(entry))
            if not success:
                raise UpdateError('进程快照为空')
            while success:
                result[entry.th32ProcessID] = entry.th32ParentProcessID
                success = self.k.Process32NextW(snapshot, ctypes.byref(entry))
            error = ctypes.get_last_error()
            if error != 18:  # ERROR_NO_MORE_FILES; partial snapshots cannot prove absence.
                raise UpdateError(f'进程快照不完整（Windows 错误码 {error}）')
        finally:
            self.close(snapshot)
        return result

    def _parent_record(self, child, parents):
        """Only optional outer ancestors may be absent; required records never use this."""
        pid = child['pid']
        if pid not in parents:
            raise UpdateError(f'父进程快照缺少客户端：PID {pid}')
        parent = parents[pid]
        if not parent:
            return None
        context = f'外层父进程检查（子 PID {pid}，父 PID {parent}）'
        try:
            try:
                handle = self.open(parent)
            except _ProcessError as exc:
                if exc.winerror != 87:  # ERROR_INVALID_PARAMETER for a vanished PID.
                    raise
                fresh = self.parents()
                if pid in fresh and fresh[pid] == parent and parent not in fresh:
                    return None
                raise
            try:
                if self.exited(handle):
                    return None
                created = self.identity(handle)
                # A newer process using the former parent's PID cannot be this ancestor.
                if created > child['created']:
                    return None
                try:
                    image = self.image(handle)
                except UpdateError:
                    if self.exited(handle):
                        return None
                    raise
                if self.exited(handle):
                    return None
                return {'pid': parent, 'created': created}, image
            finally:
                self.close(handle)
        except UpdateError as exc:
            raise UpdateError(f'{context}：{exc}') from exc

    def capture_current(self, target):
        parents = self.parents()
        pid = os.getpid()
        handle = self.open(pid)
        try:
            if self.exited(handle) or self.image(handle) != target:
                raise UpdateError('交接只能针对当前运行的客户端 EXE')
            records = [{'pid': pid, 'created': self.identity(handle)}]
        finally:
            self.close(handle)
        seen = {pid}
        while True:
            candidate = self._parent_record(records[-1], parents)
            if candidate is None:
                break
            record, image = candidate
            if record['pid'] in seen:
                raise UpdateError('客户端父进程链循环')
            if image != target:
                break
            seen.add(record['pid'])
            records.append(record)
            if len(records) > 8:
                raise UpdateError('客户端父进程链过长')
        return records

    def capture_old(self, records, target):
        handles = []
        try:
            parents = self.parents()
            # 单 EXE 助手本身也可能有 bootloader 父进程；越过同助手映像。
            pid = os.getpid()
            helper_image = Path(os.path.abspath(sys.executable))
            seen = set()
            while pid and pid not in seen:
                seen.add(pid)
                parent = parents.get(pid, 0)
                if parent == records[0]['pid']:
                    break
                handle = self.open(parent)
                try:
                    if self.image(handle) != helper_image:
                        raise UpdateError('助手不是由旧客户端启动')
                finally:
                    self.close(handle)
                pid = parent
            else:
                raise UpdateError('助手父进程链无效')
            for index, record in enumerate(records):
                handle = self.open(record['pid'])
                handles.append(handle)
                if (self.exited(handle) or self.identity(handle) != record['created']
                        or self.image(handle) != target):
                    raise UpdateError('旧进程身份已变化，拒绝更新')
                if record['pid'] not in parents:
                    raise UpdateError('父进程快照缺少旧客户端')
                parent = parents[record['pid']]
                if index + 1 < len(records):
                    if parent != records[index + 1]['pid']:
                        raise UpdateError('旧客户端父进程链不匹配')
                else:
                    candidate = self._parent_record(record, parents)
                    if candidate is not None and candidate[1] == target:
                        raise UpdateError('遗漏同文件旧父进程')
            return handles
        except BaseException:
            for handle in handles:
                self.close(handle)
            raise

    def wait_old(self, handles, timeout):
        deadline = time.monotonic() + timeout
        while not all(self.exited(h) for h in handles):
            if time.monotonic() >= deadline:
                raise UpdateError('旧进程未及时退出；不会强杀旧程序')
            time.sleep(0.1)

    def launch(self, target, args):
        return _OwnedProcess(self, target, args)


class _OwnedProcess:
    def __init__(self, windows, target, args):
        self.windows = windows
        self.job = windows.k.CreateJobObjectW(None, None)
        self.process = None
        assigned = False
        if not self.job:
            raise UpdateError('无法创建独立新进程 Job')
        try:
            self.process = subprocess.Popen([str(target), *args], cwd=str(target.parent),
                                            close_fds=True, creationflags=0x4 | 0x200)
            if not windows.k.AssignProcessToJobObject(self.job, int(self.process._handle)):
                raise UpdateError('无法隔离新应用进程树')
            assigned = True
            ntdll = ctypes.WinDLL('ntdll', use_last_error=True)
            ntdll.NtResumeProcess.argtypes = [wintypes.HANDLE]
            ntdll.NtResumeProcess.restype = wintypes.LONG
            if ntdll.NtResumeProcess(int(self.process._handle)) != 0:
                raise UpdateError('无法启动新应用')
        except BaseException:
            try:
                if self.process:
                    if assigned:
                        self.stop()
                    else:
                        # 分配 Job 失败时线程仍挂起，不可能已创建子进程。
                        self.process.kill()
                        self.process.wait(timeout=10)
            except BaseException as exc:
                raise _UnsafeLaunch('新进程无法确认退出，保留新文件及旧备份') from exc
            finally:
                windows.close(self.job)
                self.job = None
            raise

    def alive(self):
        return self.process.poll() is None

    def stop(self):
        if not self.windows.k.TerminateJobObject(self.job, 1):
            raise UpdateError('无法停止本助手启动的新进程树，禁止回滚覆盖')
        deadline = time.monotonic() + 15
        # JOBOBJECT_BASIC_ACCOUNTING_INFORMATION，固定 DWORD 与 LARGE_INTEGER。
        class Accounting(ctypes.Structure):
            _fields_ = [('times', ctypes.c_int64 * 4), ('faults', wintypes.DWORD),
                        ('total', wintypes.DWORD), ('active', wintypes.DWORD), ('terminated', wintypes.DWORD)]
        while True:
            info = Accounting()
            if not self.windows.k.QueryInformationJobObject(self.job, 1, ctypes.byref(info),
                                                             ctypes.sizeof(info), None):
                raise UpdateError('无法确认新进程树已退出，禁止回滚覆盖')
            if info.active == 0:
                break
            if time.monotonic() >= deadline:
                raise UpdateError('新进程树仍未退出，禁止回滚覆盖')
            time.sleep(0.1)
        self.process.wait(timeout=5)

    def release(self):
        # 不设置 KILL_ON_JOB_CLOSE，成功后关闭 Job 句柄不会停止应用。
        self.windows.close(self.job)
        self.job = None


class Handoff:
    def __init__(self, job_path, ready_path, process):
        self.job_path = job_path
        self.ready_path = ready_path
        self.process = process

    def check_running(self):
        code = self.process.poll()
        if code is not None:
            _log(Path(self.job_path).parent, f'主程序检测到更新助手提前退出，退出码 {code}')
            raise UpdateError(f'更新助手提前退出（退出码 {code}，详见更新日志）')


def prepare_handoff(target, package, manifest, data_dir, server_url=DEFAULT_SOURCE, *, preflight=False):
    """校验并启动独立助手。预检任务只确认就绪，不允许替换。"""
    manifest = verify_manifest(manifest)
    source = validate_source(server_url)
    target = _safe_path(target, exists=True)
    if not _TARGET.fullmatch(target.name):
        raise UpdateError('目标必须是 NAS-SSH-Client 命名的 EXE（文件名被改动则无法安全更新）')
    if not getattr(sys, 'frozen', False) or _safe_path(sys.executable, exists=True) != target:
        raise UpdateError('交接只能由目标单 EXE 自身发起')
    old_version = _product_info(target)['FileVersion']
    if parse_version(manifest['version']) <= _pe_short(old_version):
        raise UpdateError('禁止同版更新或降级')
    package = _safe_path(package, exists=True)
    if package == target:
        raise UpdateError('更新包不得是旧目标文件')
    verify_package(package, manifest)
    windows = _Windows()
    records = windows.capture_current(target)
    root = _safe_path(Path(data_dir) / 'updates', directory=True)
    root.mkdir(parents=True, exist_ok=True)
    work = root / ('handoff-' + secrets.token_hex(16))
    work.mkdir()
    # A locally prefixed client keeps that filename convention for its helper too.
    helper = work / ('ugreen-NAS-SSH-Updater.exe' if target.name.casefold().startswith('ugreen-') else 'NAS-SSH-Updater.exe')
    shutil.copyfile(package, helper)
    verify_package(helper, manifest)
    token = secrets.token_hex(32)
    job_path, ready_path = work / 'job.json', work / 'ready.json'
    job = dict(schema=1, product=PRODUCT, manifest=manifest, target=str(target),
               helper=str(helper), old_hash=_hash_file(target), old_version=old_version,
               processes=records, ready=str(ready_path), commit=str(work / 'commit.json'),
               health=str(work / 'health.json'), token=token, restart_args=[], source=source,
               created=time.time())
    _write_json(job_path, job)
    if preflight:
        _write_json(work / 'probe.json', {'token': token})
    _log(work, '主程序正在启动更新助手预检' if preflight else '主程序正在启动更新助手')
    try:
        # 每次都让 PyInstaller 独立解包，避免沿用旧客户端的运行环境。
        env = {**os.environ, 'PYINSTALLER_RESET_ENVIRONMENT': '1'}
        process = subprocess.Popen([str(helper), '--update-helper', str(job_path)], cwd=str(work),
                                   close_fds=True, creationflags=0x8 | 0x200, env=env)
    except OSError as exc:
        _log(work, f'Windows 无法启动独立更新助手：{exc}')
        raise UpdateError(f'Windows 无法启动独立更新助手：{exc}') from exc
    return Handoff(str(job_path), str(ready_path), process)


def _validate_job(job_path, *, runtime=True):
    job_path = _safe_path(job_path, exists=True)
    job = _read_json(job_path)
    fields = {'schema', 'product', 'manifest', 'target', 'helper', 'old_hash', 'old_version',
              'processes', 'ready', 'commit', 'health', 'token', 'restart_args', 'source', 'created'}
    if not isinstance(job, dict) or set(job) != fields or job['schema'] != 1 or job['product'] not in (PRODUCT, LEGACY_PRODUCT):
        raise UpdateError('交接任务格式无效')
    if not isinstance(job['token'], str) or not re.fullmatch('[0-9a-f]{64}', job['token']):
        raise UpdateError('交接 token 无效')
    if type(job['created']) not in (int, float) or not 0 <= time.time() - job['created'] <= 600:
        raise UpdateError('交接任务已过期')
    if not isinstance(job['old_hash'], str) or not re.fullmatch('[0-9a-f]{64}', job['old_hash']):
        raise UpdateError('旧文件哈希无效')
    target = _safe_path(job['target'], exists=True)
    if str(target) != job['target'] or not _TARGET.fullmatch(target.name):
        raise UpdateError('交接目标不是规范客户端 EXE 路径')
    work = job_path.parent
    if (job_path.name != 'job.json' or not re.fullmatch('handoff-[0-9a-f]{32}', work.name)
            or work.parent.name != 'updates' or target.is_relative_to(work)):
        raise UpdateError('交接目录边界无效')
    helper_name = 'ugreen-NAS-SSH-Updater.exe' if job['product'] == LEGACY_PRODUCT else 'NAS-SSH-Updater.exe'
    if (job['product'] == PRODUCT and target.name.casefold().startswith('ugreen-')
            and job['helper'] == str(work / 'ugreen-NAS-SSH-Updater.exe')):
        helper_name = 'ugreen-NAS-SSH-Updater.exe'
    for key, name in (('helper', helper_name), ('ready', 'ready.json'),
                      ('commit', 'commit.json'), ('health', 'health.json')):
        expected = work / name
        if job[key] != str(expected):
            raise UpdateError('交接文件必须位于唯一更新目录')
        _safe_path(expected, exists=(key == 'helper'))
    if runtime and (not getattr(sys, 'frozen', False)
                    or _safe_path(sys.executable, exists=True) != Path(job['helper'])):
        raise UpdateError('助手运行路径与交接任务不符')
    if job['restart_args'] != []:
        raise UpdateError('不接受任意重启参数')
    validate_source(job['source'])
    manifest = verify_manifest(job['manifest'])
    if parse_version(manifest['version']) <= _pe_short(job['old_version']):
        raise UpdateError('交接禁止降级或同版替换')
    records = job['processes']
    if not isinstance(records, list) or not 1 <= len(records) <= 8:
        raise UpdateError('旧进程列表无效')
    seen = set()
    for record in records:
        if (not isinstance(record, dict) or set(record) != {'pid', 'created'}
                or type(record['pid']) is not int or not 0 < record['pid'] <= 0xffffffff
                or record['pid'] in seen or (runtime and record['pid'] == os.getpid())
                or type(record['created']) is not int or record['created'] <= 0):
            raise UpdateError('旧进程身份记录无效')
        seen.add(record['pid'])
    return job


def _marker(path, token, version=None):
    try:
        value = _read_json(path, 1024)
    except (FileNotFoundError, _MissingPath):
        return False
    expected = {'token': token}
    if version is not None:
        expected['version'] = version
    if value != expected:
        raise UpdateError('交接 marker 内容或 token 无效')
    return True


def wait_ready(job_path, timeout=READY_TIMEOUT, *, handoff=None):
    """阻塞等待；主程序应通过 asyncio.to_thread 调用，不阻塞 UI。"""
    job = _validate_job(job_path, runtime=False)
    deadline = time.monotonic() + min(max(float(timeout), 0), READY_TIMEOUT)
    while time.monotonic() < deadline:
        if _marker(job['ready'], job['token']):
            return True
        if handoff is not None and handoff.process.poll() is not None:
            # 预检可能刚写好 ready 就正常退出，观察退出后再读一次。
            if _marker(job['ready'], job['token']):
                return True
            handoff.check_running()
        time.sleep(0.05)
    _log(Path(job_path).parent, '等待更新助手就绪超时，未提交更新')
    return False


def commit_handoff(job_path):
    """仅在关闭会话及配置落盘后调用，随后主程序自行正常退出。"""
    job = _validate_job(job_path, runtime=False)
    if (not getattr(sys, 'frozen', False)
            or _safe_path(sys.executable, exists=True) != Path(job['target'])
            or os.getpid() != job['processes'][0]['pid']):
        raise UpdateError('只有发起交接的旧客户端可以提交')
    if _marker(Path(job_path).parent / 'probe.json', job['token']):
        raise UpdateError('预检任务不能提交更新')
    if not _marker(job['ready'], job['token']):
        raise UpdateError('助手尚未就绪')
    _write_json(job['commit'], {'token': job['token']})


def write_health(health_path, token, version):
    """供 --after-update 的 webview.loaded 回调调用，不访问 NAS。"""
    path = _safe_path(health_path)
    if (path.name != 'health.json' or not re.fullmatch('handoff-[0-9a-f]{32}', path.parent.name)
            or path.parent.parent.name != 'updates' or not re.fullmatch('[0-9a-f]{64}', token)):
        raise UpdateError('健康文件路径或 token 无效')
    job = _validate_job(path.parent / 'job.json', runtime=False)
    if token != job['token'] or _safe_path(sys.executable, exists=True) != Path(job['target']):
        raise UpdateError('健康确认只能由目标新客户端写入')
    if not getattr(sys, 'frozen', False) or _pe_short(version) != parse_version(job['manifest']['version']):
        raise UpdateError('健康版本与更新版本不符')
    verify_package(job['target'], job['manifest'])
    _write_json(path, {'token': token, 'version': job['manifest']['version']})


def _log(work, message):
    try:
        path = _safe_path(work / 'update.log')
        # 每个任务日志最多 1 MiB，超出不继续写入。
        if path.exists() and path.stat().st_size > 1024 * 1024:
            return
        with path.open('a', encoding='utf-8') as stream:
            stream.write(time.strftime('%Y-%m-%d %H:%M:%S ') + message + '\n')
    except (OSError, UpdateError):
        pass


def _wait_commit(job):
    deadline = time.monotonic() + COMMIT_TIMEOUT
    while time.monotonic() < deadline:
        if _marker(job['commit'], job['token']):
            return
        time.sleep(0.1)
    raise UpdateError('未收到主程序提交许可，保持旧文件不变')


def _wait_health(child, job, progress=None):
    deadline = time.monotonic() + HEALTH_TIMEOUT
    stable = None
    while time.monotonic() < deadline:
        if not child.alive():
            raise UpdateError('新客户端进程已退出')
        if _marker(job['health'], job['token'], job['manifest']['version']):
            if stable is None:
                stable = time.monotonic()
                if progress is not None:
                    progress.phase = 'check'
            if time.monotonic() - stable >= HEALTH_STABLE_SECONDS and child.alive():
                return
        time.sleep(0.1)
    raise UpdateError('新客户端未完成健康确认')


def _atomic_replace(source, target):
    # Windows 杀毒扫描可能短暂占用新 EXE；只重试拒绝访问，不删除目标。
    deadline = time.monotonic() + 3
    while True:
        _safe_path(source, exists=True)
        _safe_path(target)
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.1)


def _cleanup_success_backup(backup, target, job, child):
    """只清理本次助手生成的旧 EXE；不枚举同目录或历史通配符。"""
    target = _safe_path(target, exists=True)
    backup = _safe_path(backup, exists=True)
    expected = re.escape(target.name) + r'\.[0-9a-f]{32}\.bak'
    if backup.parent != target.parent or not re.fullmatch(expected, backup.name):
        raise UpdateError('备份清理路径不属于本次客户端')
    before = backup.stat()
    if before.st_nlink != 1:
        raise UpdateError('备份存在硬链接，保留不清理')
    verify_package(target, job['manifest'])
    if (_hash_file(backup) != job['old_hash']
            or _product_info(backup)['FileVersion'] != job['old_version']):
        raise UpdateError('旧版备份身份已改变，保留不清理')
    # 健康检查后再次确认存活和文件身份，清理失败不会使成功更新回滚。
    after = _safe_path(backup, exists=True).stat()
    if ((before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns, before.st_nlink)
            != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_nlink)):
        raise UpdateError('备份在检查期间发生变化，保留不清理')
    if not child.alive():
        raise UpdateError('新客户端已退出，保留旧备份')
    backup.unlink()


def _replace_and_restart(job, windows, progress=None):
    target = _safe_path(job['target'], exists=True)
    helper = _safe_path(job['helper'], exists=True)
    work = helper.parent
    suffix = secrets.token_hex(16)
    backup = target.with_name(target.name + '.' + suffix + '.bak')
    temporary = target.with_name(target.name + '.' + suffix + '.new')
    lock = _safe_path(target.with_name(target.name + '.update.lock'))
    child = None
    switched = False
    backed_up = False
    # 跨助手互斥：仅删除自己成功创建的锁；失败不会清除他人的锁。
    with lock.open('xb') as guard:
        guard.write(job['token'].encode('ascii'))
    try:
        _safe_path(target, exists=True)
        _safe_path(helper, exists=True)
        verify_package(helper, job['manifest'])
        if _hash_file(target) != job['old_hash'] or _product_info(target)['FileVersion'] != job['old_version']:
            raise UpdateError('旧目标已改变，拒绝替换')
        with helper.open('rb') as source, temporary.open('xb') as output:
            shutil.copyfileobj(source, output, CHUNK_SIZE)
            output.flush()
            os.fsync(output.fileno())
        verify_package(temporary, job['manifest'])
        # 最后一次检查目标及路径；健康确认前必须保留旧备份。
        _safe_path(target, exists=True)
        _safe_path(backup)
        _safe_path(temporary, exists=True)
        if _hash_file(target) != job['old_hash']:
            raise UpdateError('旧目标在就位前改变')
        _atomic_replace(target, backup)
        backed_up = True
        _atomic_replace(temporary, target)
        switched = True
        _log(work, f'已原子替换；旧版备份保留：{backup.name}')
        if progress is not None:
            progress.phase = 'launch'
        child = windows.launch(target, ['--after-update', job['health'], job['token']])
        if progress is None:
            _wait_health(child, job)
        else:
            _wait_health(child, job, progress)
        if not child.alive():
            raise UpdateError('新客户端健康确认后已退出')
        healthy_child = child
        child.release()
        child = None
        _log(work, '新客户端健康确认成功，更新完成')
        if progress is not None:
            progress.phase = 'success'
    except BaseException as failure:
        if isinstance(failure, _UnsafeLaunch):
            raise
        if child is not None:
            # 停止失败或无法确认句柄退出时，绝不覆盖仍在运行的 EXE。
            try:
                child.stop()
            finally:
                child.release()
        if backed_up:
            if progress is not None:
                progress.phase = 'restoring'
            if _hash_file(backup) != job['old_hash']:
                raise UpdateError('备份哈希异常，拒绝回滚')
            if switched and _hash_file(target) != job['manifest']['sha256']:
                raise UpdateError('新目标被修改，拒绝覆盖回滚')
            # 复制备份再原子恢复，备份仍保留。只恢复，不自动启动旧程序。
            _safe_path(target)
            _safe_path(temporary)
            temporary.unlink(missing_ok=True)
            with backup.open('rb') as source, temporary.open('xb') as output:
                shutil.copyfileobj(source, output, CHUNK_SIZE)
                output.flush()
                os.fsync(output.fileno())
            if _hash_file(temporary) != job['old_hash']:
                raise UpdateError('回滚副本校验失败')
            _atomic_replace(temporary, target)
            _log(work, '更新失败；已恢复旧客户端，备份保留，请手动重启')
            if progress is not None:
                progress.phase = 'restored'
        raise
    else:
        # 已成功运行的新版不能因清理失败而被停止或回滚。
        try:
            _cleanup_success_backup(backup, target, job, healthy_child)
            _log(work, f'已清理本次更新旧版备份：{backup.name}')
        except Exception as exc:
            _log(work, f'更新已成功，旧版备份暂未清理：{exc}')
    finally:
        temporary.unlink(missing_ok=True)
        lock.unlink(missing_ok=True)


def _helper_log_work(job_path):
    """只允许冻结助手在自身的交接目录中记录尚未通过任务校验的错误。"""
    try:
        path = _safe_path(job_path, exists=True)
        work = path.parent
        if (getattr(sys, 'frozen', False) and path.name == 'job.json'
                and work.parent.name == 'updates' and re.fullmatch('handoff-[0-9a-f]{32}', work.name)
                and _safe_path(sys.executable, exists=True) in (
                    work / 'NAS-SSH-Updater.exe', work / 'ugreen-NAS-SSH-Updater.exe')):
            return work
    except (OSError, TypeError, ValueError, UpdateError):
        pass
    return None


def _start_progress(work):
    # The helper is the *new* package. Older clients need no new job fields.
    # Appearance is optional; never use theme data for any update decision.
    try:
        from update_progress import LIGHT, Progress
        light = False
        try:
            theme = _read_json(work.parent.parent / 'theme.json', limit=4096)
            if isinstance(theme, dict):
                light = theme.get('name') in LIGHT if isinstance(theme.get('name'), str) else theme.get('dark') is False
        except (OSError, ValueError):
            pass
        return Progress(light, lambda text: _log(work, text))
    except Exception as exc:
        _log(work, f'无法显示升级提示，继续更新：{exc}')
        return None


def run_helper(job_path, *, show_progress=False):
    """同步助手入口，返回进程退出码；仅操作任务中唯一的客户端文件。"""
    handles, windows, progress = [], None, None
    work = _helper_log_work(job_path)
    stage = '任务校验'
    try:
        job = _validate_job(job_path)
        work = Path(job['helper']).parent
        stage = '助手、旧文件及进程校验'
        windows = _Windows()
        verify_package(job['helper'], job['manifest'])
        if _hash_file(job['target']) != job['old_hash']:
            raise UpdateError('旧目标哈希已改变')
        handles = windows.capture_old(job['processes'], Path(job['target']))
        if any(Path(job[key]).exists() for key in ('ready', 'commit', 'health')):
            raise UpdateError('交接 marker 已存在，拒绝任务重放')
        preflight = _marker(work / 'probe.json', job['token'])
        # ready 之前捕获全部句柄，避免 PID 复用与父进程提前消失。
        _write_json(job['ready'], {'token': job['token']})
        if preflight:
            _log(work, '更新助手预检通过')
            return 0
        stage = '等待提交及替换'
        _log(work, '旧进程句柄已捕获，等待主程序提交')
        _wait_commit(job)
        if show_progress:
            progress = _start_progress(work)
        windows.wait_old(handles, EXIT_TIMEOUT)
        _log(work, '旧客户端及同文件父进程均已退出')
        if progress is not None:
            progress.phase = 'install'
        _replace_and_restart(job, windows, progress)
        return 0
    except Exception as exc:
        if progress is not None and progress.phase not in ('restored', 'success'):
            progress.phase = 'error'
        if work is not None:
            _log(work, f'更新中止：{stage}：{exc}')
        return 1
    finally:
        if windows:
            for handle in handles:
                windows.close(handle)
        if progress is not None:
            try:
                progress.finish()
            except Exception as exc:
                _log(work, f'升级提示退出异常：{exc}')

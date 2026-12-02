"""Internal remote-code decoding with an interactive, unprivileged login window.

Only the fixed proadmin origin receives the login token and cipher text.
Remembered tokens require Windows DPAPI encryption. Decoded targets are never saved.
"""
from __future__ import annotations

import asyncio
import ipaddress
import json
import os
from pathlib import Path
import re
import tempfile
import threading
import time
from urllib.parse import urlsplit

import aiohttp
from aiohttp import web

ORIGIN = "https://proadmin.ugnas.com"
LOGIN_URL = ORIGIN + "/login?redirect=%2FtechSupport%2FdecodingTool"
UNAVAILABLE_MESSAGE = "当前网络无法连接后台管理系统，请手动解密填入连接串"
TOKEN_SCRIPT = """(function () {
  if (window.location.origin !== 'https://proadmin.ugnas.com') return null;
  var item = document.cookie.split(';').map(function (s) { return s.trim(); })
    .find(function (s) { return s.indexOf('Admin-Token=') === 0; });
  if (!item) return null;
  try { return decodeURIComponent(item.slice('Admin-Token='.length)); }
  catch (e) { return null; }
})()"""


class DecodeError(Exception):
    def __init__(self, message, status=400, need_login=False, unavailable=False):
        super().__init__(message)
        self.status = status
        self.need_login = need_login
        self.unavailable = unavailable


def valid_token(token):
    return (isinstance(token, str) and 1 <= len(token) <= 8192
            and not re.search(r"[\s\x00-\x1f\x7f]", token))


class EncryptedTokenStore:
    """Persist a single origin-bound token; refuse the legacy plaintext fallback."""

    def __init__(self, path, encrypt, decrypt):
        self.path = Path(path)
        self._encrypt = encrypt
        self._decrypt = decrypt

    def load(self):
        try:
            with self.path.open("r", encoding="utf-8") as stream:
                raw = stream.read(65537)
            if len(raw) > 65536:
                return ""
            data = json.loads(raw)
            if (not isinstance(data, dict) or data.get("version") != 1
                    or data.get("origin") != ORIGIN):
                return ""
            encrypted = data.get("token")
            if not isinstance(encrypted, str) or not encrypted.startswith("dpapi:"):
                return ""
            token = self._decrypt(encrypted)
            return token if valid_token(token) else ""
        except Exception:
            # Corrupt caches and a different Windows account must not break startup.
            return ""

    def save(self, token):
        temporary = None
        try:
            if not valid_token(token):
                return False
            encrypted = self._encrypt(token)
            if not isinstance(encrypted, str) or not encrypted.startswith("dpapi:"):
                return False
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.path.parent,
                                             prefix=".decoder-auth-", suffix=".tmp", delete=False) as stream:
                temporary = Path(stream.name)
                json.dump({"version": 1, "origin": ORIGIN, "token": encrypted}, stream)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
            return True
        except Exception:
            return False
        finally:
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass

    def clear(self):
        try:
            self.path.unlink(missing_ok=True)
        except OSError:
            pass


def trusted_url(url):
    try:
        parsed = urlsplit(url or "")
        return (parsed.scheme == "https" and parsed.hostname == "proadmin.ugnas.com"
                and parsed.port in (None, 443) and not parsed.username and not parsed.password)
    except ValueError:
        return False


def normalize_target(value):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (ValueError, TypeError):
            raise DecodeError("解密结果格式异常：未返回有效的地址和端口。", 502) from None
    if not isinstance(value, dict):
        raise DecodeError("解密结果格式异常：未返回有效的地址和端口。", 502)
    host = value.get("ip")
    port = value.get("port")
    if not isinstance(host, str) or host != host.strip() or len(host) > 253:
        raise DecodeError("解密结果中的主机地址无效。", 502)
    try:
        host = str(ipaddress.ip_address(host))
    except ValueError:
        labels = host.rstrip(".").split(".")
        if not labels or any(not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", s)
                             for s in labels):
            raise DecodeError("解密结果中的主机地址无效。", 502) from None
        host = host.lower()
    if isinstance(port, bool) or not isinstance(port, (str, int)) or not str(port).isascii() or not str(port).isdigit():
        raise DecodeError("解密结果中的端口无效。", 502)
    port = int(port)
    if not 1 <= port <= 65535:
        raise DecodeError("解密结果中的端口超出范围。", 502)
    return {"host": host, "port": port}


class RemoteDecoder:
    def __init__(self, create_window, token_store=None):
        self._create_window = create_window
        self._token_store = token_store
        self._lock = threading.RLock()
        self._validate_lock = asyncio.Lock()
        self._token = ""
        self._candidate = None
        self._candidate_from_cache = False
        self._persisted = False
        self._validation_error = None
        self._next_validation_at = 0
        self._window = None
        self._revision = 0
        self._state = "idle"
        self._message = "解密前请先完成内部系统的钉钉登录。"
        self._stopped = threading.Event()
        cached = token_store.load() if token_store else ""
        if cached:
            self._candidate = (self._revision, cached)
            self._candidate_from_cache = True
            self._persisted = True
            self._state = "checking"
            self._message = "已读取本机加密保存的认证，正在验证有效性…"

    def snapshot(self):
        with self._lock:
            return {"state": self._state, "authenticated": bool(self._token),
                    "remembered": self._persisted,
                    "unavailable": bool(self._validation_error and self._validation_error.unavailable),
                    "window_open": self._window is not None, "message": self._message}

    async def _request(self, path, token, payload=None):
        # Redirects stay disabled: Authorization must never follow an OAuth URL.
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15),
                                             trust_env=True) as session:
                async with session.request("GET" if payload is None else "POST", ORIGIN + path,
                                           headers={"Authorization": "Bearer " + token,
                                                    "Accept": "application/json"},
                                           json=payload, allow_redirects=False) as response:
                    if response.status == 401:
                        raise DecodeError("内部系统登录已失效，请重新完成钉钉验证。", 401, True)
                    if response.status == 403:
                        raise DecodeError("内部系统拒绝访问，请检查当前账号权限及公司网络。", 403)
                    if response.status != 200:
                        if response.status >= 500:
                            raise DecodeError(UNAVAILABLE_MESSAGE, 502, unavailable=True)
                        raise DecodeError(f"内部系统返回 HTTP {response.status}，请稍后重试。", 502)
                    raw = bytearray()
                    async for part in response.content.iter_chunked(16384):
                        raw.extend(part)
                        if len(raw) > 131072:
                            raise DecodeError("内部系统返回的数据过大。", 502)
                    try:
                        result = json.loads(raw)
                    except (ValueError, UnicodeError):
                        raise DecodeError("内部系统返回格式异常，请重新登录后重试。", 502) from None
                    if not isinstance(result, dict):
                        raise DecodeError("内部系统返回格式异常。", 502)
                    code = result.get("code")
                    if code in (401, "401"):
                        raise DecodeError("内部系统登录已失效，请重新完成钉钉验证。", 401, True)
                    if code in (403, "403"):
                        raise DecodeError("当前内部账号没有使用此解密工具的权限。", 403)
                    if code not in (200, "200"):
                        raise DecodeError("内部系统解密失败，请检查识别码是否完整、有效。", 422)
                    return result
        except (asyncio.TimeoutError, aiohttp.ServerTimeoutError):
            raise DecodeError(UNAVAILABLE_MESSAGE, 504, unavailable=True) from None
        except aiohttp.ClientError:
            raise DecodeError(UNAVAILABLE_MESSAGE, 502, unavailable=True) from None

    async def start_login(self):
        with self._lock:
            if self._token:
                return self.snapshot()
            if self._window is not None or self._state == "login":
                return self.login()
        # Check connectivity before opening a native login window on an offline network.
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=8),
                                             trust_env=True) as session:
                async with session.get(LOGIN_URL, allow_redirects=False) as response:
                    if response.status >= 500:
                        raise DecodeError(UNAVAILABLE_MESSAGE, 502, unavailable=True)
                    if response.status == 403:
                        raise DecodeError("后台管理系统拒绝访问，请检查公司网络及访问权限。", 403)
                    if response.status not in (200, 301, 302, 303, 307, 308):
                        raise DecodeError("后台管理系统登录页面暂时不可用，请稍后重试。", 502)
        except (asyncio.TimeoutError, aiohttp.ClientError):
            raise DecodeError(UNAVAILABLE_MESSAGE, 502, unavailable=True) from None
        return self.login()

    async def status(self, force=False):
        async with self._validate_lock:
            with self._lock:
                candidate = self._candidate
                if not force and time.monotonic() < self._next_validation_at:
                    return self.snapshot()
            if candidate:
                revision, token = candidate
                try:
                    await self._request("/prod-api/getInfo", token)
                except DecodeError as exc:
                    with self._lock:
                        if revision == self._revision and self._candidate == candidate:
                            self._validation_error = exc
                            if exc.need_login:
                                self._candidate = None
                                self._candidate_from_cache = False
                                self._state = "idle"
                                self._persisted = False
                                if self._token_store:
                                    self._token_store.clear()
                            else:
                                # A VPN outage or 403 does not invalidate a remembered token.
                                self._state = "error"
                                self._next_validation_at = time.monotonic() + 15
                            self._message = str(exc)
                    return self.snapshot()
                with self._lock:
                    if revision != self._revision or self._candidate != candidate:
                        return self.snapshot()
                    self._token = token
                    self._candidate = None
                    restored = self._candidate_from_cache
                    self._candidate_from_cache = False
                    self._validation_error = None
                    self._next_validation_at = 0
                    self._persisted = restored or bool(self._token_store and self._token_store.save(token))
                    self._state = "ready"
                    if self._persisted:
                        self._message = ("已恢复保存的内部系统认证，可直接解密。" if restored else
                                         "内部系统已登录并加密保存，下次启动可自动复用；过期后需重新验证。")
                    elif self._token_store:
                        # Do not leave an older account's token behind after switching accounts.
                        self._token_store.clear()
                        self._message = "内部系统已登录，但加密保存失败；本次可解密，重开后需重新登录。"
                    else:
                        self._message = "内部系统已登录，本次启动期间可使用解密。"
                    window = self._window
                if window:
                    threading.Thread(target=self._close_window, args=(window,), daemon=True).start()
        return self.snapshot()

    def login(self):
        with self._lock:
            if self._stopped.is_set():
                raise DecodeError("程序正在退出。", 409)
            if self._window is not None:
                window = self._window
                threading.Thread(target=self._focus_window, args=(window,), daemon=True).start()
                return self.snapshot()
            if self._state == "login":
                return self.snapshot()
            self._revision += 1
            revision = self._revision
            self._candidate = None
            self._candidate_from_cache = False
            self._validation_error = None
            self._next_validation_at = 0
            self._state = "login"
            self._message = "请在新窗口中完成钉钉登录，成功后会自动继续。"
        threading.Thread(target=self._login_worker, args=(revision,), daemon=True).start()
        return self.snapshot()

    @staticmethod
    def _close_window(window):
        try:
            window.destroy()
        except Exception:
            pass

    @staticmethod
    def _focus_window(window):
        try:
            window.show()
            window.restore()
        except Exception:
            pass

    def _login_worker(self, revision):
        window = None
        try:
            # Remote pages never receive WindowApi or the SSH bridge.
            window = self._create_window("内部系统登录 · 完成钉钉验证后自动返回", LOGIN_URL,
                                         width=1040, height=800, min_size=(780, 600),
                                         text_select=True, js_api=None)
            if window is None:
                raise RuntimeError("No native window")
            with self._lock:
                if revision != self._revision or self._stopped.is_set():
                    self._close_window(window)
                    return
                self._window = window
            window.events.closed += lambda *_: self._on_closed(window, revision)
            seen = ""
            for _ in range(900):
                if self._stopped.wait(0.7):
                    break
                with self._lock:
                    if revision != self._revision or self._window is not window:
                        return
                try:
                    if not trusted_url(window.get_current_url()):
                        continue
                    token = window.evaluate_js(TOKEN_SCRIPT)
                    if not trusted_url(window.get_current_url()):
                        continue
                    if not valid_token(token):
                        continue
                    if token != seen:
                        seen = token
                        with self._lock:
                            if revision == self._revision and self._window is window:
                                self._candidate = (revision, token)
                                self._candidate_from_cache = False
                                self._next_validation_at = 0
                except Exception:
                    # Navigation can temporarily invalidate the document. Retry on
                    # the next observation; never log a JS result or OAuth URL.
                    continue
            with self._lock:
                if revision == self._revision and self._state != "ready":
                    self._state = "idle"
                    self._message = "登录等待已结束，请关闭登录窗口后重新登录。"
        except Exception:
            with self._lock:
                if revision == self._revision:
                    self._state = "error"
                    self._message = "无法打开登录窗口，请使用独立窗口程序并检查 WebView2 运行库。"
            if window:
                self._close_window(window)

    def _on_closed(self, window, revision):
        with self._lock:
            if self._window is not window or revision != self._revision:
                return
            self._window = None
            self._candidate = None
            if self._state != "ready":
                self._state = "idle"
                self._message = "认证窗口已关闭，可重新粘贴识别码或按 Enter 重试。"

    async def decode(self, code):
        if not isinstance(code, str) or not code.strip() or len(code) > 8192:
            raise DecodeError("请粘贴完整的远程识别码（最多 8192 字符）。")
        await self.status(force=True)
        with self._lock:
            token = self._token
            revision = self._revision
            validation_error = self._validation_error
        if not token:
            if validation_error:
                raise validation_error
            raise DecodeError("请先完成内部系统的钉钉登录。", 401, True)
        try:
            response = await self._request("/prod-api/technical/support/decryptData", token,
                                           {"encryptData": code.strip()})
        except DecodeError as exc:
            if exc.need_login:
                with self._lock:
                    if self._token == token and self._revision == revision:
                        self._token = ""
                        self._persisted = False
                        if self._token_store:
                            self._token_store.clear()
                        self._state = "idle"
                        self._message = str(exc)
            raise
        data = response.get("data")
        return normalize_target(data.get("decryptData") if isinstance(data, dict) else None)

    def shutdown(self):
        self._stopped.set()
        with self._lock:
            self._revision += 1
            self._token = ""
            self._candidate = None
            window, self._window = self._window, None
        if window:
            threading.Thread(target=self._close_window, args=(window,), daemon=True).start()

    def install(self, app):
        def guard(request):
            expected = "http://" + request.host
            if (request.host.split(":")[0] != "127.0.0.1"
                    or request.headers.get("X-SSH-Decoder") != "1"
                    or request.headers.get("Origin", expected) != expected
                    or request.headers.get("Sec-Fetch-Site") in ("cross-site", "same-site")):
                raise DecodeError("此操作仅允许在本机 SSH 客户端中执行。", 403)

        async def handle(request):
            try:
                guard(request)
                if request.path.endswith("/status"):
                    data = await self.status()
                elif request.path.endswith("/login"):
                    data = await self.start_login()
                else:
                    if request.content_type != "application/json":
                        raise DecodeError("请求必须为 JSON。")
                    try:
                        payload = await request.json()
                    except (ValueError, UnicodeError):
                        raise DecodeError("请求格式无效。") from None
                    if not isinstance(payload, dict):
                        raise DecodeError("请求格式无效。")
                    data = await self.decode(payload.get("encryptData"))
                result = web.json_response({"ok": True, "data": data})
            except DecodeError as exc:
                result = web.json_response({"ok": False, "message": str(exc),
                                            "need_login": exc.need_login,
                                            "unavailable": exc.unavailable}, status=exc.status)
            result.headers["Cache-Control"] = "no-store"
            return result

        app.router.add_get("/api/decoder/status", handle)
        app.router.add_post("/api/decoder/login", handle)
        app.router.add_post("/api/decoder/decrypt", handle)

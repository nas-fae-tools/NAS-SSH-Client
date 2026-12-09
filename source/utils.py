"""NAS SSH 客户端公共工具函数。"""
from __future__ import annotations

import ctypes
import os
import time
from ctypes import wintypes
from pathlib import Path

def app_data_dir(environment=None) -> Path:
    """新安装使用独立产品目录；旧安装继续读取原目录，避免丢失连接和加密配置。"""
    try:
        environment = os.environ if environment is None else environment
        base = environment.get("APPDATA")
        if base:
            root = Path(base) / "NAS-SSH-Client"
            legacy = Path(base) / "UGREEN" / "NAS-SSH-Client"
        else:
            root = Path.home() / ".nas-ssh-client"
            legacy = Path.home() / ".ugreen" / "nas-ssh-client"
        # 不移动用户数据，也不覆盖两套已经存在的配置；新目录存在时优先使用。
        directory = legacy if not root.exists() and legacy.is_dir() else root
        directory.mkdir(parents=True, exist_ok=True)
        return directory
    except Exception:  # noqa: BLE001
        fallback = Path(environment.get("TEMP", ".")) / "nas-ssh-client"
        fallback.mkdir(parents=True, exist_ok=True)
        return fallback


def _app_log_dir() -> str:
    """日志与连接、设置文件共用同一个产品数据目录。"""
    return str(app_data_dir())


# 日志文件与 settings.json / saved_connections.json / theme.json 同目录
BOOT_LOG = os.path.join(_app_log_dir(), "nas-ssh-client.log")

CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002


def boot_log(msg: str, level: str = "INFO") -> None:
    """把关键阶段写入日志文件（与配置文件同目录），便于排障。

    默认路径：%APPDATA%\\NAS-SSH-Client\\nas-ssh-client.log；旧安装沿用原数据目录。
    文件超过 2MB 时自动轮转为 .1 备份（仅保留一份历史），避免无限增长。
    """
    try:
        global BOOT_LOG
        # 轮转：超过 2MB 则把旧文件备份为 .1
        try:
            if os.path.exists(BOOT_LOG) and os.path.getsize(BOOT_LOG) > 2 * 1024 * 1024:
                bak = BOOT_LOG + ".1"
                if os.path.exists(bak):
                    os.remove(bak)
                os.rename(BOOT_LOG, bak)
        except Exception:  # noqa: BLE001
            pass
        ts = time.strftime("%Y-%m-%d %H:%M:%S")
        with open(BOOT_LOG, "a", encoding="utf-8") as f:
            f.write(f"[{ts}][{level}] {msg}\n")
    except Exception:  # noqa: BLE001
        pass


def _setup_clipboard_apis() -> None:
    """声明 Win32 剪贴板 API 的 argtypes / restype。

    关键：这些是 64 位进程，GetClipboardData / SetClipboardData 返回的 HANDLE 是
    64 位指针；若不声明 restype=HANDLE，ctypes 默认按 c_int（32 位）截断返回值，
    导致后续 GlobalLock 拿到错误指针、解引用时发生 Access Violation（进程直接
    闪退、无 Python 异常、日志无迹可寻）。必须在调用前完成设置。
    """
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32

    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.OpenClipboard.restype = wintypes.BOOL
    user32.CloseClipboard.argtypes = []
    user32.CloseClipboard.restype = wintypes.BOOL
    user32.EmptyClipboard.argtypes = []
    user32.EmptyClipboard.restype = wintypes.BOOL
    user32.GetClipboardData.argtypes = [wintypes.UINT]
    user32.GetClipboardData.restype = wintypes.HANDLE
    user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    user32.SetClipboardData.restype = wintypes.HANDLE

    kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = wintypes.HANDLE
    kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    kernel32.GlobalUnlock.restype = wintypes.BOOL


# 模块加载时一次性设置调用约定（仅 Windows 下有效）
try:
    _setup_clipboard_apis()
except Exception:  # noqa: BLE001
    pass


def read_clipboard() -> str | None:
    """通过 Windows API 读取系统剪贴板文本（避免 WebView2 剪贴板权限弹窗）。"""
    try:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        if not user32.OpenClipboard(0):
            return None
        try:
            h = user32.GetClipboardData(CF_UNICODETEXT)
            if not h:
                return None
            ptr = kernel32.GlobalLock(h)
            if not ptr:
                return None
            try:
                return wintypes.LPCWSTR(ptr).value
            finally:
                kernel32.GlobalUnlock(h)
        finally:
            user32.CloseClipboard()
    except Exception:  # noqa: BLE001
        return None


def write_clipboard(text: str) -> bool:
    """通过 Windows API 写入系统剪贴板文本。

    注意：SetClipboardData 之后不能 GlobalFree 该句柄——Windows 会接管其生命周期。
    """
    try:
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        if not user32.OpenClipboard(0):
            return False
        try:
            user32.EmptyClipboard()
            data = text.encode("utf-16-le") + b"\x00\x00"
            h = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
            if not h:
                return False
            ptr = kernel32.GlobalLock(h)
            if not ptr:
                return False
            try:
                ctypes.memmove(ptr, data, len(data))
            finally:
                kernel32.GlobalUnlock(h)
            if not user32.SetClipboardData(CF_UNICODETEXT, h):
                return False
            return True
        finally:
            user32.CloseClipboard()
    except Exception:  # noqa: BLE001
        return False


# ---------------------------------------------------------------------------
# 凭据加密：使用 Windows DPAPI（CryptProtectData / CryptUnprotectData）。
#
# 设计要点：
# - DPAPI 由操作系统托管密钥，绑定到当前 Windows 用户账户（CRYPTPROTECT_UI_FORBIDDEN
#   避免在控制台/服务场景下弹 UAC 框）。加密结果即使被复制到其他机器或其他用户
#   账户也无法解密，相比明文存储可显著降低凭据泄露风险。
# - 采用「外层标记 + Base64 密文」的封装格式：`dpapi:<base64>`，便于与历史明文数据
#   区分、做向后兼容与迁移。
# - 非 Windows 平台（开发/排障）回退为简单的编码混淆，仅用于保证程序不崩，不提供
#   真实安全性；正式交付只在 Windows 上运行。
# ---------------------------------------------------------------------------
_DPAPI_AVAILABLE = False
_crypt32 = None

# DPAPI 需要的 DATA_BLOB 结构体（ctypes.wintypes 中没有，需自行定义）
class _DATA_BLOB(ctypes.Structure):
    _fields_ = [
        ("cbData", wintypes.DWORD),
        ("pbData", ctypes.c_void_p),
    ]


try:
    if os.name == "nt":
        _crypt32 = ctypes.windll.crypt32  # type: ignore[attr-defined]
        _crypt32.CryptProtectData.argtypes = [
            ctypes.POINTER(_DATA_BLOB),  # pDataIn
            wintypes.LPCWSTR,            # szDataDescr
            ctypes.c_void_p,             # pOptionalEntropy
            ctypes.c_void_p,             # pvReserved
            ctypes.c_void_p,             # pPromptStruct
            wintypes.DWORD,              # dwFlags
            ctypes.POINTER(_DATA_BLOB),  # pDataOut
        ]
        _crypt32.CryptProtectData.restype = wintypes.BOOL
        _crypt32.CryptUnprotectData.argtypes = [
            ctypes.POINTER(_DATA_BLOB),  # pDataIn
            ctypes.c_void_p,             # ppszDataDescr
            ctypes.c_void_p,             # pOptionalEntropy
            ctypes.c_void_p,             # pvReserved
            ctypes.c_void_p,             # pPromptStruct
            wintypes.DWORD,              # dwFlags
            ctypes.POINTER(_DATA_BLOB),  # pDataOut
        ]
        _crypt32.CryptUnprotectData.restype = wintypes.BOOL
        # LocalFree 属于 kernel32（不属于 crypt32），用于释放 DPAPI 输出缓冲区
        _kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        _kernel32.LocalFree.argtypes = [wintypes.HANDLE]
        _kernel32.LocalFree.restype = wintypes.HANDLE
        _DPAPI_AVAILABLE = True
except Exception:  # noqa: BLE001
    _DPAPI_AVAILABLE = False


def encrypt_secret(plain: str) -> str:
    """加密一个凭据字段，返回可安全落盘的字符串。

    返回格式：
    - Windows：``dpapi:<base64 密文>``
    - 非 Windows 回退：``plain:<原文 base64>``（仅为不崩溃，无安全性）
    明文为空 / None 时返回空串。
    """
    if plain is None:
        return ""
    plain = str(plain)
    if plain == "":
        return ""
    if _DPAPI_AVAILABLE:
        try:
            data = plain.encode("utf-16-le")
            blob_in = _DATA_BLOB(len(data), ctypes.cast(ctypes.create_string_buffer(data, len(data)), ctypes.c_void_p))
            blob_out = _DATA_BLOB(0, None)
            if _crypt32.CryptProtectData(
                ctypes.byref(blob_in), None, None, None, None,
                0x00,  # CRYPTPROTECT_UI_FORBIDDEN
                ctypes.byref(blob_out),
            ):
                out = ctypes.string_at(blob_out.pbData, blob_out.cbData)
                ctypes.windll.kernel32.LocalFree(blob_out.pbData)
                return "dpapi:" + __import__("base64").b64encode(out).decode("ascii")
        except Exception:  # noqa: BLE001
            pass
        return "plain:" + __import__("base64").b64encode(plain.encode("utf-8")).decode("ascii")
    return "plain:" + __import__("base64").b64encode(plain.encode("utf-8")).decode("ascii")


def decrypt_secret(token: str) -> str:
    """解密 encrypt_secret 生成的字符串，返回原文。

    兼容旧版明文存储（直接返回原串）以及 ``plain:`` 回退格式。
    """
    if token is None:
        return ""
    token = str(token)
    if token == "":
        return ""
    if token.startswith("dpapi:"):
        if not _DPAPI_AVAILABLE:
            return ""
        try:
            raw = __import__("base64").b64decode(token[len("dpapi:"):])
            blob_in = _DATA_BLOB(len(raw), ctypes.cast(ctypes.create_string_buffer(raw, len(raw)), ctypes.c_void_p))
            blob_out = _DATA_BLOB(0, None)
            if _crypt32.CryptUnprotectData(
                ctypes.byref(blob_in), None, None, None, None,
                0x00,  # CRYPTPROTECT_UI_FORBIDDEN
                ctypes.byref(blob_out),
            ):
                out = ctypes.string_at(blob_out.pbData, blob_out.cbData)
                ctypes.windll.kernel32.LocalFree(blob_out.pbData)
                return out.decode("utf-16-le", errors="replace")
        except Exception:  # noqa: BLE001
            return ""
        return ""
    if token.startswith("plain:"):
        try:
            return __import__("base64").b64decode(token[len("plain:"):]).decode("utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            return ""
    # 旧版明文：直接返回
    return token

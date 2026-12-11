"""终端快照（v2.22）：把每个终端会话的全部输出持续落盘，供事后回看。

- 捕获点：main.py 的 pump_ssh_to_ws（stdout→WS 转发处 tee 一份原始字节）
- 存储：<数据根>/term-snapshots/<主机标签>-<sid8>/<yyyymmdd-HHMMSS>.snap（纯原始字节，含 ANSI）
- 查看：独立只读文本，ANSI 清洗后保留行号，支持逐处高亮
- 搜索/导出：ANSI 清洗为纯文本（read_text），前端高亮定位 + Blob 下载
- 清理：保留 30 天 + 总量 2GB，超限删最旧段
- 开关：term-snapshots/config.json {"enabled": true}，默认开
"""
import asyncio
from datetime import datetime
import json
import os
import re
import time
from terminal_transcript import transcript
import regex as text_regex
from pathlib import Path

SNAP_DIRNAME = "term-snapshots"
KEEP_DAYS = 30
DEFAULT_CAP_GB = 10
DEFAULT_CAP_BYTES = DEFAULT_CAP_GB * 1024 * 1024 * 1024  # 默认容量上限 10 GB（可配置）
MAX_SEG_BYTES = 256 * 1024 * 1024         # 单段超 256MB 强制封段（异常灌屏保护）

_META_NAME = "_meta.json"


def _safe_name(name: str) -> str:
    name = re.sub(r'[\\/:*?"<>|]+', "_", str(name or "")).strip()
    return name[:60] or "unknown"


def clean_device_sn(value) -> str:
    """Accept a serial, not a command error/placeholder or a filename fragment."""
    if not isinstance(value, str):
        return ""
    value = value.strip()
    if (not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,63}', value)
            or value.lower() in {'unknown', 'none', 'null', 'default', 'n/a', 'na', 'serial'}
            or not any(c.isalnum() and c != '0' for c in value)):
        return ""
    return value


def record_sns(path: Path) -> list:
    """Local naming metadata only; never insert SN fields into recorded output."""
    try:
        meta = json.loads(path.with_suffix('.meta.json').read_text('utf-8'))
        values = meta.get('device_sns', []) if isinstance(meta, dict) else []
        if not isinstance(values, list):
            return []
        return sorted({sn for value in values if (sn := clean_device_sn(value))})
    except (OSError, ValueError):
        return []


def record_label(path: Path) -> str:
    """An explicitly empty connection name must stay empty in exported names."""
    try:
        meta = json.loads(path.with_suffix('.meta.json').read_text('utf-8'))
        if isinstance(meta, dict) and isinstance(meta.get('label'), str):
            return meta['label'].strip()
    except (OSError, ValueError):
        pass
    return re.sub(r'-[0-9a-f]{8}$', '', path.parent.name, flags=re.I)


def _cfg_path(root: Path) -> Path:
    """v2.22.2: 配置文件放客户端数据根目录（与 settings.json 等并列），
    不放 term-snapshots 内——用户手动清理快照目录时不会误删配置。"""
    return root.parent / "term-snapshot.json"


def _load_cfg(root: Path) -> dict:
    p = _cfg_path(root)
    if not p.exists():
        # 旧版本兼容：配置曾存在 term-snapshots/config.json，自动迁移到新位置
        old = root / "config.json"
        if old.exists():
            try:
                data = old.read_text("utf-8")
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(data, "utf-8")
                old.unlink()  # 迁移完成删除旧文件，快照目录不再留 config.json
                return json.loads(data)
            except Exception:  # noqa: BLE001
                return {}
        # Initialize once for a new installation. An existing empty exclusion
        # list is an explicit user choice and must never be populated again.
        initial = {'exclude_ips': ['192.168.0.0/16'], 'exclude_ips_initialized': True}
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            with p.open('x', encoding='utf-8') as stream:
                json.dump(initial, stream, ensure_ascii=False)
            return initial
        except FileExistsError:
            pass  # Another first-use reader initialized it; read its saved value.
        except OSError:
            return initial
    try:
        return json.loads(p.read_text("utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def is_enabled(root: Path) -> bool:
    return bool(_load_cfg(root).get("enabled", True))


def set_enabled(root: Path, enabled: bool) -> None:
    root.mkdir(parents=True, exist_ok=True)
    cfg = _load_cfg(root)
    cfg["enabled"] = bool(enabled)
    _cfg_path(root).write_text(json.dumps(cfg, ensure_ascii=False), "utf-8")


def get_cap_gb(root: Path) -> int:
    """记录容量上限（GB），配置缺省 10；允许 1-1024，非法回退默认。"""
    try:
        v = int(_load_cfg(root).get("cap_gb", DEFAULT_CAP_GB))
    except (TypeError, ValueError):
        v = DEFAULT_CAP_GB
    return max(1, min(1024, v))


def set_cap_gb(root: Path, cap_gb) -> int:
    """保存容量上限（GB），返回清洗后的值。"""
    try:
        v = int(cap_gb)
    except (TypeError, ValueError):
        raise ValueError("容量上限必须是整数 GB")
    v = max(1, min(1024, v))
    root.mkdir(parents=True, exist_ok=True)
    cfg = _load_cfg(root)
    cfg["cap_gb"] = v
    _cfg_path(root).write_text(json.dumps(cfg, ensure_ascii=False), "utf-8")
    return v


def get_cap_bytes(root: Path) -> int:
    return get_cap_gb(root) * 1024 * 1024 * 1024


def get_exclude_ips(root: Path) -> list:
    """快照 IP 排除列表：元素为精确 IP（192.168.101.5）或 CIDR 段（192.168.101.0/24）。"""
    cfg = _load_cfg(root)
    raw = cfg.get("exclude_ips", [])
    return [str(x).strip() for x in raw if str(x).strip()]


def set_exclude_ips(root: Path, items) -> list:
    """保存排除列表（清洗格式，非法条目丢弃）。返回清洗后的列表。"""
    import ipaddress as _ip
    clean = []
    for raw in items or []:
        s = str(raw).strip()
        if not s:
            continue
        try:
            _ip.ip_network(s, strict=False)  # 同时接受精确 IP 与 CIDR
            clean.append(s)
        except ValueError:
            continue
    root.mkdir(parents=True, exist_ok=True)
    cfg = _load_cfg(root)
    cfg["exclude_ips"] = clean
    cfg['exclude_ips_initialized'] = True
    _cfg_path(root).write_text(json.dumps(cfg, ensure_ascii=False), "utf-8")
    return clean


def host_excluded(root: Path, host: str) -> bool:
    """判断会话主机是否命中排除列表（精确 IP 或 CIDR 段）。主机名不匹配。"""
    rules = get_exclude_ips(root)
    if not rules or not host:
        return False
    import ipaddress as _ip
    try:
        addr = _ip.ip_address(str(host).strip("[]"))
    except ValueError:
        return False  # 主机名形态不做 IP 匹配
    for r in rules:
        try:
            net = _ip.ip_network(r, strict=False)
            if addr in net:
                return True
        except ValueError:
            continue
    return False


def stats(root: Path) -> dict:
    total = 0
    segs = 0
    hosts = 0
    try:
        for d in root.iterdir():
            if not d.is_dir() or d.name == _META_NAME:
                continue
            hosts += 1
            for f in d.glob("*.snap"):
                total += f.stat().st_size
                segs += 1
    except Exception:  # noqa: BLE001
        pass
    return {"total": total, "cap": get_cap_bytes(root), "segments": segs, "hosts": hosts}


class Recorder:
    """原始字节写入器；SessionRecording 将多次连接串接到同一文件。"""

    # v2.22.13: 正在写入的段集合（(host_dir, seg_name)），供列表"记录中"绿标；
    # Recorder 创建时加入，封段/关闭时移除
    ACTIVE: set = set()
    PINNED: set = set()  # 临时会话尚未关闭：断线期间也不得被清理掉。
    ARCHIVING: set = set()  # 后台备份期间不得被本地清理移除。
    CONNECTED: set = set()  # 即使触发大小保护停止写入，也要等连接收尾后才备份。

    def __init__(self, root: Path, sid8: str, label: str):
        self.root = root
        self.dir = root / _safe_name(f"{label}-{sid8}")
        self.dir.mkdir(parents=True, exist_ok=True)
        # 毫秒 + 随机后缀 + 独占创建：同一主机快速切段也不会互相覆盖
        self.name = ""
        self.path = None
        for _ in range(50):
            candidate = self.dir / (
                time.strftime("%Y%m%d-%H%M%S") + f"-{int(time.time() * 1000) % 1000:03d}{os.urandom(2).hex()}.snap"
            )
            try:
                self._fh = candidate.open("xb")
                self.name = candidate.name
                self.path = candidate
                break
            except FileExistsError:
                continue
        if self.path is None:
            raise OSError("快照文件名分配失败")
        self.bytes = 0
        self.overflowed = False
        self.write_failed = False
        self._last_flush = time.time()
        self.key = (self.dir.name, self.name)
        Recorder.ACTIVE.add(self.key)

    def write(self, data: bytes) -> None:
        if not self._fh or self._fh.closed or self.overflowed:
            return
        try:
            self._fh.write(data)
            self.bytes += len(data)
            # v2.22.13: 周期 flush（≥1s 一次）——让列表里"记录中"段的大小实时可见
            now = time.time()
            if now - self._last_flush >= 1.0:
                self._fh.flush()
                self._last_flush = now
            if self.bytes > MAX_SEG_BYTES:
                # 异常灌屏保护：本段停止写入（文件保持有效，回看仍可用）
                self._fh.flush()
                self._fh.close()
                self.overflowed = True
                Recorder.ACTIVE.discard(self.key)
        except Exception:  # noqa: BLE001
            self.write_failed = True
            Recorder.ACTIVE.discard(self.key)
            try:
                self._fh.close()
            except Exception:  # noqa: BLE001
                pass

    def close(self) -> None:
        Recorder.ACTIVE.discard(self.key)
        try:
            if self._fh and not self._fh.closed:
                self._fh.flush()
                self._fh.close()
            if self.bytes == 0:
                self.path.unlink(missing_ok=True)
                self.path.with_suffix('.meta.json').unlink(missing_ok=True)
        except Exception:  # noqa: BLE001
            pass

    def resume(self) -> bool:
        if self.overflowed:
            return False
        # 只重开本对象自己创建的路径；外部删除后不新建另一段，也不覆盖已有字节。
        self._fh = self.path.open("ab")
        self.bytes = self.path.stat().st_size
        self._last_flush = time.time()
        Recorder.ACTIVE.add(self.key)
        return True


class SessionRecording:
    """与临时会话同寿命；连接之间保留文件身份，串行收尾以隔离迟到的旧 WS。"""
    def __init__(self, root: Path, sid: str, label: str):
        self.root, self.sid, self.label = root, sid, label
        self.recorder = None
        self._lock = asyncio.Lock()
        self._owner = None
        self._closing = False
        self._claim = 0
        self._started = False
        self._interrupted = None
        self._endpoint = ""
        self._connection = None
        self._device_sns = set()
        self.finished = False

    async def acquire(self) -> None:
        self._claim += 1
        claim = self._claim
        owner = self._owner
        if (owner is not None and owner is not asyncio.current_task()
                and not owner.done() and not owner.cancelling() and not self._closing):
            owner.cancel()
        await self._lock.acquire()
        if self.finished or claim != self._claim:
            self._lock.release()
            raise ValueError("会话已关闭或已被新的终端连接接替")
        self._owner = asyncio.current_task()
        self._closing = False

    def begin_cleanup(self) -> None:
        # 新桥接可中止转发，但不能再次打断已开始的末尾输出保存。
        if self._owner is asyncio.current_task():
            self._closing = True

    def begin(self, endpoint: str, enabled: bool = True, *, connection=None, device_sn=""):
        if not enabled or self.finished:
            return None
        if self.recorder is None:
            self.recorder = Recorder(self.root, self.sid[:8], self.label)
            Recorder.PINNED.add(self.recorder.key)
            # Only identity metadata, never connection credentials. Legacy records remain readable.
            try:
                self.recorder.path.with_suffix('.meta.json').write_text(json.dumps({
                    'session_id': self.sid, 'label': self.label,
                    'started_at': datetime.now().astimezone().isoformat(timespec='seconds'),
                }, ensure_ascii=False), 'utf-8')
            except OSError:
                pass
        elif not self.recorder.resume():
            return None
        Recorder.CONNECTED.add(self.recorder.key)
        self._connection = connection
        if sn := clean_device_sn(device_sn):
            self._device_sns.add(sn)
        self._mark_state('active')
        endpoint = re.sub(r'[\x00-\x1f\x7f]', ' ', endpoint)
        if self._interrupted:
            self.recorder.write(("\r\n[SSH 重新连接 · " + time.strftime("%Y-%m-%d %H:%M:%S")
                + " · " + self._endpoint + " → " + endpoint + "]\r\n").encode("utf-8"))
            self.recorder._fh.flush()
        self._endpoint = endpoint
        self._started = True
        return self.recorder

    def set_device_sn(self, value, connection) -> None:
        # A result from an old SSH connection cannot name a newer recording.
        if not self.recorder or connection != self._connection:
            return
        sn = clean_device_sn(value)
        if sn and sn not in self._device_sns:
            self._device_sns.add(sn)
            self._mark_state('finished' if self.finished else 'active' if self._started else 'paused')

    def release(self) -> None:
        # 仅持有者收尾，晚到的旧连接不能关闭新连接的记录文件。
        if self._owner is not asyncio.current_task():
            return
        try:
            if self._started:
                self._interrupted = time.strftime("%Y-%m-%d %H:%M:%S")
                event = "会话已关闭" if self.finished else "连接中断"
                self.recorder.write(("\r\n[SSH " + event + " · " + self._interrupted
                    + " · " + self._endpoint + "]\r\n").encode("utf-8"))
                self.recorder.close()
                self._mark_state('finished' if self.finished else 'paused')
        finally:
            if self.recorder:
                Recorder.CONNECTED.discard(self.recorder.key)
            self._started = False
            if self.finished and self.recorder:
                Recorder.PINNED.discard(self.recorder.key)
            self._owner = None
            self._closing = False
            self._lock.release()

    def finish(self) -> None:
        self.finished = True
        if self.recorder and not self._lock.locked():
            self.recorder.close()
            self._mark_state('finished')
            Recorder.PINNED.discard(self.recorder.key)

    def _mark_state(self, state) -> None:
        if not self.recorder or not self.recorder.path.exists():
            return
        path = self.recorder.path.with_suffix('.meta.json')
        tmp = path.with_suffix('.meta.tmp')
        try:
            meta = json.loads(path.read_text('utf-8')) if path.exists() else {}
            if not isinstance(meta, dict):
                meta = {}
            if self._device_sns:
                meta['device_sns'] = sorted(self._device_sns)
            meta.update(recording_state=state,
                        capture_incomplete=self.recorder.overflowed or self.recorder.write_failed,
                        updated_at=datetime.now().astimezone().isoformat(timespec='seconds'))
            tmp.write_text(json.dumps(meta, ensure_ascii=False), 'utf-8')
            os.replace(tmp, path)
        except (OSError, ValueError):
            pass


def list_all(root: Path) -> dict:
    hosts = []
    try:
        dirs = [d for d in root.iterdir() if d.is_dir()] if root.is_dir() else []
    except Exception:  # noqa: BLE001
        dirs = []
    for d in sorted(dirs, key=lambda p: p.name):
        segs = []
        for f in d.glob("*.snap"):
            try:
                st = f.stat()
            except OSError:
                continue
            segs.append({
                "name": f.name,
                "start": f.stem,
                "mtime": int(st.st_mtime),
                "size": st.st_size,
                "active": (d.name, f.name) in Recorder.ACTIVE,
                "device_sns": record_sns(f),
                "label": record_label(f),
            })
        if not segs:
            continue
        segs.sort(key=lambda s: s["start"], reverse=True)
        hosts.append({
            "dir": d.name,
            "segs": segs,
            "total": sum(s["size"] for s in segs),
        })
    hosts.sort(key=lambda h: max(s["mtime"] for s in h["segs"]), reverse=True)
    return {"hosts": hosts, "stats": stats(root), "enabled": is_enabled(root)}


def read_raw(root: Path, host: str, name: str) -> bytes:
    path = (root / _safe_name(host) / _safe_name(name))
    if not path.is_file() or path.suffix != ".snap":
        raise FileNotFoundError("快照不存在")
    return path.read_bytes()


def to_text(raw: bytes, *, with_blocks=False):
    try:
        text = raw.decode('utf-8')
    except UnicodeDecodeError:
        text = '\n'.join(_smart_utf8(line).decode('utf-8') for line in raw.split(b'\n'))
    return transcript(text, with_blocks=with_blocks)


def _gbk_run(b: bytes, start: int):
    """从 start 起 GBK 双字节贪心解码，直到 ASCII 字节或行尾。

    返回 (utf8_bytes, next_i, bad_count)；bad_count 为无法配对的 FFFD 替换数。
    """
    out = bytearray()
    i, n = start, len(b)
    bad = 0
    while i < n:
        c = b[i]
        if c < 0x80:
            break
        if i + 1 < n and 0x40 <= b[i + 1] <= 0xFE and b[i + 1] != 0x7F:
            try:
                out += b[i : i + 2].decode("gbk").encode("utf-8")
                i += 2
                continue
            except UnicodeDecodeError:
                pass
        out += b"\xef\xbf\xbd"
        bad += 1
        i += 1
    return bytes(out), i, bad


def _smart_utf8(b: bytes) -> bytes:
    """UTF-8 优先、GBK 回退的混合字节修正。

    NAS 磁盘上可能存在从 Windows 拷入的 GBK 编码文件名（ext4/btrfs 字节不透明），
    终端输出（ls、程序报错内嵌路径等）会携带 GBK 字节序列（如 0xb9 0xfe）。
    三级策略：
    1. 整段合法 UTF-8：原样返回（绝大多数行，零开销）。
    2. 非法字节占比高（>=0.3，典型为整行 GBK 路径）：整段按 GBK 严格解码。
    3. 低占比（典型为 ASCII/UTF-8 文本中嵌入 GBK 路径段，如数据库报错行）：
       逐段扫描，遇非法 UTF-8 时回溯本段（自最近 ASCII 起）做 GBK 贪心——
       仅当整段可无替换解出（真实 GBK 段总被 ASCII 引号/空格包围）才采用，
       否则保留 UTF-8 结果并对非法字节替换 U+FFFD。
    GBK 首字节 0x81-0xFE、尾字节 0x40-0xFE（不含 0x7F）均不含 0x0A/0x1B，
    行级处理不会截断序列、不影响 ANSI 控制。
    """
    try:
        b.decode("utf-8", "strict")
        return b
    except UnicodeDecodeError:
        pass
    # 非法占比高 → 整段 GBK（典型：整行 GBK 文件名路径）
    try:
        decoded = b.decode("utf-8", "replace")
        if decoded.count("\ufffd") >= 0.3 * len(decoded):
            try:
                return b.decode("gbk", "strict").encode("utf-8")
            except UnicodeDecodeError:
                pass
    except Exception:  # noqa: BLE001
        pass
    # 逐段：合法 UTF-8 暂缓提交；遇非法时回溯本段尝试 GBK 整段贪心
    out = bytearray()
    pending = bytearray()  # 本段内暂缓提交的合法 UTF-8 字节
    i, n = 0, len(b)
    run_open = False
    while i < n:
        c = b[i]
        if c < 0x80:
            out += pending
            pending = bytearray()
            out.append(c)
            i += 1
            run_open = False
            continue
        if not run_open:
            run_open = True
            pending = bytearray()
        ln = 2 if c < 0xE0 else (3 if c < 0xF0 else (4 if c < 0xF5 else 1))
        seg = b[i : i + ln]
        try:
            seg.decode("utf-8")
            pending += seg
            i += ln
            continue
        except (UnicodeDecodeError, ValueError):
            pass
        # 非法 UTF-8：回溯本段（run 起点 = i - pending 长度）尝试 GBK 整段解码
        run_begin = i - len(pending)
        gbk_txt, next_i, bad = _gbk_run(b, run_begin)
        if bad == 0 and next_i > run_begin:
            out += gbk_txt
            i = next_i
        else:
            out += pending
            out += b"\xef\xbf\xbd"
            i += 1
        pending = bytearray()
        run_open = False
    out += pending
    return bytes(out)


# 行数组缓存：(host, name, mtime, size) -> list[bytes]；超大段 split 一次复用
_lines_cache: dict = {}


def get_lines(root: Path, host: str, name: str):
    """返回 (行数组 bytes, 总行数)。行以 \\n 分割；已做 UTF-8 优先/GBK 回退修正。

    返回的行字节保证是合法 UTF-8（GBK 序列重编码为 UTF-8），
    xterm 回放、搜索、导出全链路中文显示一致。
    """
    path = (root / _safe_name(host) / _safe_name(name))
    if not path.is_file() or path.suffix != ".snap":
        raise FileNotFoundError("快照不存在")
    st = path.stat()
    key = (str(path.resolve()), st.st_mtime_ns, st.st_size)
    cached = _lines_cache.get(key)
    if cached is not None:
        return cached
    raw = path.read_bytes()
    # v2.22.1: 逐行 UTF-8/GBK 混合修正（GBK 序列不含 0x0A，行级处理安全）
    lines = [_smart_utf8(seg) for seg in raw.split(b"\n")]
    if len(_lines_cache) > 4:
        _lines_cache.clear()
    _lines_cache[key] = (lines, len(lines))
    return lines, len(lines)


# Only retain a small number of rendered transcripts. The raw API keeps its own
# physical lines since the two kinds of line numbers now intentionally differ.
_text_cache = {}


def _text_document(root, host, name):
    path = root / _safe_name(host) / _safe_name(name)
    stat = path.stat()
    key = (str(path.resolve()), stat.st_size, stat.st_mtime_ns)
    cached = _text_cache.get(key)
    if cached is None:
        text, blocks = to_text(read_raw(root, host, name), with_blocks=True)
        cached = {"lines": text.split('\n'), "blocks": blocks}
        if len(_text_cache) >= 2:
            _text_cache.clear()
        _text_cache[key] = cached
    return cached


def get_text_lines(root, host, name):
    return _text_document(root, host, name)["lines"]


def text_page(root: Path, host: str, name: str, start=0, count=1000, *, compact=False) -> dict:
    """显示、搜索、导出共用还原后的逻辑文本与行号。"""
    document = _text_document(root, host, name)
    lines = document["lines"]
    extra = {}
    if compact:
        if "compact" not in document:
            visible, numbers, folds = [], [], {}
            cursor = 0
            for begin, end in document["blocks"]:
                # The original transcript and its line numbers stay intact.
                stop = end - 100
                if stop <= begin or begin < cursor:
                    continue
                visible.extend(lines[cursor:begin]); numbers.extend(range(cursor + 1, begin + 1))
                folds[len(visible)] = {"first": begin + 1, "last": stop, "count": stop - begin}
                visible.append(""); numbers.append(begin + 1)
                cursor = stop
            visible.extend(lines[cursor:]); numbers.extend(range(cursor + 1, len(lines) + 1))
            document["compact"] = (visible, numbers, folds)
        visible, numbers, folds = document["compact"]
        extra = {"source_total_lines": len(lines)}
        lines = visible
    total = len(lines)
    last_page = max(0, (total - 1) // count) * count
    start = last_page if start < 0 else min(start, last_page)
    if compact:
        extra.update(line_numbers=numbers[start:start + count],
                     folds={i - start: fold for i, fold in folds.items() if start <= i < start + count})
    return {"lines": lines[start:start + count],
            "start": start, "total_lines": total, **extra}


def search(root: Path, host: str, name: str, q: str, regex: bool = False,
           limit: int = 20000, case_sensitive: bool = False, timeout: float = 2.0) -> dict:
    """逐处查找可见文本。普通模式保留空格，正则按 Unicode 解释。

    matches 的 start/end 是 UTF-16 偏移，直接对应浏览器 String.slice。
    hits/total 保留命中行统计；match_total 为逐处统计。正则有总时间预算，
    concurrent=True 释放 GIL，恶意回溯不会阻塞 SSH 所在的事件循环。
    """
    if len(q) > 4096:
        raise ValueError("搜索内容过长（最多 4096 个字符）")
    try:
        rx = text_regex.compile(q if regex else text_regex.escape(q),
                                0 if case_sensitive else text_regex.IGNORECASE)
    except text_regex.error as e:
        raise ValueError(f"正则表达式无效：{e}") from e
    lines = get_text_lines(root, host, name)
    total_lines = len(lines)
    hits, matches = [], []
    hit_total = match_total = 0
    deadline = time.monotonic() + timeout
    if q:
        try:
            for i, line in enumerate(lines):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError
                found = False
                for match in rx.finditer(line, timeout=remaining, concurrent=True):
                    if time.monotonic() > deadline:
                        raise TimeoutError
                    if not found:
                        hit_total += 1
                        if len(hits) < limit:
                            hits.append(i + 1)
                        found = True
                    match_total += 1
                    if len(matches) < limit:
                        start, end = match.span()
                        matches.append({"line": i + 1,
                                        "start": len(line[:start].encode("utf-16-le")) // 2,
                                        "end": len(line[:end].encode("utf-16-le")) // 2})
        except TimeoutError as e:
            raise ValueError("搜索超时，请缩短记录范围或简化表达式") from e
    return {"total": hit_total, "hits": hits, "matches": matches,
            "match_total": match_total, "total_lines": total_lines,
            "limited": match_total > len(matches)}


def export_to(root: Path, host: str, name: str, dest: str) -> int:
    """把快照清洗为纯文本写入 dest（用户通过系统另存为对话框选择）。返回写入字节数。"""
    raw = read_raw(root, host, name)
    text = to_text(raw)
    dpath = Path(dest)
    if not dpath.is_absolute():
        raise ValueError("保存路径必须是绝对路径")
    dpath.parent.mkdir(parents=True, exist_ok=True)
    data = text.encode("utf-8", "replace")
    dpath.write_bytes(data)
    return len(data)


def cleanup(root: Path, keep_days: int = KEEP_DAYS, max_total: int = None) -> dict:
    """删除过期段；若总量超上限（未传入则读配置 cap_gb），从最旧开始删到上限以内。"""
    if max_total is None:
        max_total = get_cap_bytes(root)
    now = time.time()
    removed = 0
    segs = []  # (mtime, size, path)
    try:
        dirs = [d for d in root.iterdir() if d.is_dir()] if root.is_dir() else []
    except Exception:  # noqa: BLE001
        dirs = []
    for d in dirs:
        for f in d.glob("*.snap"):
            try:
                st = f.stat()
                segs.append((st.st_mtime, st.st_size, f))
            except OSError:
                continue
    segs.sort(key=lambda x: x[0])
    total = sum(s for _, s, _ in segs)
    from record_archive import retention_guard
    archive_keep = retention_guard(root)
    protected = 0
    for mtime, size, path in segs:
        if (path.parent.name, path.name) in Recorder.PINNED | Recorder.ACTIVE | Recorder.ARCHIVING:
            continue
        if archive_keep(path.parent.name, path.name):
            protected += 1
            continue
        expired = mtime < now - keep_days * 86400
        over = total > max_total
        if not expired and not over:
            break
        try:
            path.unlink()
        except OSError:
            continue
        removed += 1
        total -= size
        path.with_suffix('.meta.json').unlink(missing_ok=True)
    # 空目录顺手清掉
    for d in dirs:
        try:
            if not any(d.iterdir()):
                d.rmdir()
        except OSError:
            pass
    return {"removed": removed, "protected_unarchived": protected, "stats": stats(root)}

"""终端快照（v2.22）：把每个终端会话的全部输出持续落盘，供事后回看。

- 捕获点：main.py 的 pump_ssh_to_ws（stdout→WS 转发处 tee 一份原始字节）
- 存储：<数据根>/term-snapshots/<主机标签>-<sid8>/<yyyymmdd-HHMMSS>.snap（纯原始字节，含 ANSI）
- 回放：前端只读 xterm 直接 write 原始字节，颜色/排版完整还原
- 搜索/导出：ANSI 清洗为纯文本（read_text），前端高亮定位 + Blob 下载
- 清理：保留 30 天 + 总量 2GB，超限删最旧段
- 开关：term-snapshots/config.json {"enabled": true}，默认开
"""
import json
import os
import re
import time
from pathlib import Path

SNAP_DIRNAME = "term-snapshots"
KEEP_DAYS = 30
DEFAULT_CAP_GB = 10
DEFAULT_CAP_BYTES = DEFAULT_CAP_GB * 1024 * 1024 * 1024  # 默认容量上限 10 GB（可配置）
MAX_SEG_BYTES = 256 * 1024 * 1024         # 单段超 256MB 强制封段（异常灌屏保护）

_CSI_RE = re.compile(rb"\x1b\[[0-9;?<=>! ]*[ -/]*[@-~]")
_OSC_RE = re.compile(rb"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
_ESC_RE = re.compile(rb"\x1b[@-Z\\-_]")
_CTRL_RE = re.compile(rb"[\x00-\x08\x0b-\x1f\x7f]")  # 保留 \n(\x0a) 与 \t(\x09)

_META_NAME = "_meta.json"


def _safe_name(name: str) -> str:
    name = re.sub(r'[\\/:*?"<>|]+', "_", str(name or "")).strip()
    return name[:60] or "unknown"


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
        # v2.22.5: 默认排除网段功能取消（用户体验反馈 placeholder 与已填值难区分，
        # 且已有配置的机器不会生效）——无配置文件时返回空，由用户自行填写
        return {}
        return {}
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
    """一次 WS 终端连接 = 一个快照段。原始字节持续 append，close 时落完成时间。"""

    # v2.22.13: 正在写入的段集合（(host_dir, seg_name)），供列表"记录中"绿标；
    # Recorder 创建时加入，封段/关闭时移除
    ACTIVE: set = set()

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
        except Exception:  # noqa: BLE001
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


def to_text(raw: bytes) -> str:
    b = _CSI_RE.sub(b"", raw)
    b = _OSC_RE.sub(b"", b)
    b = _ESC_RE.sub(b"", b)
    b = _CTRL_RE.sub(b"", b)
    # v2.22.1: UTF-8 优先/GBK 回退混合解码（GBK 序列不含 ESC，清洗后再修正安全）
    return _smart_utf8(b).decode("utf-8", "replace")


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
    key = (host, name, int(st.st_mtime), st.st_size)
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


def search(root: Path, host: str, name: str, q: str, regex: bool = False, limit: int = 20000) -> dict:
    """全量行搜索。

    - regex=False：空格分隔多关键字，行内全部命中才算匹配（AND，大小写不敏感）。
      例："app serv" 会命中含 app_serv 的行（行里同时含 app 与 serv 两个子串）。
    - regex=True：整串按正则解释（大小写不敏感），无效正则抛 ValueError。
    - hits：命中行号数组（1-based，升序，最多 limit 条）；total：真实命中总数（可能大于 limit）。
    """
    lines, _total = get_lines(root, host, name)
    if regex:
        if not q.strip():
            return {"total": 0, "hits": [], "total_lines": _total, "limited": False}
        try:
            rx = re.compile(q.encode("utf-8", "ignore"), re.I)
        except re.error as e:  # noqa: BLE001
            raise ValueError(f"正则表达式无效：{e}") from e
        hit_idx = [i for i, ln in enumerate(lines) if rx.search(ln)]
    else:
        kws = [k.encode("utf-8", "ignore").lower() for k in q.split() if k]
        if not kws:
            return {"total": 0, "hits": [], "total_lines": _total, "limited": False}
        hit_idx = []
        for i, ln in enumerate(lines):
            low = ln.lower()
            if all(k in low for k in kws):
                hit_idx.append(i)
    return {
        "total": len(hit_idx),
        "hits": [i + 1 for i in hit_idx[:limit]],
        "total_lines": _total,
        "limited": len(hit_idx) > limit,
    }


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
    for mtime, size, path in segs:
        expired = mtime < now - keep_days * 86400
        over = total > max_total
        if not expired and not over:
            break
        try:
            total -= size
            path.unlink()
        except OSError:
            continue
        removed += 1
    # 空目录顺手清掉
    for d in dirs:
        try:
            if not any(d.iterdir()):
                d.rmdir()
        except OSError:
            pass
    return {"removed": removed, "stats": stats(root)}

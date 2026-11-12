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
MAX_TOTAL_BYTES = 2 * 1024 * 1024 * 1024  # 2 GB
MAX_SEG_BYTES = 256 * 1024 * 1024         # 单段超 256MB 强制封段（异常灌屏保护）

_CSI_RE = re.compile(rb"\x1b\[[0-9;?<=>! ]*[ -/]*[@-~]")
_OSC_RE = re.compile(rb"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
_ESC_RE = re.compile(rb"\x1b[@-Z\\-_]")
_CTRL_RE = re.compile(rb"[\x00-\x08\x0b-\x1f\x7f]")  # 保留 \n(\x0a) 与 \t(\x09)

_META_NAME = "_meta.json"


def _safe_name(name: str) -> str:
    name = re.sub(r'[\\/:*?"<>|]+', "_", str(name or "")).strip()
    return name[:60] or "unknown"


def _load_cfg(root: Path) -> dict:
    try:
        return json.loads((root / "config.json").read_text("utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def is_enabled(root: Path) -> bool:
    return bool(_load_cfg(root).get("enabled", True))


def set_enabled(root: Path, enabled: bool) -> None:
    root.mkdir(parents=True, exist_ok=True)
    cfg = _load_cfg(root)
    cfg["enabled"] = bool(enabled)
    (root / "config.json").write_text(json.dumps(cfg, ensure_ascii=False), "utf-8")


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
    return {"total": total, "cap": MAX_TOTAL_BYTES, "segments": segs, "hosts": hosts}


class Recorder:
    """一次 WS 终端连接 = 一个快照段。原始字节持续 append，close 时落完成时间。"""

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

    def write(self, data: bytes) -> None:
        if not self._fh or self._fh.closed or self.overflowed:
            return
        try:
            self._fh.write(data)
            self.bytes += len(data)
            if self.bytes > MAX_SEG_BYTES:
                # 异常灌屏保护：本段停止写入（文件保持有效，回看仍可用）
                self._fh.flush()
                self._fh.close()
                self.overflowed = True
        except Exception:  # noqa: BLE001
            try:
                self._fh.close()
            except Exception:  # noqa: BLE001
                pass

    def close(self) -> None:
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
    return b.decode("utf-8", "replace")


def cleanup(root: Path, keep_days: int = KEEP_DAYS, max_total: int = MAX_TOTAL_BYTES) -> dict:
    """删除过期段；若总量超上限，从最旧开始删到上限以内。"""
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

"""Read DH4300 Plus MCU observations from this boot; never write to the NAS."""
import datetime as dt
import gzip
import json
from pathlib import Path
import re
import subprocess
import time

MCU = re.compile(r"\bmcu_dhx300plus\s+4-0015:\s*mcu_ver\s*:\s*(\d+)\b", re.I)
MONO = re.compile(r"\[\s*(\d+(?:\.\d+)?)\s*\]")


def observation(text, source, now, uptime, kernel=False):
    boot = now - uptime
    found = []
    for index, line in enumerate(text.splitlines()):
        match = MCU.search(line)
        if not match:
            continue
        stamp = None
        mono = MONO.search(line)
        if kernel and mono and 0 <= float(mono[1]) <= uptime + 2:
            stamp = boot + float(mono[1])
        elif not kernel:
            # ISO syslog timestamps include the timezone; legacy syslog uses NAS local time.
            prefix = re.match(r"(?:<\d+>)?(\d{4}-\d\d-\d\dT\S+)", line)
            try:
                if prefix:
                    stamp = dt.datetime.fromisoformat(prefix[1].replace('Z', '+00:00')).timestamp()
                else:
                    prefix = re.match(r"([A-Za-z]{3}\s+\d{1,2}\s+\d\d:\d\d:\d\d)", line)
                    if prefix:
                        year = dt.datetime.fromtimestamp(now).year
                        value = dt.datetime.strptime(str(year) + ' ' + prefix[1], '%Y %b %d %H:%M:%S')
                        if value.timestamp() > now + 86400:
                            value = value.replace(year=year - 1)
                        stamp = value.timestamp()
            except (ValueError, OverflowError):
                pass
        # Reject logs from previous boots and unidentifiable timestamps.
        if stamp is not None and boot - 2 <= stamp <= now + 2:
            found.append((stamp, index, int(match[1])))
    if not found:
        return None
    stamp, _, version = max(found)
    return {'version': version, 'source': source,
            'observed_at': dt.datetime.fromtimestamp(stamp).astimezone().isoformat(timespec='seconds')}


def collect():
    now = time.time()
    try:
        uptime = float(Path('/proc/uptime').read_text().split()[0])
    except (OSError, ValueError, IndexError):
        return {'version': None, 'source': '', 'observed_at': ''}
    for command, source in [(['dmesg'], 'dmesg'),
                             (['journalctl', '-k', '-b', '--no-pager', '-o', 'short-monotonic'], 'journalctl (current boot)')]:
        try:
            result = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                    timeout=3, check=False)
            if result.returncode == 0:
                value = observation(result.stdout.decode('utf-8', 'replace'), source, now, uptime, True)
                if value:
                    return value
        except (OSError, subprocess.TimeoutExpired):
            pass
    # Read a bounded amount of each log, including rotations. Compare event times,
    # not filenames, file mtimes, or the highest firmware number.
    candidates = []
    for base in ('syslog', 'kern.log'):
        for suffix in ('', '.1', '.2.gz'):
            path = Path('/var/log') / (base + suffix)
            try:
                if suffix.endswith('.gz'):
                    with gzip.open(path, 'rb') as stream:
                        data = stream.read(8 * 1024 * 1024 + 1)
                        if len(data) > 8 * 1024 * 1024:
                            continue
                else:
                    with path.open('rb') as stream:
                        stream.seek(max(0, path.stat().st_size - 8 * 1024 * 1024))
                        data = stream.read(8 * 1024 * 1024)
                value = observation(data.decode('utf-8', 'replace'), str(path), now, uptime)
                if value:
                    candidates.append(value)
            except (OSError, EOFError, ValueError):
                pass
    return max(candidates, key=lambda value: dt.datetime.fromisoformat(value['observed_at']).timestamp()) if candidates else {
        'version': None, 'source': '', 'observed_at': ''}


if __name__ == '__main__':
    print(json.dumps(collect()))

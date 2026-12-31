"""Read-only, unprivileged, single-target UPS inventory and firmware probe."""
import json
import os
import re
import socket
import stat
import subprocess
import sys
import time

FIELDS = {'device.mfr', 'ups.mfr', 'ups.vendor', 'device.manufacturer', 'device.model', 'ups.model',
          'ups.status', 'battery.charge', 'battery.runtime', 'ups.firmware', 'outlet.id', 'driver.name'}
# Panel-verified pairs only: outlet.id is not a general firmware encoding.
SAMPLES = {('US7000', '3440'): 'V3.44', ('US3000', '33'): 'V3.3', ('US3000', '37'): 'V3.7'}
INVALID = {'', '-', '0', 'n/a', 'none', 'unknown', 'null', 'not available', 'not reported', 'na', '未知', '未上报'}
NAME = re.compile(r'[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,95}')
SOCKET_PREFIX = '/run/nut/usbhid-ups-'


def parse(lines, driver=False):
    fields = {}
    fresh = False
    for line in lines:
        line = line.strip()
        if driver:
            if line == 'DATASTALE':
                raise ValueError('驱动数据已过期')
            if line == 'DATAOK':
                fresh = True
            if line == 'DUMPDONE':
                if not fresh:
                    raise ValueError('驱动状态未确认')
                return fields
            m = re.fullmatch(r'SETINFO ([\w.]+) "(.*)"', line)
            if not m:
                continue
            k, v = m.groups()
        else:
            k, _, v = line.partition(':')
        if k in FIELDS:
            v = v.strip()
            if len(v) > 160 or not v.isprintable() or (k in fields and fields[k] != v):
                raise ValueError('UPS 字段无效或冲突')
            fields[k] = v
    if driver:
        raise ValueError('驱动应答不完整')
    return fields


def identify(d):
    makers = {d[k].upper() for k in ('ups.mfr','device.mfr','ups.vendor','device.manufacturer') if d.get(k)}
    models = {d[k].upper() for k in ('ups.model','device.model') if d.get(k)}
    if len(makers) > 1 or len(models) > 1:
        raise ValueError('UPS 厂商或型号冲突')
    return next(iter(makers), ''), next(iter(models), '')


def live(d):
    status = set(d.get('ups.status', '').upper().split())
    return bool(status & {'OL', 'OB', 'BYPASS', 'BOOST', 'TRIM'}) and not status.intersection(
        {'WAIT', 'OFF', 'OFFLINE', 'STALE', 'DATASTALE', 'NOCOMM', 'DISCONNECTED'})


def firmware(d, transport, target):
    brand, model = identify(d)
    if brand != 'UGREEN':
        return None
    result = dict(version=None, confidence='unknown', target=target, transport=transport)
    if not live(d):
        return dict(result, reason='未取得实时 UPS 状态')
    if not model or d.get('driver.name', 'usbhid-ups') != 'usbhid-ups':
        return dict(result, reason='未确认本地 USB UPS 型号或驱动')
    value = d.get('ups.firmware', '').strip()
    raw = d.get('outlet.id', '')
    if raw.lower() in INVALID:
        raw = ''
    if value.lower() not in INVALID:
        result.update(version=value, confidence='reported', field='ups.firmware')
    elif (model, raw) in SAMPLES:
        result.update(version=SAMPLES[model, raw], confidence='estimated', field='outlet.id',
                      raw=raw, reason='按型号与编号推测，请在控制面板的“不间断电源系统”中核对')
    else:
        result.update(reason='设备未上报明确版本，编号无已知对应关系', raw=raw)
    return result


def upsc(*args, timeout):
    return subprocess.run(['upsc', *args], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          timeout=timeout, check=True).stdout.decode('utf-8', 'strict').splitlines()


def driver_data(target, timeout):
    path = SOCKET_PREFIX + target
    if not NAME.fullmatch(target) or not stat.S_ISSOCK(os.lstat(path).st_mode):
        raise ValueError('没有匹配的本地 UPS 驱动')
    deadline = time.monotonic() + timeout
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(timeout)
        sock.connect(path)
        sock.sendall(b'DUMPALL\n')
        def lines(stream):
            for _ in range(1024):
                if time.monotonic() >= deadline:
                    raise TimeoutError()
                sock.settimeout(max(0.01, deadline - time.monotonic()))
                raw = stream.readline(4096)
                if not raw.endswith(b'\n'):
                    break
                yield raw.decode('utf-8', 'strict')
        with sock.makefile('rb') as stream:
            return parse(lines(stream), driver=True)


def local_target():
    # A socket normally has a sibling .pid file. Never count it or follow links.
    directory, prefix = os.path.split(SOCKET_PREFIX)
    with os.scandir(directory) as entries:
        names = [e.name[len(prefix):] for e in entries if e.name.startswith(prefix)
                 and stat.S_ISSOCK(e.stat(follow_symlinks=False).st_mode)]
    return names[0] if len(names) == 1 and NAME.fullmatch(names[0]) else None


def probe(brand='', model=''):
    deadline = time.monotonic() + 9
    try:
        names = [n.strip() for n in upsc('-l', 'localhost', timeout=2) if n.strip() and
                 n.strip() != 'Init SSL without certificate database']
    except (OSError, subprocess.SubprocessError):
        names = []
    fields = {}
    if names:
        if len(names) != 1 or not NAME.fullmatch(names[0]):
            return {'reason': '未唯一确定 UPS，未查询固件'}
        target = names[0]
        try:
            fields = parse(upsc(target + '@localhost', timeout=4))
        except (OSError, subprocess.SubprocessError):
            pass
    else:
        try:
            target = local_target()
        except PermissionError:
            return {'reason': '无权读取本地 UPS 驱动目录'}
        except OSError:
            return {'reason': '本地 UPS 驱动目录不可用'}
        if not target:
            return {'reason': '未唯一确定本地 UPS 驱动'}
    maker, product = identify(fields)
    if (brand and maker and maker != brand.upper()) or (model and product and product != model.upper()):
        return {'reason': '实时 UPS 与当前连接信息不一致'}
    # Inventory is available for all brands; firmware is never inferred for another brand.
    result = {}
    fw = firmware(fields, 'upsc', target)
    # A direct report beats an estimate. Never assemble an identity from two replies.
    if (maker in ('', 'UGREEN') and fields.get('driver.name', 'usbhid-ups') == 'usbhid-ups' and
            (not fw or fw['confidence'] != 'reported')):
        try:
            fallback = driver_data(target, min(4, max(0.01, deadline-time.monotonic())))
            other, other_model = identify(fallback)
            if not live(fallback):
                result['reason'] = '驱动没有实时状态'
            elif ((maker or brand) and other and other != (maker or brand).upper() or
                  (product or model) and other_model and other_model != (product or model).upper() or
                  fallback.get('driver.name', 'usbhid-ups') != 'usbhid-ups'):
                return {'reason': 'UPS 驱动与查询目标不一致'}
            elif not other or not other_model:
                result['reason'] = '驱动未提供完整厂商和型号'
            else:
                alternate = firmware(fallback, 'nut_socket', target)
                if not live(fields) or not maker or not product:
                    fields, maker, product, fw = fallback, other, other_model, alternate
                elif alternate['confidence'] == 'reported' or not fw.get('raw'):
                    fw = alternate
                elif alternate.get('raw') and fw['raw'] != alternate['raw']:
                    fw = dict(version=None, confidence='unknown', target=target,
                              reason='实时 UPS 编号与驱动不一致，未推测固件')
        except PermissionError:
            result['reason'] = '无权读取本地 UPS 驱动'
        except (TimeoutError, socket.timeout):
            result['reason'] = 'UPS 驱动读取超时'
        except ValueError as error:
            result['reason'] = str(error)
        except OSError:
            result['reason'] = '本地 UPS 驱动不可用'
    if live(fields) and (maker or product):
        result.update(brand=maker, model=product, battery=fields.get('battery.charge',''),
                      runtime=fields.get('battery.runtime',''))
    if fw:
        fallback_reason = result.pop('reason', '')
        if not fw['version'] and fallback_reason:
            fw['reason'] += '；' + fallback_reason
        result['firmware'] = fw
    return result


if __name__ == '__main__':
    try:
        print(json.dumps(probe(*sys.argv[1:])))
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        print(json.dumps({'reason': str(exc) if isinstance(exc, ValueError) else '无法读取 UPS 状态'}))

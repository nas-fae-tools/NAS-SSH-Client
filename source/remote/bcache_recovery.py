"""Runs on the NAS as root. Only scan/inspect are read-only; paths never come from the UI."""
import contextlib
import errno
import fcntl
import hashlib
import json
import os
import re
import sqlite3
import stat
import subprocess
import sys
import time
import uuid
from pathlib import Path

DB = Path('/etc/nas_storage/storage_db.db')
ROOT = Path('/run/nas-ssh-bcache-recovery')
MOUNTS = Path('/mnt/nas-ssh-bcache-check')
SYS = Path('/sys')


def require(condition, message):
    if not condition:
        raise ValueError(message)


def run(*args):
    proc = subprocess.run([str(i) for i in args], capture_output=True, text=True,
                          env=dict(os.environ, LC_ALL='C', PATH='/usr/sbin:/usr/bin:/sbin:/bin'), timeout=22)
    require(proc.returncode == 0, (proc.stderr.strip() or proc.stdout.strip() or f'{args[0]} 执行失败')[-420:])
    return proc.stdout.strip()


def read(path):
    return path.read_text().strip()


def rowid_for(volume, pool, origin):
    # Never expose a browser-supplied path to a block operation.
    keys = [volume['id'], volume['lv_uuid'], volume['cache_pool_id'], volume['volume_id'],
            pool['vg_uuid'], origin['lv_uuid']]
    return hashlib.sha256(json.dumps(keys).encode()).hexdigest()[:24]


def database():
    db = sqlite3.connect(DB.as_uri() + '?mode=ro', uri=True, timeout=3)
    db.row_factory = sqlite3.Row
    return db


def devices():
    out = json.loads(run('lvs', '--reportformat', 'json', '-o', 'vg_name,vg_uuid,lv_name,lv_path,lv_uuid,lv_attr,lv_tags'))
    return out['report'][0].get('lv', [])


def one(rows, label):
    require(len(rows) == 1, f'{label}缺失或匹配不唯一')
    return rows[0]


def superblock(path, role):
    try:
        text = run('bcache-super-show', path)
        fields = dict(line.split(None, 1) for line in text.splitlines() if len(line.split(None, 1)) == 2)
        require(fields.get('sb.magic') == 'ok' and '[match]' in fields.get('sb.csum', '') and '[match]' in fields.get('sb.first_sector', ''), '魔数或校验和不匹配')
        require('[' + role + ']' in fields['sb.version'], '设备类型错误')
        for key in ('cset.uuid', 'dev.uuid'):
            fields[key] = str(uuid.UUID(fields[key]))
        if role == 'backing device':
            require(fields['dev.data.first_sector'].split()[0] == '16', '数据偏移不是 16 扇区')
            state = fields['dev.data.cache_state'].split()[-1:]
        elif 'dev.cache.pos' in fields:
            require(fields['dev.cache.pos'].split()[:1] == ['0'], '缓存成员序号异常')
        require(uuid.UUID(fields['dev.uuid']).int, '设备 UUID 为空')
    except (ValueError, KeyError) as exc:
        raise ValueError(f'{path} 超级块检查失败，{exc}') from exc

    if role == 'backing device':
        require(state != ['[detached]'], '缓存已脱离，无法确认脏数据是否已回写。请只读核对原始数据卷。')
        require(state in (['[clean]'], ['[dirty]']), '后备设备缓存关联状态异常 ' + fields['dev.data.cache_state'])
    require(uuid.UUID(fields['cset.uuid']).int, '缓存组 UUID 为空，无法确认原缓存关联。')
    return fields


def major_minor(path):
    st = os.stat(path)
    require(stat.S_ISBLK(st.st_mode), '目标不是块设备')
    return f'{os.major(st.st_rdev)}:{os.minor(st.st_rdev)}'


def sysdev(devno):
    return (SYS / 'dev/block' / devno).resolve(strict=True)


def check_free(path):
    # Kernel-wide exclusive claim includes mounts in other namespaces and dm holders.
    fd = os.open(path, os.O_RDONLY | os.O_EXCL | os.O_CLOEXEC)
    os.close(fd)
    node = sysdev(major_minor(path))
    require(not list((node / 'holders').iterdir()), f'{path} 正在使用')
    if (node/'dm').exists():
        require(int(run('dmsetup','info','-c','--noheadings','-o','open',path)) == 0, f'{path} 已被打开')


def online_cache(nums, target, mode):
    """Identify a running UGOS cache by its actual backing, cache and mount."""
    header, cache, origin = (sysdev(number) for number in nums)
    holders = [{p.resolve(strict=True) for p in (node/'holders').iterdir()}
               for node in (header, cache, origin)]
    mounts = mount_info(target)
    if not any(holders) and not mounts:
        return None

    backing = one([p for p in holders[0] & holders[2] if (p/'dm').is_dir()], '在线缓存拼接设备')
    expected = [['0', '16', 'linear', nums[0], '0'],
                ['16', read(origin/'size'), 'linear', nums[2], '0']]
    table = run('dmsetup', 'table', '/dev/' + backing.name)
    require([line.split() for line in table.splitlines()] == expected, '在线缓存映射与原始数据卷不匹配')
    device = one([p.resolve(strict=True) for p in (backing/'holders').iterdir()
                  if re.fullmatch(r'bcache\d+', p.name)], '在线 bcache 设备')
    live = (device/'bcache').resolve(strict=True)
    require(live == (backing/'bcache').resolve(strict=True), '在线后备设备关联不匹配')
    cset = (live/'cache').resolve(strict=True)
    require(cset.parent == (SYS/'fs/bcache').resolve(strict=True), '在线缓存组路径异常')
    require(any(p.resolve(strict=True) == (cache/'bcache').resolve(strict=True)
                for p in cset.glob('cache[0-9]*')), '在线缓存盘与配置不匹配')
    require(any(p.resolve(strict=True) == live for p in cset.glob('bdev[0-9]*')), '在线缓存组与后备设备不匹配')
    if mounts:
        source = one(mounts, '存储空间挂载点')['source'].split('[')[0]
        require(major_minor(source) == read(device/'dev'), '挂载设备与在线缓存不匹配')
    require(read(live/'running') == '1', '在线缓存尚未运行')
    require(re.findall(r'\[([^\]]+)\]', read(live/'cache_mode')) == [mode], '运行中的缓存模式与配置不匹配')
    state, dirty = read(live/'state'), read(live/'dirty_data')
    require(state in ('clean', 'dirty'), '在线缓存状态异常 ' + state)
    size = dirty_bytes(dirty)
    return dict(status='online', device='/dev/' + device.name, cset=cset.name,
                dirty=dirty, clean=(state == 'clean' and size == 0))


def start_status(configured_mode, header, plan):
    mode = header.get('dev.data.cache_mode', '').split()[-1:]
    require(configured_mode in ('writeback', 'writethrough', 'writearound', 'none')
            and mode == ['[' + configured_mode + ']'], '缓存配置与后备设备模式不匹配或未知')
    state = header.get('dev.data.cache_state', '').split()[-1:]
    if state == ['[clean]']:
        return 'clean'
    require(state == ['[dirty]'], '后备设备的脏数据状态异常或未知')
    require(configured_mode == 'writeback', '缓存模式与脏数据状态不一致')
    check_start_resources(plan)
    return 'eligible'


def catalog_tables(con):
    return {row[0] for row in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def storage_records(con):
    tables = catalog_tables(con)
    def rows(name):
        return [dict(row) for row in con.execute('SELECT * FROM ' + name)] if name in tables else []
    return ({r['id']: r for r in rows('cache_pool')}, {r['id']: r for r in rows('volume')}, rows('cache_volume'))


def catalog_empty(con):
    return all(con.execute('SELECT 1 FROM ' + name + ' LIMIT 1').fetchone() is None
               for name in catalog_tables(con) & {'pool', 'cache_pool', 'volume', 'cache_volume'})


def recovery_records():
    backup = DB.with_name(DB.name + '.bak')
    live = ({}, {}, [])
    if DB.exists():
        with contextlib.closing(database()) as con:
            live = storage_records(con)
            if any(live) or not backup.is_file() or not catalog_empty(con):
                return (*live, False)
    if not backup.is_file():
        return (*live, False)
    with contextlib.closing(sqlite3.connect(backup.as_uri() + '?mode=ro', uri=True)) as con:
        con.row_factory = sqlite3.Row
        require(con.execute('PRAGMA quick_check').fetchone()[0] == 'ok', '存储数据库备份校验失败')
        pools, origins, rows = storage_records(con)
    return pools, origins, rows, True


def cache_tags(lv):
    return {t.strip() for t in lv.get('lv_tags', '').split(',') if t.strip().startswith(('rw+', 'ro+'))}


def archived_predecessors(vg_name, current_uuid, other_ids):
    # Archive sequence numbers are per VG name, even when the name is reused.
    require(re.fullmatch(r'[A-Za-z0-9_.+-]+', vg_name), '缓存卷组名称异常')
    visible = json.loads(run('vgs', '--readonly', '--reportformat', 'json', '-o', 'vg_uuid,vg_name'))['report'][0]['vg']
    require([v['vg_uuid'] for v in visible if v['vg_name'] == vg_name] == [current_uuid], '现场缓存卷组缺失或重名')
    require(not other_ids.intersection(v['vg_uuid'] for v in visible), '原卷同时关联其他现场卷组')
    history = {}
    vg_header = re.compile(r'^' + re.escape(vg_name) + r'\s*\{\s*id\s*=\s*"([^"\n]+)"', re.M)
    for f in Path('/etc/lvm/archive').glob(vg_name + '_*.vg'):
        match = re.fullmatch(re.escape(vg_name) + r'_(\d+)-\d+\.vg', f.name)
        if match and not f.is_symlink() and f.is_file():
            with f.open(encoding='utf-8', errors='replace') as stream:
                vg = vg_header.search(stream.read(16384))
            if vg:
                history.setdefault(vg[1], []).append(int(match[1]))
    return (current_uuid in history and all(old in history and max(history[old]) < min(history[current_uuid])
                                            for old in other_ids))


def add_device_records(lvs, pools, origins, rows):
    # Only fill absent associations. Conflicting catalog rows go through the catalog checks.
    for cache in lvs:
        vg, name = cache['vg_name'], cache['lv_name']
        stem = re.sub(r'_(bdata|cache_data)$', '', name)
        if not vg.endswith('_bcache') or stem == name:
            continue
        origin_vg = vg[:-7]
        candidates = [lv for lv in lvs if (lv['vg_name'],lv['lv_name']) == (origin_vg,stem)]
        if len(candidates) != 1:
            continue
        origin = candidates[0]
        existing = [o for o in origins.values() if o['lv_uuid'] == origin['lv_uuid'] or
                    (o['vg_name'],o['lv_name']) == (origin_vg,stem)]
        registered = [p for p in pools.values() if p['vg_name'] == vg or p['vg_uuid'] == cache['vg_uuid']]
        if (len(existing) > 1 or any((o['lv_uuid'],o['vg_name'],o['lv_name']) != (origin['lv_uuid'],origin_vg,stem) for o in existing)
                or len(registered) > 1 or any((p['vg_uuid'],p['vg_name']) != (cache['vg_uuid'],vg) for p in registered)):
            continue
        if any(row['lv_uuid'] == cache['lv_uuid'] or (row['vg_name'],row['lv_name']) == (vg,name)
               or any(row['volume_id'] == o['id'] for o in existing) for row in rows):
            continue
        pool_id = registered[0]['id'] if registered else 'vg:' + cache['vg_uuid']
        origin_id = existing[0]['id'] if existing else 'lv:' + origin['lv_uuid']
        pools.setdefault(pool_id, dict(id=pool_id,vg_name=vg,vg_uuid=cache['vg_uuid'],cache_version='bcache-v1'))
        targets = [t.strip() for t in origin.get('lv_tags','').split(',') if re.fullmatch(r'/volume[1-9]\d*', t.strip())]
        origins.setdefault(origin_id, dict(id=origin_id,vg_name=origin_vg,lv_name=stem,lv_uuid=origin['lv_uuid'],
                                           mnt_point=targets[0] if len(targets)==1 else ''))
        rows.append(dict(id='lv:'+cache['lv_uuid'], name=stem, lv_name=name, lv_uuid=cache['lv_uuid'],vg_name=vg,
                         cache_pool_id=pool_id,volume_id=origin_id,cache_version='bcache-v1',mode='',device_only=True))


def verify_backup_origin(parts, lvs):
    header, cache, origin = parts
    fs_id = str(uuid.UUID(run('blkid', '-p', '-s', 'UUID', '-o', 'value', origin['lv_path'])))
    tags = cache_tags(cache)
    require(tags == cache_tags(header) and tags in ({'rw+' + fs_id}, {'ro+' + fs_id}), '缓存 LVM 标签与原始文件系统 UUID 不一致')
    prefix = next(iter(tags))[:3]
    current = prefix + cache['vg_uuid']
    require(current in cache_tags(origin), '原始卷 LVM 标签与缓存 VG UUID 不一致')
    require(cache['vg_name'] == origin['vg_name'] + '_bcache' and header['vg_uuid'] == cache['vg_uuid'],
            '缓存 VG 与原始卷归属不一致')
    require(not any(lv['lv_uuid'] not in (cache['lv_uuid'],header['lv_uuid']) and
                    lv['lv_name'].endswith(('_bmeta','_bdata','_cache_header','_cache_data')) and
                    cache_tags(lv).intersection({'ro+'+fs_id,'rw+'+fs_id}) for lv in lvs), '多个缓存设备标记了同一原始文件系统')
    others = cache_tags(origin) - {current}
    if others:
        require(archived_predecessors(cache['vg_name'], cache['vg_uuid'], {t[3:] for t in others}),
                '原卷另有缓存标签，LVM 归档未能确认其为历史卷组')
    return fs_id


def inventory(*, for_start=True):
    lvs = devices()
    pools, origins, rows, from_backup = recovery_records()
    add_device_records(lvs, pools, origins, rows)
    pool_volumes = {}
    cache_rows = {}
    for row in rows:
        pool = pools.get(row['cache_pool_id'])
        if pool:
            pool_volumes.setdefault(pool['vg_uuid'], set()).add(row['volume_id'])
        cache_rows.setdefault(row['lv_uuid'], []).append(row['id'])
    items = []
    paired = set()
    known_headers = set()
    for v in rows:
        item = {'name': v['name'], 'ready': False, 'status': 'abnormal'}
        items.append(item)
        try:
            require(v['cache_pool_id'] in pools and v['volume_id'] in origins, '缺少缓存池或原始数据卷记录')
            p, o = pools[v['cache_pool_id']], origins[v['volume_id']]
            item['id'] = rowid_for(v, p, o)
            item['name'] = o['vg_name'] + '/' + o['lv_name']
            device_only = v.get('device_only') is True
            item['target'] = o.get('mnt_point') or ''
            if not item['target']:
                item['private_target'] = True
            if device_only:
                item['device_only'] = True
            item['mode'] = v.get('mode') or ''
            item['pool_name'] = p['vg_name']
            item['pool_volumes'] = len(pool_volumes[p['vg_uuid']])
            require(v['cache_version'] == 'bcache-v1' and p['cache_version'] == 'bcache-v1', '缓存类型不匹配')
            origin = one([x for x in lvs if (x['vg_name'], x['lv_name'], x['lv_uuid']) == (o['vg_name'], o['lv_name'], o['lv_uuid'])], '数据卷')
            stem = origin['lv_name']
            item['origin'] = origin['lv_path']
            configured_name = v['lv_name']
            header_name = stem + ('_bmeta' if configured_name.endswith('_bdata') else '_cache_header')
            expected_headers = [x for x in lvs if x['lv_name'] == header_name and x['vg_name'] in (p['vg_name'], 'bcache_head')]
            known_headers.update(x['lv_uuid'] for x in expected_headers)
            named_cache = [x for x in lvs if x['vg_name'] == v['vg_name'] and x['lv_name'] == configured_name]
            require(named_cache, f'数据库仍登记缓存数据卷 {configured_name}，LVM 中已找不到该卷。请核对缓存卸载记录。')
            cache = one([x for x in lvs if x['vg_name'] == v['vg_name'] == p['vg_name'] and x['vg_uuid'] == p['vg_uuid'] and x['lv_uuid'] == v['lv_uuid'] and x['lv_name'] == v['lv_name'] and x['lv_name'] in (stem + '_bdata', stem + '_cache_data')], '缓存数据卷')
            paired.add(cache['lv_uuid'])
            header = one(expected_headers, '缓存头卷')
            parts = [header, cache, origin]
            paths = [x['lv_path'] for x in parts]
            require(all(path.startswith('/dev/') for path in paths), '逻辑卷未激活')
            nums = [major_minor(path) for path in paths]
            require(len(set(nums)) == 3, '设备身份重复')
            item.update(header=paths[0], cache=paths[1], origin=paths[2])
            expected_fs = verify_backup_origin(parts, lvs) if from_backup or device_only else None
            if device_only:
                header_sb = superblock(paths[0], 'backing device')
                modes = re.findall(r'\[([^\]]+)\]', header_sb.get('dev.data.cache_mode',''))
                item['mode'] = one(modes, '缓存模式')
            elif from_backup:
                item['from_backup'] = True
            if for_start:
                online = online_cache(nums, item['target'], item['mode'])
                if online is not None:
                    item.update(online)
                    continue
            require(len(cache_rows[v['lv_uuid']]) == 1, '同一缓存逻辑卷关联多个存储空间，请核对共享缓存。')
            h = header_sb if device_only else superblock(paths[0], 'backing device')
            c = superblock(paths[1], 'cache device')
            require(h['cset.uuid'] == c['cset.uuid'], '头卷与缓存集 UUID 不匹配')
            if expected_fs and item['mode'] == 'writeback':
                require(cache_tags(cache) == {'rw+' + expected_fs}, '缓存 LVM 标签与回写模式不一致')
            item['cset'] = h['cset.uuid']
            sectors = int(run('blockdev', '--getsz', paths[2]))
            require(sectors > 0 and int(run('blockdev', '--getsz', paths[0])) >= 16, '设备容量异常')
            plan = dict(id=item['id'], paths=paths, nums=nums, lvu=[x['lv_uuid'] for x in parts], sectors=sectors,
                        cset=c['cset.uuid'], cuuid=c['dev.uuid'], buuid=h['dev.uuid'], v=v['id'], p=p['id'], o=o['id'],
                        target=item['target'], name=item['name'], map='nssh-bcache-'+item['id'])
            require(item.get('private_target') or bool(re.fullmatch(r'/volume[1-9]\d*', plan['target'])), '原始挂载点不明确')
            if device_only:
                plan.update(device_only=True, private_target=bool(item.get('private_target')), origin_fs=expected_fs)
            elif from_backup:
                plan.update(from_backup=True, origin_fs=expected_fs)
            if item.get('private_target'):
                plan['private_target'] = True
            if not for_start:
                item['plan'] = plan  # Deletion revalidates the identity of an already attached, clean pair.
                continue
            item['status'] = start_status(item['mode'], h, plan)
            if item['status'] == 'eligible':
                item.update(plan=plan, ready=True, revision=revision(plan))
        except (KeyError, OSError, ValueError, subprocess.SubprocessError) as exc:
            item['error'] = str(exc) or '卷关联缺失'
    for lv in lvs:
        if lv['lv_name'].endswith(('_bdata', '_cache_data')) and lv['lv_uuid'] not in paired:
            stem = re.sub(r'_(bdata|cache_data)$', '', lv['lv_name'])
            candidates = [x for x in lvs if x['lv_name'] in (stem+'_bmeta',stem+'_cache_header') and x['vg_name'] in (lv['vg_name'], 'bcache_head')]
            known_headers.update(x['lv_uuid'] for x in candidates)
            headers = [x['lv_path'] for x in candidates]
            origins_found = [x['lv_path'] for x in lvs if x['lv_name']==stem and lv['vg_name']==x['vg_name']+'_bcache']
            item=dict(name=lv['vg_name']+'/'+lv['lv_name'], cache=lv['lv_path'], ready=False, status='abnormal',
                      header='、'.join(headers), origin='、'.join(origins_found), error='请核对缓存配置与原始数据卷的关联')
            if len(headers)==1:
                try:
                    h,c=superblock(headers[0],'backing device'),superblock(lv['lv_path'],'cache device')
                    require(h['cset.uuid']==c['cset.uuid'], '头卷与缓存集 UUID 不匹配')
                    item['cset'] = c['cset.uuid']
                except (ValueError,OSError,subprocess.SubprocessError) as exc:
                    item['error']=str(exc)
            items.append(item)
    for lv in lvs:
        if (lv['vg_name'].endswith('_bcache') or lv['vg_name'] in ('bcache_head', 'bcache_pool')) and lv['lv_name'].endswith(('_bmeta','_cache_header')) and lv['lv_uuid'] not in known_headers:
            items.append(dict(name=lv['vg_name']+'/'+lv['lv_name'], header=lv['lv_path'], ready=False, status='abnormal',
                              error='仅发现缓存头卷，无法核实对应的缓存数据卷。请核对缓存卸载记录。'))
    # A registered shared set can be inspected per backing device, but the
    # recovery workflow assumes exclusive ownership when it stops a cache set.
    set_rows = {}
    for item in items:
        if item.get('cset'):
            set_rows.setdefault(item['cset'], []).append(item)
    for group in set_rows.values():
        if len(group) > 1:
            for item in group:
                if item['status'] == 'online':
                    continue
                item.update(status='abnormal', ready=False, error='多个存储空间关联同一缓存组，请人工核对。')
                item.pop('plan', None)
                item.pop('revision', None)
    return items


def revision(plan):
    return hashlib.sha256(json.dumps(plan, sort_keys=True).encode()).hexdigest()


def plan_for(key, *, for_start=True):
    row = one([i for i in inventory(for_start=for_start) if i.get('id') == key], '目标卷')
    require(row.get('status') != 'online', '缓存正在使用，无需手动恢复')
    require('plan' in row, row.get('error', '当前存储空间无需回写'))
    return row['plan']


def save(job):
    tmp = ROOT / (job['id'] + '.tmp')
    tmp.write_text(json.dumps(job))
    os.replace(tmp, ROOT / (job['id'] + '.json'))


def fail(job, exc):
    job.update(stage='blocked', error=str(exc) or type(exc).__name__)
    save(job)


def dm_path(plan):
    return '/dev/mapper/' + plan['map']


def verify_map(plan):
    rows = [line.split() for line in run('dmsetup', 'table', plan['map']).splitlines()]
    require(rows == [['0','16','linear',plan['nums'][0],'0'], ['16',str(plan['sectors']),'linear',plan['nums'][2],'0']], '拼接设备已变化')
    require(read(sysdev(major_minor(dm_path(plan))) / 'dm/uuid') == 'NSSH-'+plan['id'], '拼接设备归属不符')
    require([major_minor(p) for p in plan['paths']] == plan['nums'], '底层设备编号已变化')


def member(plan):
    verify_map(plan)
    backing = sysdev(major_minor(dm_path(plan)))
    holder = one([h.resolve() for h in (backing/'holders').iterdir() if re.fullmatch(r'bcache\d+', h.name)], '回写设备')
    a = holder / 'bcache'
    cs = SYS/'fs/bcache'/plan['cset']
    require((a/'cache').resolve(strict=True) == cs.resolve(strict=True), '缓存集关联已改变')
    require((cs/'cache0').resolve(strict=True) == (sysdev(plan['nums'][1])/'bcache').resolve(strict=True), '缓存盘身份已改变')
    require(len(list(cs.glob('cache[0-9]*'))) == 1 and len(list(cs.glob('bdev[0-9]*'))) == 1, '缓存集有其他成员')
    return '/dev/'+holder.name, a


def dirty_bytes(text):
    m = re.fullmatch(r'(\d+(?:\.\d+)?)([kKMGTPE]?)', text)
    require(m is not None, '脏数据计数不可用')
    return float(m[1]) * 1024**(' KMGTPE'.index(m[2].upper()) if m[2] else 0)


def wait_for(test, msg, seconds=6):
    end = time.monotonic()+seconds
    while not test():
        require(time.monotonic() < end, msg)
        time.sleep(.2)


def mount_info(path):
    if not path:
        return []
    out = run('findmnt','--json','--output','TARGET,SOURCE,FSTYPE,OPTIONS')
    def walk(nodes):
        for n in nodes:
            if n['target'] == str(path):
                yield n
            yield from walk(n.get('children', []))
    return list(walk(json.loads(out)['filesystems']))


def mount_ro(dev, path):
    check_free(dev)
    require(not path.is_symlink() and path.resolve() == path, '挂载目录路径异常')
    path.mkdir(mode=0o700, exist_ok=True)
    require(not mount_info(path) and not any(path.iterdir()), '挂载目录已占用')
    fs = run('blkid','-p','-s','TYPE','-o','value',dev)
    require(fs in ('ext4', 'btrfs'), '文件系统不支持安全只读挂载')
    if fs == 'btrfs':
        sb = run('btrfs','inspect-internal','dump-super',dev)
        require(re.search(r'^num_devices\s+1\s*$',sb,re.M), '多设备 Btrfs 需人工核对')
    opts = 'ro,nosuid,nodev,noexec,'+('noload' if fs == 'ext4' else 'rescue=nologreplay')
    run('mount','-t',fs,'-o',opts,dev,path)
    verify_mount(dev, path)


def verify_mount(dev, path):
    m = one(mount_info(path), '验数挂载点')
    require('ro' in m['options'].split(',') and major_minor(m['source'].split('[')[0]) == major_minor(dev), '挂载设备或权限已改变')


def direct_origin_mounts(path):
    number = major_minor(path)
    matches = []
    for line in Path('/proc/self/mountinfo').read_text().splitlines():
        left, right = line.split(' - ', 1)
        fields, fs = left.split(), right.split()
        source = fs[1]
        if fields[2] == number or (source.startswith('/dev/') and os.path.exists(source) and major_minor(source) == number):
            matches.append(fields[4] + ('（读写）' if 'rw' in fields[5].split(',') else '（只读）'))
    return matches


def check_start_resources(plan):
    mounts = direct_origin_mounts(plan['paths'][2])
    require(not mounts, '原始数据卷已直接挂载到 ' + '、'.join(mounts) + '，禁止拼接回写。')
    require(not mount_info(plan['target']), '原存储空间仍处于挂载状态')
    for path in plan['paths']:
        check_free(path)
    require(not Path(dm_path(plan)).exists(), '同名拼接设备已存在')
    cs = SYS/'fs/bcache'/plan['cset']
    require(not cs.exists(), '缓存集已在使用')


def start(plan):
    check_start_resources(plan)
    cs = SYS/'fs/bcache'/plan['cset']
    job = dict(id=plan['id'], plan=plan, stage='starting', peak=0, dirty='', initial=0, clean_reads=0,
               mount=str(MOUNTS/plan['id']))
    save(job)
    try:
        run('dmsetup','create',plan['map'],'--uuid','NSSH-'+plan['id'],'--table',
            f"0 16 linear {plan['nums'][0]} 0\n16 {plan['sectors']} linear {plan['nums'][2]} 0")
        verify_map(plan)
        h = superblock(dm_path(plan),'backing device')
        c = superblock(plan['paths'][1], 'cache device')
        require((h['dev.uuid'], h['cset.uuid'], c['dev.uuid'], c['cset.uuid']) ==
                (plan['buuid'], plan['cset'], plan['cuuid'], plan['cset']), '注册前缓存关联已改变')
        require(h['dev.data.cache_state'].split()[-1:] == ['[dirty]'] and
                h['dev.data.cache_mode'].split()[-1:] == ['[writeback]'], '注册前缓存回写状态已改变')
        run('modprobe','bcache')
        reg = SYS/'fs/bcache/register'
        for p,registered in [(dm_path(plan),sysdev(major_minor(dm_path(plan)))/'bcache'),(plan['paths'][1],cs)]:
            if not registered.exists():
                reg.write_text(p+'\n')
        root = sysdev(major_minor(dm_path(plan)))
        wait_for(lambda: cs.is_dir() and (root/'bcache').is_dir(), '注册状态未获内核确认')
        # Some kernels attach the matching pair during registration. Never force-run a dirty device.
        attach = root/'bcache/attach'
        if not (root/'bcache/cache').exists() and attach.exists() and not list(cs.glob('bdev[0-9]*')):
            verify_map(plan)
            require((cs/'cache0').resolve(strict=True) == (sysdev(plan['nums'][1])/'bcache').resolve(strict=True), '注册的缓存盘不匹配')
            require(superblock(dm_path(plan),'backing device')['cset.uuid'] == plan['cset'], '缓存集 UUID 已变化')
            attach.write_text(plan['cset']+'\n')
        wait_for(lambda: any((sysdev(major_minor(dm_path(plan)))/'holders').glob('bcache[0-9]*')), '目标 bcache 设备未出现，请核对注册状态')
        dev, a = member(plan)
        job['device'] = dev
        check_free(dev)
        (a/'writeback_percent').write_text('0\n')
        (a/'writeback_running').write_text('1\n')
        job['stage']='flushing'
        save(job)
    except Exception as exc:
        fail(job, exc)
    return job


def observe(job):
    dev, a = member(job['plan'])
    require(dev == job['device'], '回写设备已变化')
    raw, state = read(a/'dirty_data'), read(a/'state')
    require(state in ('dirty','clean'), '缓存状态异常 '+state)
    size = dirty_bytes(raw)
    job.update(dirty=raw, peak=max(job['peak'],size), clean_reads=(job['clean_reads']+1 if size == 0 and state == 'clean' else 0))
    job['progress']=round(100*(1-size/job['peak'])) if job['peak'] else None
    if job['clean_reads'] >= 2:
        job['writeback_verified'] = True
        check_free(dev)
        MOUNTS.mkdir(mode=0o755, exist_ok=True)
        require(not MOUNTS.is_symlink() and MOUNTS.stat().st_uid == 0 and not MOUNTS.stat().st_mode & 0o022, '验数目录权限异常')
        job['fs_uuid'] = str(uuid.UUID(run('blkid','-p','-s','UUID','-o','value',dev)))
        require(not job['plan'].get('origin_fs') or job['fs_uuid'] == job['plan']['origin_fs'], '回写后文件系统 UUID 已变化')
        mount_ro(dev, Path(job['mount']))
        job.update(stage='mounted',progress=100)
    save(job)


def clean_device(job):
    dev, a = member(job['plan'])
    require(dev == job['device'] and read(a/'state') == 'clean' and dirty_bytes(read(a/'dirty_data')) == 0, '目标尚未完成回写')
    return dev, a


def available_for_delete(job):
    dev, _ = clean_device(job)
    require(not mount_info(job['mount']) and not mount_info(job['plan']['target']), '请先卸载存储空间')
    check_free(dev)


def cleanup_validation_dirs():
    """Called under the task lock after restoring the original volume. Never recurse."""
    try:
        root = MOUNTS.lstat()
    except FileNotFoundError:
        return True
    if (not stat.S_ISDIR(root.st_mode) or MOUNTS.resolve() != MOUNTS or
            root.st_uid != 0 or root.st_mode & 0o022):
        return False
    listing = json.loads(run('findmnt', '--json', '--list', '--output', 'TARGET'))
    mounted = {entry['target'] for entry in listing['filesystems']}
    if str(MOUNTS) in mounted:
        return False

    complete = True
    for path in MOUNTS.iterdir():
        if not re.fullmatch(r'[0-9a-f]{24}', path.name):
            continue
        try:
            # Only a completed task record identifies a removable directory.
            job = json.loads(read(ROOT / (path.name + '.json')))
            if job.get('id') != path.name or job.get('stage') != 'done':
                continue
            info = path.lstat()
            if (str(path) in mounted or not stat.S_ISDIR(info.st_mode) or
                    info.st_uid != 0 or info.st_mode & 0o077):
                complete = False
                continue
            path.rmdir()  # Kernel also rejects a mount or file added since the check.
        except FileNotFoundError:
            continue
        except (OSError, ValueError, AttributeError):
            complete = False
    try:
        MOUNTS.rmdir()
    except OSError as exc:
        if exc.errno not in (errno.ENOENT, errno.ENOTEMPTY, errno.EEXIST):
            complete = False
    return complete


def remove(job):
    plan = job['plan']
    require(job['stage'] in ('mounted','unmounted'), '当前阶段不允许删除')
    available_for_delete(job)
    # Older pending jobs recorded a generated directory as the unknown target.
    if plan.get('private_target') and plan['target'] == '/mnt/nas-ssh-bcache-restored-' + job['id']:
        plan = dict(plan, target='')
    require(plan_for(job['id'], for_start=False) == plan, '卷配置已变化，请重新核实')
    job['stage']='removing'
    save(job)
    try:
        available_for_delete(job)
        dev,a = clean_device(job)
        (a/'detach').write_text('1\n')
        wait_for(lambda: not (a/'cache').exists(), '分离缓存未完成')
        check_free(dev)
        (a/'stop').write_text('1\n')
        wait_for(lambda: not (sysdev(major_minor(dm_path(plan)))/'bcache').exists(),'后备设备未注销')
        cs = SYS/'fs/bcache'/plan['cset']
        if cs.exists():
            require(not list(cs.glob('bdev[0-9]*')) and (cs/'cache0').resolve(strict=True) == (sysdev(plan['nums'][1])/'bcache').resolve(strict=True), '缓存集仍被使用')
            require(len(list(cs.glob('cache[0-9]*'))) == 1, '缓存组成员已变化')
            (cs/'stop').write_text('1\n')
            wait_for(lambda: not cs.exists(),'缓存集未注销')
        verify_map(plan)
        run('dmsetup','remove','--retry',plan['map'])
        check_free(plan['paths'][2])
        require(run('blkid','-p','-s','UUID','-o','value',plan['paths'][2]).lower() == job['fs_uuid'], '原始卷文件系统 UUID 不匹配')
        if plan.get('private_target'):
            job.update(stage='done', mount='', manual_mount=True)
        else:
            mount_ro(plan['paths'][2], Path(plan['target']))
            job.update(stage='done', mount=plan['target'])
        save(job)
    except Exception as exc:
        fail(job, exc)
    else:
        try:
            cleaned = cleanup_validation_dirs()
        except (OSError, ValueError, KeyError, subprocess.SubprocessError):
            cleaned = False
        if not cleaned:
            job['cleanup_note'] = '部分验证目录已保留，可检查验证目录的内容和挂载状态。'
            save(job)


def public(job):
    result = {k:v for k,v in job.items() if k not in ('plan', 'peak','initial','clean_reads','fs_uuid')}
    plan = job['plan']
    result.update(name=plan['name'], target=plan.get('target'), can_delete=False)
    for flag in ('device_only','private_target','from_backup'):
        if plan.get(flag):
            result[flag] = True
    paths = plan.get('paths', [])
    if len(paths) == 3:
        result.update(header=paths[0], cache=paths[1], origin=paths[2])
        cache_path = Path(paths[1])
        if cache_path.parent.parent == Path('/dev') and cache_path.parent.name != 'mapper':
            result['pool_name'] = cache_path.parent.name
    # Older jobs did not store a separate verification flag.
    if 'writeback_verified' not in job:
        result['writeback_verified'] = (job['stage'] in ('mounted', 'unmounted', 'removing', 'done')
                                       and job.get('clean_reads', 0) >= 2)
    if job['stage'] in ('mounted','unmounted'):
        try:
            available_for_delete(job)
            result.update(can_delete=True,stage='unmounted')
        except (OSError,ValueError,subprocess.SubprocessError):
            pass
    return result


@contextlib.contextmanager
def lock():
    ROOT.mkdir(mode=0o700,exist_ok=True)
    require(not ROOT.is_symlink() and ROOT.stat().st_uid==0 and ROOT.stat().st_mode & 0o077 == 0,'任务目录权限异常')
    with (ROOT/'lock').open('a') as handle:
        fcntl.flock(handle,fcntl.LOCK_EX)
        yield


def monitor(key):
    while True:
        with lock():
            job=json.loads(read(ROOT/(key+'.json')))
            if job['stage'] != 'flushing':
                return
            try:
                observe(job)
            except Exception as exc:
                fail(job,exc)
        time.sleep(3)


def spawn_monitor(key):
    pid=os.fork()
    if pid:
        return
    os.setsid()
    with open(os.devnull,'r+b',buffering=0) as null:
        for fd in (0,1,2):
            os.dup2(null.fileno(),fd)
    try:
        monitor(key)
    finally:
        os._exit(0)


def unmount_validation_volume(path):
    try:
        run('umount', path)
    except ValueError as exc:
        reason = str(exc).lower()
        if 'busy' in reason:
            raise ValueError('验证数据卷正在被占用。请关闭正在查看该卷的文件或窗口，将终端切换到挂载目录以外，再重试卸载。') from exc
        if 'not mounted' in reason:
            raise ValueError('验证数据卷当前未挂载，请重新扫描。') from exc
        raise ValueError('卸载验证数据卷失败，请核对挂载状态和权限后重试。') from exc
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError('卸载验证数据卷未获确认，请重新扫描挂载状态。') from exc


def dispatch(req):
    action, key = req['action'], req.get('id','')
    if action == 'scan':
        items=inventory()
        jobs=[public(json.loads(read(f))) for f in ROOT.glob('*.json')]
        active={j['id'] for j in jobs}
        return {'items':[{k:v for k,v in i.items() if k!='plan'} for i in items if i.get('id') not in active], 'jobs':jobs}
    require(re.fullmatch('[0-9a-f]{24}',key), '目标无效')
    record=ROOT/(key+'.json')
    with lock():
        if action=='start':
            require(not record.exists(), '任务已存在，请刷新状态')
            plan = plan_for(key)
            require(revision(plan) == req.get('revision'), '扫描后目标已变化，请重新扫描')
            job=start(plan)
        else:
            job=json.loads(read(record))
            if action=='unmount':
                require(job['stage']=='mounted', '当前状态不可卸载')
                dev,_=clean_device(job)
                verify_mount(dev,Path(job['mount']))
                unmount_validation_volume(job['mount'])
                available_for_delete(job)
                job['stage']='unmounted'
                save(job)
            elif action=='delete':
                require(req.get('verified') is True,'请先确认数据已核对')
                remove(job)
            else:
                require(action=='status', '操作无效')
    if action=='start' and job['stage']=='flushing':
        spawn_monitor(key)
    return public(job)


if __name__=='__main__':
    try:
        print(json.dumps({'ok':True,'data':dispatch(json.loads(sys.argv[1]))},ensure_ascii=True))
    except Exception as exc:
        print(json.dumps({'ok':False,'message':str(exc) or type(exc).__name__},ensure_ascii=True))

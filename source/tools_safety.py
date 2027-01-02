"""Device-bound operations for the three storage tools.

An unknown remote state is never evidence that a destructive operation succeeded.
Only resources with a matching ownership record may be automatically removed.
"""
from __future__ import annotations

import asyncio
import contextvars
import functools
import hashlib
import json
import math
from pathlib import Path
import posixpath
import re
import shlex
import time
import uuid

_context = contextvars.ContextVar("nas_tool_connection", default=None)
_busy = {}
q = shlex.quote

_GIB = 1024**3
_SNAPSHOT_METADATA = _GIB
_SYSTEM_RESERVE = _GIB
_OTHER_RESERVE = 256 * 1024**2


def _without_home_warning(value):
    """Strip only an SSH startup prefix and its matching bash diagnostics."""
    text = value or ""
    if not text.lstrip().startswith("Could not chdir to home directory "):
        return text
    lines = text.splitlines(keepends=True)
    home = None
    for i, line in enumerate(lines):
        message = line.strip()
        if not message:
            continue
        warning = re.fullmatch(r"Could not chdir to home directory (/[^\r\n]+): (?:No such file or directory|Permission denied)", message)
        if warning:
            home = warning[1].rstrip('/')
            continue
        if home and message in (f"bash: {home}/.bashrc: Permission denied", f"/bin/bash: {home}/.bashrc: Permission denied"):
            continue
        return ''.join(lines[i:])
    return ''

# These units keep remote access, NAS control and storage management available.
# Keep them visible in scans, but never stop them to release a mounted volume.
VOLUME_PROTECTED_SERVICES = {
    "ssh.service": "SSH 连接",
    "sshd.service": "SSH 连接",
    "nginx.service": "网页与管理入口",
    "gateway_serv.service": "网页与管理入口",
    "entry_serv.service": "网页与管理入口",
    "nasagent_serv.service": "UGLink 远程连接",
    "net_serv.service": "网络管理",
    "ctl_serv.service": "NAS 控制服务",
    "ugos_serv.service": "系统基础服务",
    "ugbus.service": "系统共享依赖",
    "redis-server.service": "网关共享依赖",
    "redis.service": "网关共享依赖",
    "storage_serv.service": "存储管理",
}


def volume_service_protection(unit):
    if unit.startswith("ssh"):
        return "SSH 连接"
    if unit.startswith("systemd-"):
        return "系统基础服务"
    # Protect instantiated forms too, e.g. redis-server@cache.service.
    base = unit.split("@", 1)[0] + ".service" if "@" in unit and unit.endswith(".service") else unit
    return VOLUME_PROTECTED_SERVICES.get(base, "")


def check_connection(session):
    ctx = _context.get()
    if ctx and ctx[0] is session and (session.conn is not ctx[1] or session.tool_token != ctx[2]):
        raise RuntimeError("连接已改变，已停止后续命令；请重新探测原设备")


def tool_operation(mutating=False, timeout=120):
    def decorate(fn):
        @functools.wraps(fn)
        async def call(self, *args, **kwargs):
            current = _context.get()
            if current and current[0] is self:
                check_connection(self)
                return await fn(self, *args, **kwargs)
            if self.conn is None or not self.password:
                return {"ok": False, "msg": "需已连接且提供密码（sudo）"}
            key = (self.host.lower(), self.port)
            if mutating and key in _busy:
                return {"ok": False, "msg": "该设备还有工具操作正在执行，请等待完成后重试", "busy": True}
            task = {"id": uuid.uuid4().hex, "device": f"{self.host}:{self.port}",
                    "operation": fn.__name__, "target": "/".join(str(x) for x in args[:2]),
                    "started_at": time.time(), "status": "running", "token": self.tool_token}
            token = _context.set((self, self.conn, self.tool_token))
            if mutating:
                _busy[key] = task
            try:
                result = await asyncio.wait_for(fn(self, *args, **kwargs), timeout)
                check_connection(self)
                task.update(status="merging" if task.get("background") else ("done" if result.get("ok") else "error"), ended_at=time.time())
                result.setdefault("task", task)
                return result
            except (asyncio.TimeoutError, TimeoutError):
                task.update(status="unknown", ended_at=time.time())
                return {"ok": False, "task": task, "msg": "操作超时，远端结果未知。请重新探测状态后操作；未自动清理磁盘资源。"}
            except Exception as exc:
                task.update(status="error", ended_at=time.time())
                return {"ok": False, "task": task, "msg": str(exc) or type(exc).__name__}
            finally:
                if mutating and _busy.get(key) is task and not task.get("background"):
                    _busy.pop(key, None)
                _context.reset(token)
        return call
    return decorate


class StorageTools:
    @tool_operation()
    async def btdu_info(self):
        import btdu_tool
        arch = (await self._tool_run("uname -m")).strip()
        info, _ = btdu_tool.asset(arch)
        result = await self._sudo_run("findmnt -J -t btrfs -o TARGET,FSTYPE")
        check_connection(self)
        raw = _without_home_warning(result.stdout)
        errors = _without_home_warning(result.stderr).strip()
        if result.returncode not in (0, 1) or errors or (result.returncode == 1 and raw.strip()):
            raise RuntimeError("无法查询 BTRFS 挂载点：" + (errors or raw or f"findmnt 退出码 {result.returncode}")[-1000:])
        mounts = []
        def visit(rows):
            for row in rows:
                target = row.get("target", "")
                # The personal directory is also covered by its storage volume.
                normalized = posixpath.normpath(target)
                home = normalized == "/home" or normalized.startswith("/home/")
                if row.get("fstype") == "btrfs" and target.startswith("/") and not home and not any(ord(c) < 32 for c in target):
                    mounts.append(target)
                visit(row.get("children", []))
        visit(json.loads(raw or '{}').get("filesystems", []))
        digest = await self._tool_run("if test -f " + q(info["path"]) + " && test -x " + q(info["path"]) + " && test ! -L " + q(info["path"]) + "; then sha256sum -- " + q(info["path"]) + "; fi")
        info.update(mounts=sorted(set(mounts)), installed=digest.split()[:1] == [info["sha256"]])
        return {"ok": True, **info}

    @tool_operation(mutating=True, timeout=180)
    async def btdu_install(self, mount):
        import btdu_tool
        info = await self.btdu_info()
        if not info.get("ok"):
            return info
        if mount and mount not in info["mounts"]:
            raise ValueError("目标不是当前已挂载的 BTRFS 文件系统，请重新检测")
        if info["installed"]:
            return {**info, "already_installed": True, "command": q(info["path"]) + " " + q(mount) if mount else "",
                    "msg": "已存在工具，无需重复注入"}
        _, data = btdu_tool.asset(info["architecture"])
        script, payload = btdu_tool.transfer(info, data)
        check_connection(self)
        result = await self.conn.run("cd / && sudo -S -p '' bash --noprofile --norc -c " + q(script),
            input=self.password + "\n" + payload, check=False, timeout=150)
        check_connection(self)
        if result.returncode != 0 or _without_home_warning(result.stdout).strip() != info["sha256"]:
            raise RuntimeError("btdu 注入未获确认，请重新检测，并检查 sudo 权限、/root 空间及连接。" + (result.stderr or "")[-1000:])
        return {**info, "ok": True, "installed": True, "already_installed": False,
                "command": q(info["path"]) + " " + q(mount) if mount else "", "msg": "注入成功"}

    async def _tool_run(self, command):
        check_connection(self)
        result = await self._sudo_run(command)
        check_connection(self)
        if result.returncode != 0:
            raise RuntimeError((_without_home_warning(result.stderr) + _without_home_warning(result.stdout))[-2000:] or f"远程命令失败（退出码 {result.returncode}）")
        if len(result.stdout or "") > 1048576:
            raise RuntimeError("远端输出超过 1MiB，本次结果不完整")
        return _without_home_warning(result.stdout)

    @staticmethod
    def _lvm_name(value):
        if not re.fullmatch(r"[A-Za-z0-9_+][A-Za-z0-9_.+-]{0,126}", value or ""):
            raise ValueError("VG/LV 名称无效")
        return value

    async def _lv_info(self, vg, name):
        self._lvm_name(vg); self._lvm_name(name)
        raw = await self._tool_run("lvs --reportformat json -o vg_name,lv_name,lv_uuid,origin,origin_uuid,lv_attr,devices,data_percent " + q(vg))
        rows = json.loads(raw)["report"][0]["lv"]
        matches = [r for r in rows if r['vg_name'].strip() == vg and r['lv_name'].strip() == name]
        if len(matches) > 1:
            # lvs -o devices can emit a row per segment of the same LV.
            if len({(r['lv_uuid'], r['origin_uuid'], r['lv_attr'], r['origin']) for r in matches}) != 1:
                raise RuntimeError('无法唯一确认逻辑卷，已停止')
            matches[0]['devices'] = ','.join(r['devices'] for r in matches)
        return matches[0] if matches else None

    async def _is_lv_mounted(self, vg_name, lv_name):
        self._lvm_name(vg_name); self._lvm_name(lv_name)
        raw = await self._tool_run("lsblk -J -o NAME,MOUNTPOINTS " + q(f"/dev/{vg_name}/{lv_name}"))
        nodes = json.loads(raw).get("blockdevices")
        if not nodes:
            raise RuntimeError("无法确认逻辑卷挂载状态，禁止还原")
        def mounts(items):
            found = []
            for node in items:
                found.extend(x for x in (node.get("mountpoints") or [node.get("mountpoint")]) if x)
                found.extend(mounts(node.get("children", [])))
            return found
        values = mounts(nodes)
        return bool(values), ", ".join(values)

    async def _find_loop_for_img(self, img_path):
        raw = await self._tool_run("losetup --json --output NAME,BACK-FILE")
        matches = [r["name"] for r in json.loads(raw).get("loopdevices", []) if r.get("back-file") == img_path]
        if len(matches) > 1:
            raise RuntimeError("镜像关联多个 loop，需人工确认")
        return matches[0] if matches else ""

    async def _pv_info(self, loop):
        raw = await self._tool_run("pvs --reportformat json --units b --nosuffix -o pv_name,pv_uuid,vg_name,pv_used " + q(loop))
        rows = json.loads(raw)["report"][0]["pv"]
        if len(rows) != 1:
            raise RuntimeError("无法唯一确认 PV")
        return rows[0]

    async def _image_op(self, action, **args):
        script = (Path(__file__).parent / 'remote' / 'snapshot_image.py').read_text('utf-8')
        command = 'python3 -I -c ' + q(script) + ' ' + q(action) + ' ' + q(json.dumps(args))
        return json.loads(await self._tool_run(command))

    def _owner_path(self, vg, snap):
        name = hashlib.sha256((vg + '/' + snap).encode()).hexdigest()
        return '/var/lib/ugreen-nssh-tools/snapshot-' + name + '.json'

    async def _read_owner(self, vg, snap):
        path = q(self._owner_path(vg, snap))
        raw = await self._tool_run(f'test ! -L {path} && (if test -e {path}; then test -f {path} && cat -- {path}; else echo absent; fi)')
        if raw.strip() == 'absent':
            return None
        owner = json.loads(raw)
        if not isinstance(owner, dict) or owner.get('vg') != vg or owner.get('snap') != snap:
            raise RuntimeError('快照归属记录与卷组或快照名不一致，已停止')
        return owner

    async def _snapshot_owner(self, vg, snap, info):
        owner = await self._read_owner(vg, snap)
        if owner and (not owner.get('lv_uuid') or owner['lv_uuid'] != info.get('lv_uuid', '').strip()):
            raise RuntimeError('快照 UUID 与归属记录不一致，操作已阻止')
        return owner

    @staticmethod
    def _snapshot_binding(vg, snap, lv_uuid, origin, origin_uuid, owner):
        # A confirmation is for this exact row, including legacy/no-record state.
        if not all((vg, snap, lv_uuid, origin, origin_uuid)):
            raise RuntimeError('快照或源卷身份不完整，请重新探测')
        if owner and (owner.get('origin', origin) != origin or owner.get('origin_uuid', origin_uuid) != origin_uuid):
            raise RuntimeError('源卷与归属记录不一致，请重新探测')
        return hashlib.sha256(json.dumps([vg, snap, lv_uuid, origin, origin_uuid, owner], sort_keys=True).encode()).hexdigest()

    async def _check_loop(self, owner):
        loop = owner['loop']
        if not re.fullmatch(r'/dev/loop[0-9]+', loop):
            raise RuntimeError('loop 设备无效')
        raw = await self._tool_run('losetup --json --output NAME,BACK-FILE,BACK-INO,BACK-MAJ:MIN')
        rows = json.loads(raw)['loopdevices']
        dev, inode, _ = owner['image_identity'].split(':')
        dev = int(dev)
        # Linux dev_t (major / minor); the client also runs on Windows.
        disk = '%d:%d' % ((dev >> 8 & 0xfff) | (dev >> 32 & 0xfffff000), (dev & 255) | (dev >> 12 & 0xffffff00))
        def backing_matches(row):
            # Some util-linux versions pad BACK-MAJ:MIN even in JSON output.
            return str(row.get('back-ino')) == inode and str(row.get('back-maj:min')).strip() == disk

        attached = [r for r in rows if r['name'] == loop or r.get('back-file') == owner['image'] or
                    backing_matches(r)]
        if (len(attached) != 1 or attached[0]['name'] != loop or attached[0].get('back-file') != owner['image']
                or not backing_matches(attached[0])):
            raise RuntimeError('loop 的路径、设备或文件编号不匹配，已停止')
        await self._image_op('verify', **owner)

    @staticmethod
    def _check_snapshot_pv(info, owner):
        # lvs reports classic snapshot COW extents as /dev/loopN(start).
        devices = [s.strip() for s in info.get('devices', '').split(',')]
        if not all(re.fullmatch(re.escape(owner['loop']) + r'\([0-9]+\)', s) for s in devices):
            raise RuntimeError('快照实际占用的 PV 与归属记录不一致，已停止')

    async def _validate_owner(self, owner, empty=False):
        if not owner or not all(owner.get(k) for k in ('image', 'loop', 'pv_uuid', 'image_identity')):
            raise RuntimeError('缺少资源归属证明，已保留镜像和 loop')
        await self._check_loop(owner)
        pv = await self._pv_info(owner['loop'])
        if pv['pv_uuid'].strip() != owner['pv_uuid'] or pv.get('vg_name', '').strip() != owner['vg']:
            raise RuntimeError('PV UUID/卷组已改变，禁止清理')
        if empty and float(pv['pv_used'].strip()) != 0:
            raise RuntimeError('PV 仍有数据引用，已保留镜像和 loop')

    async def _snapshot_cleanup(self, vg_name, loop, img_path, snap_name='snap', *, owner=None):
        if not owner or (vg_name, snap_name, loop, img_path) != tuple(owner.get(k) for k in ('vg','snap','loop','image')):
            raise RuntimeError('快照资源归属不一致，禁止清理')
        recorded = bool(owner.get('lv_uuid'))
        if await self._read_owner(vg_name, snap_name) != (owner if recorded else None):
            raise RuntimeError('快照归属记录已变化，禁止清理')
        if await self._lv_info(vg_name, snap_name):
            raise RuntimeError('同名快照仍存在，禁止清理')
        await self._validate_owner(owner, empty=True)
        await self._tool_run(f'vgreduce {q(vg_name)} {q(loop)}')
        pv = await self._pv_info(loop)
        if pv['pv_uuid'].strip() != owner['pv_uuid'] or pv.get('vg_name', '').strip() or float(pv['pv_used']) != 0:
            raise RuntimeError('PV 清理状态不一致，已停止')
        await self._check_loop(owner)
        await self._tool_run('pvremove -y ' + q(loop))
        await self._check_loop(owner)
        await self._tool_run('losetup -d ' + q(loop))
        if await self._find_loop_for_img(img_path):
            raise RuntimeError('镜像仍被 loop 引用，已保留')
        await self._image_op('remove', **owner)
        if recorded:
            # Never remove a replacement record (or any record on create failure).
            path = self._owner_path(vg_name, snap_name)
            script = "import json,os,sys; p=sys.argv[1]; data=json.load(open(p)); data==json.loads(sys.argv[2]) or sys.exit('归属记录已变化'); os.unlink(p)"
            await self._tool_run('python3 -I -c ' + q(script) + ' ' + q(path) + ' ' + q(json.dumps(owner)))

    async def _snapshot_available(self, directory):
        lines = (await self._tool_run("df -B1 --output=avail " + q(directory))).strip().splitlines()
        if len(lines) != 2 or not re.fullmatch(r"-?[0-9]+", lines[1].strip()):
            raise RuntimeError("无法确认镜像目录可用空间，请重新探测或更换路径")
        return max(0, int(lines[1]))

    @tool_operation()
    async def snapshot_space(self):
        free = await self._snapshot_available("/overlay")
        return {"ok": True, "overlay_free": f"{free / _GIB:.2f} GiB",
                "overlay_free_bytes": free,
                "overlay_limit_bytes": max(0, free - _SNAPSHOT_METADATA - _SYSTEM_RESERVE)}

    @tool_operation(mutating=True, timeout=180)
    async def snapshot_create(self, vg_name, lv_name, snap_size='10G', img_path='/overlay/snap.img', *, expected_uuid):
        snap_name = self._lvm_name(lv_name + '-snap')
        if not re.fullmatch(r'[0-9]+(?:\.[0-9]+)?[gG]', snap_size or '') or not 0 < float(snap_size[:-1]) <= 65536:
            raise ValueError('快照大小须为大于 0 的 G 单位容量（如 10G）')
        if not img_path.startswith('/') or any(ord(c) < 32 for c in img_path):
            raise ValueError('镜像须使用有效绝对路径')
        if await self._lv_info(vg_name, snap_name) or await self._read_owner(vg_name, snap_name):
            raise RuntimeError('同名快照或归属记录已存在，请先核实')
        async def check_origin():
            origin = await self._lv_info(vg_name, lv_name)
            if not expected_uuid or not origin or origin['lv_uuid'].strip() != expected_uuid:
                raise RuntimeError('源卷身份已变化，请重新探测')
            if origin.get('origin', '').strip() or origin['lv_attr'][:1] in ('C', 's', 'S', 'o', 'O'):
                raise RuntimeError('源卷已存在快照或使用缓存，不能创建')
        await check_origin()
        target = await self._image_op('resolve', path=img_path)
        parent = target['parent']
        filesystems = json.loads(await self._tool_run('findmnt -J -T ' + q(parent) + ' -o SOURCE,FSTYPE,TARGET'))['filesystems']
        if len(filesystems) != 1:
            raise RuntimeError('无法唯一确认镜像所在文件系统')
        fs = filesystems[0]
        volume = re.match(r'^(/volume[0-9]+)(?:/|$)', parent)
        if volume and fs.get('target') != volume[1]:
            raise RuntimeError('目标存储空间未挂载或挂载位置不符，请检查镜像目录')
        source = (fs.get('source') or '').split('[', 1)[0]
        if not source.startswith('/dev/') or fs.get('fstype') not in ('ext4', 'xfs'):
            raise RuntimeError('请将快照镜像保存到独立的 ext4/XFS 存储空间')
        backing = await self._tool_run('lsblk -s -r -n -o NAME ' + q(source))
        if not backing.strip() or vg_name.replace('-', '--') + '-' in backing or vg_name + '/' in backing or re.search(r'\bloop\d+', backing):
            raise RuntimeError('镜像存储须独立于目标卷组，禁止建立循环依赖')
        size = math.ceil(float(snap_size[:-1]) * _GIB) + _SNAPSHOT_METADATA
        system = fs.get('target') in ('/', '/overlay') or parent == '/overlay' or parent.startswith('/overlay/')
        reserve = _SYSTEM_RESERVE if system else _OTHER_RESERVE
        if await self._snapshot_available(parent) < size + reserve:
            if system:
                raise RuntimeError(f'系统盘空间不足，无法创建 {snap_size} 快照。请将镜像保存到其他独立存储空间（如 /volume2）。镜像元数据和系统各需预留 1 GiB。')
            raise RuntimeError('镜像所在存储空间不足（含 1 GiB 元数据及 256 MiB 保留空间），请更换目录')
        allocation = await self._image_op('allocate', target=target, size=size, reserve=reserve)
        image = allocation['image']
        renamed = allocation.pop('renamed', False)
        steps = [('同名文件已保留，新镜像另存为：' if renamed else '已独占创建并预留镜像空间：') + image]
        owner = None
        loop = ''
        try:
            loop = (await self._tool_run('losetup --find --show -- ' + q(image))).strip()
            await self._check_loop(dict(allocation, loop=loop))
            await self._tool_run(f'vgextend {q(vg_name)} {q(loop)}')
            pv = await self._pv_info(loop)
            owner = dict(allocation, vg=vg_name, snap=snap_name, origin=lv_name, origin_uuid=expected_uuid,
                         loop=loop, pv_uuid=pv['pv_uuid'].strip())
            await self._validate_owner(owner, empty=True)
            await check_origin()
            await self._tool_run(f'lvcreate -s -n {q(snap_name)} -L {q(snap_size)} {q(vg_name + "/" + lv_name)} {q(loop)}')
            info = await self._lv_info(vg_name, snap_name)
            if (not info or info.get('origin', '').strip() != lv_name or not info.get('lv_uuid', '').strip()
                    or not info['lv_attr'].startswith('s') or info['origin_uuid'].strip() != expected_uuid):
                raise RuntimeError('创建后无法确认快照身份，已保留资源')
            self._check_snapshot_pv(info, owner)
            owner['lv_uuid'] = info['lv_uuid'].strip()
            path = self._owner_path(vg_name, snap_name)
            # Publish the complete record with a non-replacing hard link under a root-only directory.
            tmp = q(path + '.' + uuid.uuid4().hex)
            await self._tool_run('install -d -m 700 /var/lib/ugreen-nssh-tools && (umask 077; set -C; printf %s ' +
                                 q(json.dumps(owner)) + ' > ' + tmp + ' && ln -T -- ' + tmp + ' ' + q(path) + ' && rm -- ' + tmp + ')')
            steps.append('已绑定源卷、快照、PV、loop 和镜像身份')
            return {'ok': True, 'img_path': image, 'loop': loop, 'snap_name': snap_name,
                    'steps': steps, 'msg': '快照创建成功；重启前须删除或还原快照，勿单独移除镜像/loop'}
        except Exception as exc:
            if owner and not owner.get('lv_uuid') and not isinstance(exc, (TimeoutError, asyncio.TimeoutError)):
                try:
                    await self._snapshot_cleanup(vg_name, loop, image, snap_name, owner=owner)
                    steps.append('已核实快照不存在且 PV 无引用，清理本次创建的资源')
                    return {'ok': False, 'steps': steps, 'msg': '创建失败：' + str(exc)}
                except Exception as cleanup_error:
                    steps.append('回滚未完成：' + str(cleanup_error))
            steps.append('资源已保留供检查：' + image + (' / ' + loop if loop else ''))
            return {'ok': False, 'steps': steps, 'img_path': image, 'loop': loop,
                    'msg': '创建失败：' + str(exc) + '。未执行不确定的自动删除。'}

    async def _confirmed_snapshot(self, vg, snap, info, binding):
        owner = await self._snapshot_owner(vg, snap, info)
        actual = self._snapshot_binding(vg, snap, info['lv_uuid'].strip(), info['origin'].strip(),
                                        info['origin_uuid'].strip(), owner)
        if not binding or binding != actual:
            raise RuntimeError('待确认的快照、源卷或镜像已变化，请重新探测并确认')
        if owner:
            self._check_snapshot_pv(info, owner)
            await self._validate_owner(owner)
        return owner

    @staticmethod
    def _guarded_snapshot_command(vg, snap, info, action):
        # Repeat the fingerprint check inside the remote command, including
        # inside the detached restore process, after its launch delay.
        target = q(vg + '/' + snap)
        key = '|'.join(info[k].strip() for k in ('lv_uuid','origin_uuid','origin','lv_attr'))
        return ("actual=$(LC_ALL=C lvs --noheadings --separator '|' -o lv_uuid,origin_uuid,origin,lv_attr " + target +
                ") && [ \"$(printf %s \"$actual\" | tr -d '[:space:]')\" = " + q(key) +
                ' ] && ' + action + ' ' + target)

    @tool_operation(mutating=True, timeout=180)
    async def snapshot_delete(self, vg_name, snap_name='snap', *, binding=''):
        info = await self._lv_info(vg_name, snap_name)
        if not info:
            return {'ok': False, 'msg': '快照不存在，未执行任何资源清理'}
        if not info.get('origin', '').strip() or not info.get('lv_attr', '').startswith('s'):
            return {'ok': False, 'msg': '目标不是可删除的普通快照'}
        owner = await self._confirmed_snapshot(vg_name, snap_name, info, binding)
        await self._tool_run(self._guarded_snapshot_command(vg_name, snap_name, info, 'lvremove -y'))
        if await self._lv_info(vg_name, snap_name):
            raise RuntimeError('快照仍然存在，未清理')
        if not owner:
            return {'ok': True, 'warning': True, 'msg': '快照已删除。旧快照缺少资源归属记录，已保留 PV/loop/镜像，请人工核对后清理。'}
        await self._snapshot_cleanup(vg_name, owner['loop'], owner['image'], snap_name, owner=owner)
        return {'ok': True, 'msg': '快照已删除，已验证并清理所属镜像：' + owner['image']}

    @tool_operation(mutating=True, timeout=180)
    async def snapshot_restore(self, vg_name, snap_name="snap", *, binding=""):
        info = await self._lv_info(vg_name, snap_name)
        origin = (info or {}).get("origin", "").strip()
        if not info or not origin or not info.get("lv_attr", "").startswith("s") or info.get("lv_attr", "")[4:5] in ("I", "S"):
            return {"ok": False, "msg": "快照缺失、类型不支持或已失效，禁止还原"}
        if info.get("data_percent", "").strip() and float(info["data_percent"]) >= 100:
            return {"ok": False, "msg": "快照 COW 空间已满，禁止还原"}
        origin_info = await self._lv_info(vg_name, origin)
        if not origin_info or origin_info["lv_uuid"].strip() != info.get("origin_uuid", "").strip():
            raise RuntimeError("源 LV 身份未知或已改变，禁止还原")
        mounted, mp = await self._is_lv_mounted(vg_name, origin)
        snap_mounted, snap_mp = await self._is_lv_mounted(vg_name, snap_name)
        if mounted or snap_mounted:
            return {"ok": False, "needs_unmount": True, "msg": "源卷或快照仍挂载于 " + (mp or snap_mp) + "，请先卸载"}
        owner = await self._confirmed_snapshot(vg_name, snap_name, info, binding)
        device = vg_name.replace("-", "--") + "-" + origin.replace("-", "--")
        await self._tool_run("command -v lvconvert && command -v setsid && command -v nohup")
        await self._tool_run("dmsetup status " + q(device))  # availability and exact target preflight
        task = _busy[(self.host.lower(), self.port)]
        root = "/var/lib/ugreen-nssh-tools/merge-" + task["id"]
        await self._tool_run("install -d -m 700 " + q(root))
        script = self._guarded_snapshot_command(vg_name, snap_name, info, "lvconvert --merge") + "; rc=$?; printf '%s\\n' \"$rc\" > " + q(root + "/exit.tmp") + "; mv " + q(root + "/exit.tmp") + " " + q(root + "/exit")
        await self._tool_run("setsid nohup sh -c " + q(script) + " > " + q(root + "/log") + " 2>&1 < /dev/null &")
        job = {"id": task["id"], "status": "merging", "device": device, "vg": vg_name,
               "snap": snap_name, "origin": origin, "origin_uuid": origin_info["lv_uuid"], "token": self.tool_token,
               "root": root, "owner": owner, "steps": [], "percent": None,
               "started_at": time.time(), "msg": "正在核实目标卷合并状态", "task": task}
        self.restore_job = job
        task["background"] = True
        self.restore_task = asyncio.create_task(self._watch_restore_merge(job))
        return {"ok": True, "merging": True, "msg": "已提交还原任务，正在监视进度", "task_id": task["id"]}

    async def _watch_restore_merge(self, job):
        try:
            while time.time() - job["started_at"] < 86400:
                check_connection(self)
                info = await self._lv_info(job["vg"], job["origin"])
                if not info or info["lv_uuid"] != job["origin_uuid"]:
                    raise RuntimeError("源 LV 身份改变或无法核实，禁止清理")
                line = await self._tool_run("dmsetup status " + q(job["device"]))
                if "snapshot-merge" in line:
                    match = re.search(r"\b(\d+)/(\d+)\b", line)
                    if match:
                        rem, total = map(int, match.groups())
                        job.setdefault("start_remaining", rem)
                        job.update(remaining=rem, total=total, percent=round(100 * (1 - rem / max(1, job["start_remaining"])), 1))
                elif not line.strip() or not all(re.match(r"^\d+\s+\d+\s+(?:linear|snapshot-origin)(?:\s|$)", x.strip()) for x in line.splitlines()):
                    raise RuntimeError("目标卷映射状态未知，禁止清理")
                code = (await self._tool_run("if test -f " + q(job["root"] + "/exit") + "; then cat " + q(job["root"] + "/exit") + "; else echo pending; fi")).strip()
                if code != "pending" and code != "0":
                    tail = await self._tool_run("tail -c 2000 " + q(job["root"] + "/log"))
                    raise RuntimeError("lvconvert 失败：" + tail)
                if code == "0" and "snapshot-merge" not in line:
                    if "snapshot-origin" in line or await self._lv_info(job["vg"], job["snap"]):
                        raise RuntimeError("合并未完成或延迟合并，已保留全部资源")
                    owner = job["owner"]
                    if owner:
                        job.update(status="cleaning", msg="合并已确认，正在验证并清理所属资源")
                        await self._snapshot_cleanup(job["vg"], owner["loop"], owner["image"], job["snap"], owner=owner)
                    job.update(status="done", percent=100, warning=not bool(owner), msg="目标快照合并完成" + ("，资源已清理" if owner else "；旧快照无归属记录，已保留 PV/loop/镜像供人工核对"))
                    return
                await asyncio.sleep(2)
            raise RuntimeError("合并监视达到 24 小时上限，远端状态待确认")
        except asyncio.CancelledError:
            job.update(status="error", msg="连接已关闭，停止本机监视；NAS 合并可能仍在进行，未清理资源")
        except Exception as exc:
            job.update(status="error", msg=str(exc) + "；已保留资源")
        finally:
            key = (self.host.lower(), self.port)
            if _busy.get(key) is job.get("task"):
                _busy.pop(key, None)
            job["task"].update(status=job["status"], ended_at=time.time())

    @staticmethod
    def _balance_state(rc, text):
        text = (text or "").strip()
        if rc in (0, 1) and re.fullmatch(r"No balance found on .+", text, re.I):
            return {"ok": True, "state": "none", "text": text}
        # btrfs-progs also returns 1 for an active/paused balance. Accept
        # only its status line and optional progress, never unrelated errors.
        status = re.fullmatch(
            r"Balance on (?:'[^'\r\n]+'|/\S+) is (running|paused)(?:, (?:cancel|pause) requested)?"
            r"(?:\s+(\d+)\s+out of about\s+(\d+)\s+chunks balanced(?:\s+\(\d+ considered\))?,?\s+"
            r"(-?\d+|-?nan|-?inf)%\s*left)?", text, re.I)
        if rc in (0, 1) and status:
            progress = None
            if status[2] and int(status[3]) > 0 and status[4].lstrip("-").isdigit():
                progress = {"done": int(status[2]), "total": int(status[3]),
                            "pct": max(0, min(100, 100 - int(status[4])))}
            return {"ok": True, "state": status[1].lower(), "progress": progress, "text": text}
        return {"ok": False, "state": "unknown", "msg": "无法确认 balance 状态：" + text[-1000:], "text": text[-1000:]}

    @staticmethod
    def _btrfs_parse_size(text):
        match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([KMGTPE]?)(i?)B\s*", text or "", re.I)
        if not match:
            return None
        power = " KMGTPE".index(match[2].upper()) if match[2] else 0
        return float(match[1]) * (1024 if match[3] else 1000) ** power

    @classmethod
    def _btrfs_usage(cls, raw):
        def block(kind):
            matches = re.findall(r"^" + kind + r",\s*([^:]+):\s*Size:\s*([\d.]+\s*[A-Za-z]+),\s*Used:\s*([\d.]+\s*[A-Za-z]+)", raw, re.I | re.M)
            if not matches:
                return None
            profiles = [{"profile": p.strip(), "size": cls._btrfs_parse_size(s), "used": cls._btrfs_parse_size(u)} for p, s, u in matches]
            if any(x["size"] is None or x["used"] is None for x in profiles):
                return None
            size = sum(x["size"] for x in profiles); used = sum(x["used"] for x in profiles)
            return {"size": size, "used": used, "size_h": f"{size / 1024**3:.2f}GiB", "used_h": f"{used / 1024**3:.2f}GiB", "pct": round(used / size * 100, 1) if size else 0, "profiles": profiles}
        data, metadata = block("Data"), block("Metadata")
        match = re.search(r"Device unallocated:\s*([\d.]+\s*[A-Za-z]+)", raw, re.I)
        unalloc = cls._btrfs_parse_size(match[1]) if match else None
        warnings = []
        health = "ok"
        if data is None or metadata is None or unalloc is None:
            health = "unknown"; warnings.append("部分用量字段无法读取或解析，健康状态未知")
        if unalloc is not None and unalloc < 5 * 1024**3:
            health = "advise" if health != "unknown" else health
            warnings.append("未分配空间较少；这不等于文件空间已满。balance 需要工作空间，建议先检查块内空闲、元数据及空块回收（usage=0）。")
        if metadata and metadata["pct"] >= 90:
            health = "urgent" if health != "unknown" else health
            warnings.append("元数据块使用率达到 90%，请先释放文件空间并检查工作空间，勿直接启动全量平衡。")
        return {"data": data, "metadata": metadata, "unalloc": unalloc, "unalloc_h": match[1] if match else "未知", "warnings": warnings, "health": health, "health_msg": "；".join(warnings), "raw": raw[:65536]}

    @tool_operation()
    async def get_btrfs_usage(self, mount):
        raw = await self._tool_run("LC_ALL=C btrfs filesystem usage " + q(mount))
        return {"ok": True, "mount": mount, **self._btrfs_usage(raw)}

    @tool_operation()
    async def get_btrfs_overview(self):
        volumes = []
        for dev, mount in await self._btrfs_volume_pairs():
            num = mount.removeprefix("/volume")
            entry = {"mount": mount, "device": dev, "num": num, "short": posixpath.basename(mount), "name": "存储空间 " + num, "health": "unknown"}
            try:
                usage = await self.get_btrfs_usage(mount)
                if not usage.get("ok"):
                    raise RuntimeError(usage.get("msg", "读取失败"))
                entry.update(usage)
                raw = await self._tool_run("df -h " + q(mount))
                parts = raw.splitlines()[-1].split()
                if len(parts) >= 5:
                    entry.update(size=parts[1], used=parts[2], avail=parts[3], use_pct=parts[4])
            except Exception as exc:
                entry.update(health="unknown", health_msg=str(exc))
            entry["balance"] = await self.btrfs_balance_status(mount)
            volumes.append(entry)
        return {"ok": True, "volumes": volumes}

    async def _balance_query(self, mount):
        res = await self._sudo_run("LC_ALL=C btrfs balance status " + q(mount))
        return self._balance_state(res.returncode, _without_home_warning(res.stdout) + "\n" + _without_home_warning(res.stderr))

    @tool_operation(mutating=True)
    async def btrfs_balance_start(self, mount, dusage, musage=False, full=False, device=""):
        if not re.fullmatch(r"/volume[0-9]+", mount or ""):
            raise ValueError("请选择有效存储卷挂载点")
        if type(dusage) is not int or not 0 <= dusage <= 100:
            raise ValueError("dusage 须为 0–100 的整数")
        state = await self.btrfs_balance_status(mount)
        if not state["ok"]:
            return state
        if state["state"] not in ("none", "done", "error", "cancelled"):
            return {"ok": False, "msg": "该卷已有 balance 任务，请等待或取消"}
        if not device or (device, mount) not in await self._btrfs_volume_pairs():
            return {"ok": False, "msg": "目标设备或挂载点已改变，请重新扫描"}
        task_id = uuid.uuid4().hex
        await self._tool_run("command -v setsid && command -v nohup")
        root = "/var/lib/ugreen-nssh-tools/balance-" + task_id
        await self._tool_run("install -d -m 700 " + q(root))
        args = "--full-balance" if full else f"-dusage={dusage}" + (f" -musage={dusage}" if musage else "")
        script = "LC_ALL=C btrfs balance start " + args + " " + q(mount) + "; rc=$?; printf '%s\\n' \"$rc\" > " + q(root + "/exit.tmp") + "; mv " + q(root + "/exit.tmp") + " " + q(root + "/exit")
        await self._tool_run("setsid nohup sh -c " + q(script) + " > " + q(root + "/log") + " 2>&1 < /dev/null &")
        self.balance_jobs[mount] = {"id": task_id, "root": root, "token": self.tool_token, "device": device}
        return {"ok": True, "task_id": task_id, "msg": "本轮 balance 已提交到 NAS 后台。渐进后续轮次需保持客户端和连接开启。", "log": root + "/log", "dusage": dusage}

    @tool_operation()
    async def btrfs_balance_status(self, mount):
        state = await self._balance_query(mount)
        job = self.balance_jobs.get(mount)
        if not state["ok"] or not job or job["token"] != self.tool_token:
            return state
        root = job["root"]
        code = (await self._tool_run("if test -f " + q(root + "/exit") + "; then cat " + q(root + "/exit") + "; else echo pending; fi")).strip()
        # An old exit file and a new balance on the same mount do not identify the same task.
        if state["state"] != "none":
            if code == "pending":
                state["task_id"] = job["id"]
                if job.get("cancelling"):
                    state["state"] = "cancelling"
            return state
        if code == "pending":
            if job.get("cancelling"):
                return {"ok": True, "state": "cancelling", "task_id": job["id"]}
            return {"ok": True, "state": "starting", "task_id": job["id"], "text": "等待本轮任务状态"}
        log = await self._tool_run("tail -c 2000 " + q(root + "/log"))
        m = re.search(r"Done, had to relocate (\d+) out of (\d+) chunks", log, re.I)
        if code == "0" and m:
            return {"ok": True, "state": "done", "task_id": job["id"], "relocated": int(m[1]), "chunks": int(m[2]), "text": log}
        if job.get("cancelling") and re.search(r"cancel(?:l?ed)?", log, re.I):
            return {"ok": True, "state": "cancelled", "task_id": job["id"], "text": log}
        return {"ok": True, "state": "error", "task_id": job["id"], "text": log or "任务退出状态：" + code}

    @tool_operation(mutating=True)
    async def btrfs_balance_cancel(self, mount, task_id=""):
        state = await self.btrfs_balance_status(mount)
        if not state["ok"]:
            return state
        job = self.balance_jobs.get(mount)
        if not task_id or state.get("task_id") != task_id or not job or job["id"] != task_id:
            return {"ok": False, "msg": "无法确认原任务身份，未执行取消。请重新查询进度。"}
        if state["state"] == "starting":
            return {**state, "ok": False, "msg": "任务尚在启动，未取消。请在进入运行状态后重新确认取消。"}
        if state["state"] not in ("running", "paused"):
            return {**state, "msg": "正在确认取消结果" if state["state"] == "cancelling" else "原任务已结束"}
        if (job.get("device"), mount) not in await self._btrfs_volume_pairs():
            return {"ok": False, "msg": "挂载设备已改变，未执行取消"}
        # Do not queue a cancellation for a future balance. Re-check the original
        # launcher's exit marker immediately before the mount-scoped command.
        await self._tool_run("test ! -f " + q(job["root"] + "/exit") + " && LC_ALL=C btrfs balance cancel " + q(mount))
        job["cancelling"] = True
        return {"ok": True, "state": "cancelling", "task_id": task_id, "msg": "取消请求已提交，正在确认最终状态"}

    @tool_operation()
    async def get_btrfs_balance_overview(self):
        volumes = []
        for _, mount in await self._btrfs_volume_pairs():
            state = await self.btrfs_balance_status(mount)
            volumes.append({"mount": mount, "num": mount.removeprefix("/volume"), **state})
        return {"ok": True, "volumes": volumes}

    @staticmethod
    def _parse_exports(text):
        """Parse live exportfs -v output, including continuation lines."""
        exports = []
        path = None
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            if line.startswith("/"):
                parts = line.split(None, 1)
                path = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), parts[0])
                line = parts[1] if len(parts) == 2 else ""
            if not line:
                continue
            match = re.fullmatch(r"([^\s()]+)\(([^()]*)\)", line)
            if not path or not match:
                raise RuntimeError("NFS 实际导出格式无法识别，未执行全局撤销")
            client = "*" if match[1] == "<world>" else match[1]
            exports.append({"path": path, "client": client, "options": match[2]})
        return exports

    @tool_operation(timeout=120)
    async def volume_occupants(self, mount):
        if mount and not re.fullmatch(r"/volume\d+", mount):
            raise ValueError("请选择 /volumeN 挂载点")
        raw = await self._tool_run("findmnt -J -o SOURCE,TARGET,MAJ:MIN")
        def flatten(items):
            rows = []
            for item in items:
                rows.append(item); rows.extend(flatten(item.get("children", [])))
            return rows
        rows = flatten(json.loads(raw).get("filesystems", []))
        mounts = sorted({r['target'] for r in rows if re.fullmatch(r'/volume\d+', r.get('target') or '')},
                        key=lambda path: int(path[7:]))
        if not mounts:
            raise RuntimeError("未发现已挂载的存储卷")
        if not mount:
            mount = mounts[0]
        if mount not in mounts:
            raise RuntimeError("目标卷已卸载，请重新选择存储卷")
        await self._tool_run("mountpoint -q " + q(mount))
        await self._tool_run("command -v fuser")
        target = next((r for r in rows if r.get("target") == mount), None)
        if not target or not target.get("maj:min"):
            raise RuntimeError("挂载设备身份未知")
        aliases = [r["target"] for r in rows if r.get("maj:min") == target["maj:min"]]
        nfs = {"exports": [], "entries": [], "active": False, "known": True}
        issues = []
        try:
            res = await self._sudo_run("if command -v exportfs >/dev/null; then LC_ALL=C exportfs -v; elif test -d /proc/fs/nfsd; then exit 2; fi")
            if res.returncode:
                raise RuntimeError("无法查询内核 NFS 导出")
            live = self._parse_exports(_without_home_warning(res.stdout))
            selected = [e for e in live if any(e["path"] == a or e["path"].startswith(a.rstrip("/") + "/") for a in aliases)]
            nfs.update(entries=selected, exports=sorted(set(e["path"] for e in selected)), active=bool(selected))
        except Exception as exc:
            nfs["known"] = False; issues.append(str(exc))
        res = await self._sudo_run("cd / && LC_ALL=C fuser -m " + q(mount))
        # fuser puts PID list on stdout and the mount label/access flags on stderr.
        # A startup warning may also be on stdout. Never interpret home path
        # digits as PIDs. Only the selected mount's access flags are harmless.
        stdout = _without_home_warning(res.stdout)
        stderr = _without_home_warning(res.stderr).strip()
        diagnostic = stderr and not re.fullmatch(re.escape(mount) + r":[\s.cefFrm]*", stderr)
        if res.returncode not in (0, 1) or (res.returncode == 1 and stdout.strip()) or not re.fullmatch(r"[\s0-9]*", stdout) or diagnostic:
            detail = stderr if diagnostic else f"fuser 退出码 {res.returncode}，进程列表未确认"
            raise RuntimeError("fuser 扫描失败：" + detail[-1000:])
        pids = sorted(set(stdout.split()), key=int)
        truncated = len(pids) > 4096
        if truncated:
            issues.append(f"发现 {len(pids)} 个 PID，超过单次 4096 上限；结果不完整，请缩小占用后重扫")
        procs = []
        for offset in range(0, min(len(pids), 4096), 128):
            batch = pids[offset:offset + 128]
            script = "for p in " + " ".join(batch) + "; do if test -d /proc/$p; then echo PID:$p; cat /proc/$p/comm; echo CGROUP; cat /proc/$p/cgroup; echo END; fi; done"
            block = await self._tool_run(script)
            for piece in block.split("PID:")[1:]:
                lines = piece.splitlines()
                if not lines or not lines[0].isdigit() or "CGROUP" not in lines or "END" not in lines:
                    issues.append("部分进程详情读取不完整"); continue
                cg_at = lines.index("CGROUP")
                if cg_at < 2 or not any(line.strip() for line in lines[cg_at + 1:lines.index("END")]):
                    issues.append("部分进程详情不可读，结果不完整"); continue
                procs.append({"pid": int(lines[0]), "comm": " ".join(lines[1:cg_at]), "cg": "\n".join(lines[cg_at + 1:lines.index("END")])})
        services, sessions, containers, loose = {}, {}, {}, []
        for proc in procs:
            cg = proc["cg"]
            # Both cgroup v1 controller lines and v2 unified hierarchy are read in full.
            ctr = re.search(r"/(?:docker-|docker/)([0-9a-f]{12,64})(?:\.scope|/|$)", cg, re.M)
            svc = re.search(r"/([^/\s]+\.service)(?:/|$)", cg, re.M)
            ses = re.search(r"/(session-[^/\s]+\.scope)(?:/|$)", cg, re.M)
            bucket, key = (containers, ctr[1]) if ctr else ((services, svc[1]) if svc else ((sessions, ses[1]) if ses else (None, None)))
            if bucket is None:
                loose.append({"pid": proc["pid"], "comm": proc["comm"]})
            else:
                bucket.setdefault(key, []).append(proc)
        def pack(bucket):
            return [{"unit": unit, "count": len(ps), "pids": [p["pid"] for p in ps], "comm": sorted(set(p["comm"] for p in ps))[:4]} for unit, ps in sorted(bucket.items())]
        data = {"ok": True, "mount": mount, "mounts": mounts, "device": target["maj:min"], "scan_id": uuid.uuid4().hex,
                "scanned_at": time.time(), "total": len(pids), "inspected": len(procs), "truncated": truncated,
                "complete": not issues, "issues": issues, "services": pack(services), "sessions": pack(sessions),
                "containers": pack(containers), "loose": loose, "nfs": nfs,
                "same_device_mounts": [{"mount": a, "device": target["source"]} for a in aliases if a != mount]}
        for service in data["services"]:
            reason = volume_service_protection(service["unit"])
            service.update(protected=bool(reason), protection_reason=reason)
        data["recovery"] = [r for r in await self.volume_recovery()
                            if r.get('mount') == mount and r.get('device') == data['device']]
        self.volume_scans[data["scan_id"]] = data
        self.volume_scans = {k: v for k, v in self.volume_scans.items() if time.time() - v["scanned_at"] < 600}
        return data

    async def volume_recovery(self):
        raw = await self._tool_run("if test -d /var/lib/ugreen-nssh-tools/recovery; then for f in /var/lib/ugreen-nssh-tools/recovery/*.json; do test ! -f \"$f\" || { cat \"$f\"; echo; }; done; fi")
        return [json.loads(line) for line in raw.splitlines() if line.strip()]

    async def _save_recovery(self, record):
        name = hashlib.sha256(record["unit"].encode()).hexdigest()
        path = "/var/lib/ugreen-nssh-tools/recovery/" + name + ".json"
        await self._tool_run("install -d -m 700 /var/lib/ugreen-nssh-tools/recovery && (umask 077; printf '%s\\n' " + q(json.dumps(record)) + " > " + q(path + ".tmp") + " && mv " + q(path + ".tmp") + " " + q(path) + ")")
        return path

    @tool_operation(mutating=True, timeout=180)
    async def volume_service_ctl(self, unit, action, mount="", scan_id=""):
        if action not in ("stop", "start"):
            raise ValueError("action 仅支持 stop / start")
        if unit != "nfs:exports" and not re.fullmatch(r"[A-Za-z0-9_@.:-]+\.(service|scope)", unit):
            raise ValueError("服务单元无效")
        reason = volume_service_protection(unit)
        if action == "stop" and reason:
            raise ValueError(f"{unit} 已保护（{reason}），禁止停用")
        if unit.endswith(".scope"):
            raise ValueError("登录会话仅展示，禁止批量操作")
        recovery = {r["unit"]: r for r in await self.volume_recovery()}
        if action == "start":
            record = recovery.get(unit)
            if not record:
                raise RuntimeError("没有该服务的停用记录，未执行启动")
            # Legacy records without identity may only be handled outside the batch API.
            if mount or scan_id or record.get('mount') or record.get('device'):
                scan = self.volume_scans.get(scan_id)
                if (not scan or not mount or scan['mount'] != mount or record.get('mount') != mount
                        or not record.get('device') or record['device'] != scan['device']
                        or time.time() - scan['scanned_at'] > 600
                        or record not in scan.get('recovery', [])):
                    raise RuntimeError('恢复记录或目标已改变，请重新扫描原存储卷')
                actual = (await self._tool_run('findmnt -n -o MAJ:MIN --mountpoint ' + q(mount))).strip()
                if actual != record['device']:
                    raise RuntimeError('挂载设备已变化，请重新扫描')
            if unit == "nfs:exports":
                for entry in record["entries"]:
                    await self._tool_run("exportfs -i -o " + q(entry["options"]) + " " + q(entry["client"] + ":" + entry["path"]))
            else:
                await self._tool_run("systemctl start " + q(unit))
                active = (await self._tool_run("systemctl show -p ActiveState --value " + q(unit))).strip()
                if active != "active":
                    raise RuntimeError("启动后服务尚未 active，已保留恢复记录")
            name = hashlib.sha256(unit.encode()).hexdigest()
            await self._tool_run("rm -- " + q("/var/lib/ugreen-nssh-tools/recovery/" + name + ".json"))
            return {"ok": True, "msg": "已恢复 " + unit}
        scan = self.volume_scans.get(scan_id)
        if not scan or scan["mount"] != mount or time.time() - scan["scanned_at"] > 600 or not scan["complete"]:
            raise RuntimeError("扫描已过期、目标改变或结果不完整，请重新扫描")
        actual = (await self._tool_run("findmnt -n -o MAJ:MIN --mountpoint " + q(mount))).strip()
        if actual != scan["device"]:
            raise RuntimeError("挂载设备已变化，请重新扫描")
        allowed = {x["unit"] for x in scan["services"]}
        if unit != "nfs:exports" and unit not in allowed:
            raise RuntimeError("该服务不属于此扫描结果")
        if unit in recovery:
            return {"ok": False, "msg": "已有未恢复记录，请先恢复或核对状态"}
        if unit.endswith(".service"):
            # An alias can hide a protected unit. Resolve its names before any
            # recovery record is written or a stop command is sent.
            identity = await self._tool_run("systemctl show -p Id -p Names -- " + q(unit))
            properties = dict(line.split("=", 1) for line in identity.splitlines() if "=" in line)
            canonical = properties.get("Id", "").strip()
            names = {canonical, *properties.get("Names", "").split()}
            if not canonical:
                raise RuntimeError("无法确认服务真实名称，未执行停用")
            for name in sorted(names):
                reason = volume_service_protection(name)
                if reason:
                    raise ValueError(f"{unit} 指向已保护服务 {name}（{reason}），禁止停用")
        record = {"unit": unit, "kind": "NFS" if unit == "nfs:exports" else "服务", "mount": mount, "device": actual, "stopped_at": time.time(), "status": "pending"}
        if unit == "nfs:exports":
            record["entries"] = scan["nfs"]["entries"]
            if not record["entries"]:
                raise RuntimeError("此卷没有已确认的 NFS 导出")
            # Persist the original client/options before the first export is removed.
            await self._save_recovery(record)
            for entry in record["entries"]:
                await self._tool_run("exportfs -u " + q(entry["client"] + ":" + entry["path"]))
        else:
            active = (await self._tool_run("systemctl show -p ActiveState --value " + q(unit))).strip()
            if active != "active":
                return {"ok": True, "changed": False, "msg": "该服务原本未运行，未加入恢复清单"}
            record["previous_state"] = active
            await self._save_recovery(record)
            await self._tool_run("systemctl stop " + q(unit))
            state = (await self._tool_run("systemctl show -p ActiveState --value " + q(unit))).strip()
            if state not in ("inactive", "failed"):
                raise RuntimeError("停用后状态未确认，保留恢复记录供检查")
        record["status"] = "stopped"
        await self._save_recovery(record)
        return {"ok": True, "changed": True, "msg": "已停用 " + unit, "recovery": record}

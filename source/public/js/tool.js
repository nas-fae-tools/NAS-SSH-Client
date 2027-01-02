// 工具面板：模块化入口（v1.54）
//   模块 1：自动打快照（LVM）  —— 原有功能，逻辑不变
//   模块 3：BTRFS 平衡（v1.79）—— 扫描 /volume* btrfs 卷 → fi us 解析 →
//          自定义/渐进 dusage 平衡（nohup 后台 + 每 5 分钟状态轮询）+ Metadata 可选
// 每个会话（sid）独立持有自己的模块选择与各模块视图状态，互不干扰。
const Tool = (() => {
  const body = document.getElementById("tool-body");
  const headTitle = document.getElementById("tool-title");
  const headSubtitle = document.getElementById("tool-subtitle");
  const headDetect = document.getElementById("tool-detect");
  const headBack = document.getElementById("tool-back");

  const SNAP_EMPTY = '<div class="tool-empty">点击「探测 LVM」获取远端卷组 / 逻辑卷信息，再选择目标创建快照。</div>';
  const BTRFS_EMPTY = '<div class="tool-empty">点击「扫描存储卷」列出 /volume* 下的 BTRFS 存储卷，点选卡片后平衡。</div>';
  const VOLSCAN_EMPTY = '<div class="tool-empty">尚未扫描存储卷</div>';
  const BTDU_EMPTY = '<div class="tool-empty" role="status">正在检测存储卷…</div>';
  const BTDU_ICONS = {
    wake: '<path d="M20 14a9 9 0 0 1-10-11 9 9 0 1 0 10 11Z"/><path d="M14 6h5l-5 5h5"/>',
    refresh: '<path d="M20 4v6h-6M4 20v-6h6"/><path d="M4.4 9a8.1 8.1 0 0 1 13.3-3L20 9M4 15l2.3 3a8.1 8.1 0 0 0 13.3-3"/>',
    drive: '<rect x="3" y="3" width="18" height="18" rx="3"/><path d="M3 14h18M7 18h.01M11 18h.01M8 7h8"/>',
    inject: '<path d="M12 15V3m-4 4 4-4 4 4M4 13v6a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-6"/>',
    copy: '<rect x="8" y="8" width="12" height="13" rx="2"/><path d="M16 8V5a2 2 0 0 0-2-2H5a2 2 0 0 0-2 2v9a2 2 0 0 0 2 2h3"/>',
    back: '<path d="M20 12H4m7-7-7 7 7 7"/>',
    down: '<path d="m6 9 6 6 6-6"/>',
    snapshot: '<rect x="3" y="3" width="14" height="14" rx="3"/><path d="M8 8h4M8 12h4M8 21h10a3 3 0 0 0 3-3V8"/>',
    balance: '<path d="M12 3v18M5 21h14M4 7h16M5 7l-3 7h6L5 7Zm14 0-3 7h6l-3-7Z"/>',
    recovery: '<path d="M4 8V4m0 4h4M4 8a9 9 0 1 1-1 8M12 7v5l3 2"/>',
    healthy: '<path d="m5 12 4 4L19 6"/>',
    progressive: '<path d="M3 20h18M5 16v-3m6 3V9m6 7V5m-3 2 3-3 3 3"/>',
    stop: '<rect x="5" y="5" width="14" height="14" rx="2"/>',
    warn: '<path d="M10.3 4a2 2 0 0 1 3.4 0l8.2 14a2 2 0 0 1-1.7 3H3.8a2 2 0 0 1-1.7-3Z"/><path d="M12 9v4m0 3h.01"/>',
    confirm: '<circle cx="12" cy="12" r="9"/><path d="M12 7v6m0 4h.01"/>',
    scan: '<circle cx="10.5" cy="10.5" r="6.5"/><path d="m16 16 5 5M8 10.5h5M10.5 8v5"/>',
  };
  const btduIcon = name => `<svg viewBox="0 0 24 24" aria-hidden="true">${BTDU_ICONS[name]}</svg>`;

  // sid -> {
  //   module: null | "snapshot" | "btrfs" | "volscan"  当前所在模块（null = 模块入口列表）
  //   snap:   { html, lvmCache }             快照模块状态
  //   btrfs:  { html, volCache, infoCache, lastResult, prog }  BTRFS 模块状态
  // }
  const stateBySid = new Map();
  let renderedSid = "", renderedModule = null, renderedState = null;
  const requests = new Map();
  const meta = s => window.__toolSessionInfo?.(s) || {};
  function toolToast(...args) {
    const toast = Status.toast(...args);
    if (toast) toast.dataset.toolSession = sid();
  }
  function leaveToolView() {
    document.querySelectorAll('#toasts [data-tool-session]').forEach(el => el.remove());
  }
  function deviceLabel(s) {
    const {username, host, port} = meta(s);
    if (!host) return s;
    const addr = host.includes(':') && !host.startsWith('[') ? `[${host}]` : host;
    return (username ? username + '@' : '') + addr + (port && Number(port) !== 22 ? ':' + port : '');
  }
  // One transport contract, bounded waits, and business failures preserved.
  async function fetch(url, options = {}) {
    const u = new URL(url, location.href), s = u.searchParams.get("sid");
    const state = stateBySid.get(s), token = state?.token || meta(s).toolToken || "";
    // Include the generation in read keys too: a new probe must not reuse an
    // in-flight request started before reconnecting.
    if (!u.searchParams.has("token")) u.searchParams.set("token", token);
    const href = u.toString();
    // Only coalesce wake probes within the same view. Opening a report retires
    // the previous probe, even when its response is still in flight.
    const key = u.pathname === '/api/wake/info' ? `${href}#view=${state?.wake?.view}` :
      u.pathname === '/api/lvm/usage' ? `${href}#view=${state?.snap?.cowView}` : href;
    if (!options.method && requests.has(key)) return requests.get(key);
    const run = (async () => {
      const ctrl = new AbortController();
      const timer = setTimeout(() => ctrl.abort(), options.method === "POST" ? 190000 : 125000);
      try {
        const r = await window.fetch(href, {...options, signal: ctrl.signal});
        const j = await r.json();
        if (stateBySid.get(s) !== state || (meta(s).toolToken || "") !== token) throw new Error("连接已改变，请重新探测");
        j.ok = j.ok !== false && j.data?.ok !== false && r.ok;
        j.message = j.data?.msg || j.message;
        return {json: async () => j};
      } catch(e) {
        if (e.name === "AbortError") throw new Error("请求超时，远端状态待确认，请重新探测后操作");
        throw e;
      } finally { clearTimeout(timer); }
    })();
    if (!options.method) requests.set(key, run);
    try { return await run; } finally { if (requests.get(key) === run) requests.delete(key); }
  }
  function taskContext(module, target, operation) {
    const s = sid(), st = ensureState(s), slot = module === "snapshot" ? st.snap : st[module];
    if (slot.busy) return null;
    const token = st.token;
    const valid = () => stateBySid.get(s) === st && (meta(s).toolToken || "") === token;
    const visible = () => valid() && sid() === s && st.module === module && (module !== "btrfs" || st.btrfs.sel === target);
    slot.busy = true;
    slot.task = {id: crypto.randomUUID(), device: deviceLabel(s), target, operation, started: Date.now(), status: "执行中"};
    const ctx = {s, st, slot, token, valid, visible,
      url: path => path + "?sid=" + encodeURIComponent(s) + "&token=" + encodeURIComponent(token),
      ui(fn) { if (visible()) { fn(); persist(); } },
      result(obj) { if (!valid() || (module === "btrfs" && slot.sel !== target)) return; slot.lastResult = obj; if (obj.task) slot.task.backend = obj.task; if (module === "btdu" && !visible()) slot.renderCached = true; this.ui(() => module === "snapshot" ? showResult(obj) : module === "btrfs" ? btrfsShowResult(obj) : module === "btdu" ? renderBtdu(slot.cache) : showVolResult(`<div class="result-msg ${obj.ok ? "ok" : "err"}">${escapeHtml(obj.msg)}</div>`)); },
      finish() { slot.busy = false; slot.task.status = slot.lastResult?.ok === false ? "失败／待核实" : "已结束"; this.ui(() => { if (module === "btdu") renderBtdu(slot.cache); else { paintTask(); rebind(); } }); }
    };
    paintTask(); return ctx;
  }
  function paintTask() {
    document.getElementById("tool-task")?.remove();
    const st = stateBySid.get(sid()); if (!st?.module) return;
    const slot = slotOf(st), t = slot.task;
    const locked = slot.busy || (st.module === "snapshot" && slot.probing);
    headDetect.disabled = !!slot.busy;
    if (st.module === 'btrfs') syncBalanceActions(slot);
    if (t && st.module !== "btdu" && st.module !== "btrfs") {
      const box = document.createElement("div");
      box.id = "tool-task";
      box.setAttribute('role', 'status');
      box.textContent = [t.operation, t.target, t.status].filter(Boolean).join(' · ');
      box.title = `${t.device} · ${new Date(t.started).toLocaleTimeString()}`;
      // Keep a running task prominent. Completed operations belong to the session's log.
      const log = body.querySelector('.tool-log-wrap');
      if (!slot.busy && log) log.querySelector('summary').after(box);
      else body.prepend(box);
    }
    body.querySelectorAll('#snap-create,#snap-size,#snap-img,#snap-vg,#snap-lv,[data-action^="snap-"],#volscan-stopall,#volscan-startlast,#volscan-mount,#btdu-install,#btdu-mount,#btdu-copy').forEach(b => {
      if (locked) { if (!b.disabled) b.dataset.taskDisabled = "1"; b.disabled = true; }
      else if (b.dataset.taskDisabled) { b.disabled = false; delete b.dataset.taskDisabled; }
    });
  }
  function saveForm(slot) {
    slot.form = Object.fromEntries([...body.querySelectorAll("input[id],select[id]")].map(el => [el.id,{value:el.value,checked:el.checked}]));
  }
  function restoreForm(slot) {
    for (const [id,value] of Object.entries(slot.form || {})) {
      const el=body.querySelector(`#${CSS.escape(id)}`); if(el){el.value=value.value; if(el.type==="checkbox")el.checked=value.checked;}
    }
  }
  body.addEventListener("input", () => persist());
  body.addEventListener("change", () => persist());

  function sid() {
    return window.__currentSid || "";
  }

  function ensureState(s) {
      if (stateBySid.has(s) && stateBySid.get(s).token !== (meta(s).toolToken || "")) drop(s);
      if (!stateBySid.has(s)) {
      stateBySid.set(s, {
        module: null, token: meta(s).toolToken || "",
        snap: { html: SNAP_EMPTY, lvmCache: null },
        btrfs: { html: BTRFS_EMPTY, volCache: null, infoCache: null, lastResult: null, prog: null, overviewCache: null, sel: null, drafts: new Map(), stale: new Map(), lastSeen: new Map(), jobs: {}, readNo: 0, progressNo: new Map() },
        recovery: {html:"", checked:{}, openDetails:new Set(), unmountErrors:new Map(), pollErrors:new Map()},
        volscan: { html: VOLSCAN_EMPTY, cache: null },
        wake: { html: "", data: null, busy: "", notice: "", timer: null, view: 0 },
        btdu: { html: BTDU_EMPTY, cache: null },
      });
    }
    return stateBySid.get(s);
  }

  function slotOf(st) {
    if (st.module === "recovery") return st.recovery;
    if (st.module === "btrfs") return st.btrfs;
    if (st.module === "volscan") return st.volscan;
    if (st.module === "wake") return st.wake;
    if (st.module === "btdu") return st.btdu;
    return st.snap;
  }

  // 切换会话时调用：恢复该会话之前保留的模块与视图（不销毁、不清理）
  function show(s) {
    if (renderedSid !== s) { leaveToolView(); stopCow(renderedState); retireConfirmation(); leaveWake(renderedState); disarm(); btrfsStopOverviewPoller(renderedSid); }
    persist();
    const st = ensureState(s);
    renderCurrent(s);
    if (st.needsProbe && meta(s).status === 'connected') {
      st.needsProbe = false;
      detect();
    }
  }

  function pause(s) {
    const previous = stateBySid.get(s), module = previous?.module;
    drop(s);
    const st = ensureState(s);
    st.module = module || null;
    // A reconnect may restore this session's own selection, but the new probe
    // must confirm the mount before any command can be copied or executed.
    st.btdu.mount = previous?.btdu.mount || '';
    st.needsProbe = !!module;
    return st;
  }

  function onReconnect(s) {
    const st = pause(s);
    if (sid() === s) {
      renderCurrent(s);
      if (st.needsProbe) { st.needsProbe = false; detect(); }
    }
  }

  function renderCurrent(s) {
    cancelToolDrag?.();
    const st = ensureState(s);
    disarm();
    if (!st.module || meta(s).lightMode) {
      renderModuleList(s);
    } else {
      renderedSid = s; renderedState = st;
      const slot = slotOf(st);
      renderedModule = st.module;
      if (st.module === "wake") {
        paintWake(s,st);
        if (meta(s).status==='connected' && !st.needsProbe) wakeAction('info');
      } else if (st.module === "recovery") {
        paintRecovery(slot); recoveryRequest(s);
      } else if (slot.pendingProbe) {
        paintProbe(st.module, slot);
        persist();
      } else if (slot.renderCached) {
        slot.renderCached = false;
        if (st.module === "snapshot") renderForm(slot.lvmCache);
        else if (st.module === "btrfs") renderBtrfs(slot.volCache, true);
        else if (st.module === "btdu") renderBtdu(slot.cache);
        else {
          renderVolScan(slot.cache);
          if (slot.summary) logLine(slot.summary, slot.lastResult?.ok === false ? 'err' : 'ok');
        }
        persist();
      } else {
        body.innerHTML = slot.html;
        restoreForm(slot);
        rebind(); // 恢复 DOM 后重新绑定事件
      }
    }
    if (st.module) {
      const slot=slotOf(st);
      if (st.module === "snapshot" && !slot.busy && !st.needsProbe && !slot.probing &&
          meta(s).status === "connected") checkSnapshotSpace(s, st);
      if(slot.lastResult && st.module==="snapshot")showResult(slot.lastResult);
      if (st.module === "btrfs" && slot.overviewCache && body.querySelector("#btrfs-progress")) {
        renderBtrfsOverview();
        btrfsShowResult(slot.lastResult);
        btrfsStartOverviewPoller(s);
      }
      paintTask();
    }
    updateHead(s);
    if (st.module === 'snapshot') watchCow(true);
  }

  // 会话被停止/移除时清理（可选，避免内存无限增长）
  function drop(s) {
    stopCow(stateBySid.get(s));
    stateBySid.get(s)?.wake.exportJob?.controller?.abort();
    leaveWake(stateBySid.get(s));
    clearTimeout(stateBySid.get(s)?.recovery?.timer);
    btrfsStopPoller(s); // v1.79：同时清理 BTRFS balance 轮询器
    btrfsStopOverviewPoller(s); // v1.81：清理总览轮询器
    stateBySid.delete(s);
    for (const key of bannerByKey.keys()) if (key.startsWith(s + '|')) bannerByKey.delete(key);
    if (renderedSid === s) {
      leaveToolView(); disarm();
      cancelToolDrag?.();
      renderedSid = ''; renderedModule = null; renderedState = null;
      body.replaceChildren();
      headTitle.textContent = '工具列表'; headSubtitle.textContent = '未选择已连接的会话';
      headBack.hidden = headDetect.hidden = true;
      body.parentElement.dataset.tool = 'list';
      body.parentElement.classList.remove('rc-view', 'btdu-view');
    }
  }

  function escapeHtml(s) {
    return (s || "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  }

  function logPanel(lines = '', expanded = true) {
    return `<details class="tool-log-wrap"${expanded ? ' open' : ''}><summary>操作日志</summary>
      <div class="tool-log-box" id="tool-log" role="log" aria-label="操作日志">${lines}</div></details>`;
  }

  function volumeField(id, options, { note = '', disabled = false } = {}) {
    return `<div class="tool-card tool-row volume-field"><label for="${id}">${btduIcon('drive')}存储卷</label>
      <select id="${id}"${disabled ? ' disabled' : ''}${note ? ` aria-describedby="${id}-note"` : ''}>${options}</select>
      ${note ? `<small id="${id}-note">${escapeHtml(note)}</small>` : ''}</div>`;
  }

  function logLine(msg, cls) {
    // v1.83：模块视图内存在日志代码块时写进块内（可滚动），否则回落到面板主体
    const target = document.getElementById("tool-log") || body;
    const div = document.createElement("div");
    div.className = "tool-line" + (cls ? " " + cls : "");
    div.textContent = msg;
    // v1.82：仅当用户本就停留在底部附近时才跟随滚动，
    // 避免点「扫描存储卷」后视图被强行拉到最下面
    const nearBottom = target.scrollHeight - target.scrollTop - target.clientHeight < 48;
    target.appendChild(div);
    if (nearBottom) target.scrollTop = target.scrollHeight;
  }

  // ---------- v1.74 断连提示条 ----------
  // 探测失败（连接断开/密码失效）时置顶提示，并恢复该会话该模块最后一次成功
  // 的数据视图——旧数据不再被失败日志冲掉。提示按 sid+模块 独立记录。
  const bannerByKey = new Map(); // "sid|module" -> 提示文案
  function bannerKey() {
    const s = sid();
    return s + "|" + (s ? ensureState(s).module || "" : "");
  }
  function paintBanner() {
    const old = document.getElementById("tool-disconnect-banner");
    if (old) old.remove();
    const msg = bannerByKey.get(bannerKey());
    if (!msg) return;
    const div = document.createElement("div");
    div.id = "tool-disconnect-banner";
    div.className = "disconnect-banner";
    div.textContent = msg;
    body.insertBefore(div, body.firstChild);
  }
  function setBanner(msg) {
    bannerByKey.set(bannerKey(), msg);
    paintBanner();
  }
  function clearBanner() {
    bannerByKey.delete(bannerKey());
    paintBanner();
  }

  function isCacheRelated(name, origin) {
    const cacheTokens = ["lvmcache", "_cvol", "-cdata", "-cmeta", "corig", "bcache", "bmeta"];
    const n = (name || "").toLowerCase();
    const o = (origin || "").toLowerCase();
    return cacheTokens.some((t) => n.includes(t) || o.includes(t));
  }

  function clearLog() {
    // v1.83：模块视图内有日志代码块时只清块内容，不再清空整个面板
    const box = document.getElementById("tool-log");
    if (box) { box.innerHTML = ""; return; }
    body.innerHTML = "";
  }

  // 渲染后把当前 html 缓存进当前 sid 当前模块的状态
  function persist() {
    const st=stateBySid.get(renderedSid);
    if(!st || st !== renderedState || !renderedModule || renderedModule==="wake" || renderedModule==="recovery")return;
    const slot=renderedModule==="snapshot"?st.snap:st[renderedModule];
    if (renderedModule === 'btrfs' && body.querySelector('#btrfs-health')) {
      rememberDraft(slot);
      slot.renderCached = true; // Never serialize confirmation buttons or event state.
      slot.logs = document.getElementById('tool-log')?.innerHTML || '';
      return;
    }
    saveForm(slot);
    const clone = body.cloneNode(true);
    clone.querySelector('#volscan-stopall-banner')?.remove();
    clone.querySelector('#snap-confirm')?.parentElement?.remove();
    slot.html=clone.innerHTML.replace(/ data-bound="1"/g, "");
  }

  function updateHead(s) {
    const st = ensureState(s);
    const module = {
      recovery: {title: "Bcache 脏数据恢复", action: "扫描"},
      snapshot: {title: "LVM 快照", action: st.snap.lvmCache ? "重新探测" : "探测 LVM"},
      btrfs: {title: "BTRFS 平衡", action: st.btrfs.overviewCache ? "重新扫描" : "扫描存储卷"},
      volscan: {title: "卷占用扫描", action: st.volscan.cache ? "重新扫描" : "扫描"},
      wake: {title: "休眠监测"},
      btdu: {title: "BTRFS 使用分析"},
    }[st.module];
    const root = body.parentElement;
    root.dataset.tool = st.module || 'list';
    root.classList.toggle('rc-view', st.module === 'recovery');
    root.classList.toggle('btdu-view', st.module === 'btdu');
    headTitle.textContent = module ? module.title : '工具列表';
    const info = meta(s);
    headSubtitle.textContent = module ? [info.name !== info.host && info.name, deviceLabel(s)].filter(Boolean).join(' · ') : '拖动左侧手柄排序，所有会话同步';
    headDetect.hidden = !module?.action;
    headDetect.disabled = !!(st.module && slotOf(st).busy);
    if (module?.action) {
      const icon = module.action.startsWith('重新') || st.module === 'recovery' ? 'refresh' : 'scan';
      headDetect.innerHTML = btduIcon(icon) + `<span>${module.action}</span>`;
      headDetect.setAttribute('aria-label', st.module === 'recovery' ? '扫描缓存卷' : module.action);
    }
    if (headBack) {
      headBack.hidden = !module;
      headBack.innerHTML = btduIcon('back') + '<span>返回工具列表</span>';
    }
  }

  // 全局偏好只保存入口 ID。工具选择、表单和任务仍然由 stateBySid 管理。
  const modules = {
    snapshot: ['snapshot', '自动打快照（LVM）', '创建、还原和删除快照', '为目标逻辑卷创建快照镜像，清理前核对资源归属'],
    btrfs: ['balance', 'BTRFS 平衡', '回收已分配的空闲空间', '回收 Data/Metadata 分配虚高容量，渐进步进需保持连接'],
    recovery: ['recovery', 'Bcache 脏数据恢复', '回写缓存、查看数据与卸载'],
    volscan: ['scan', '卷占用扫描', '查找占用卷的进程和服务', '通过 fuser 和 /proc 扫描占用，支持停用和启动服务'],
    btdu: ['drive', 'BTRFS 使用分析（btdu）', '分析文件和目录占用', '自动识别 x86 / ARM，注入分析工具并复制运行命令'],
    wake: ['wake', '休眠监测', '追踪硬盘休眠与唤醒原因', '查看唤醒硬盘的服务、原因和用户'],
  };
  let toolOrder = Object.keys(modules), saveOrder, cancelToolDrag;
  function initOrder(saved, save) {
    const ids = Object.keys(modules);
    const known = Array.isArray(saved) ? saved.filter(id => ids.includes(id)) : [];
    toolOrder = [...new Set([...known, ...ids])];
    saveOrder = save;
  }

  function bindToolOrder(list, current) {
    function commit() {
      const next = Array.from(list.querySelectorAll('.tool-module-card'), card => card.dataset.module);
      if (!current() || next.every((id, i) => id === toolOrder[i])) return;
      toolOrder = next;
      saveOrder?.(next);
    }
    list.addEventListener('keydown', e => {
      const grip = e.target.closest('.tm-grip');
      if (!grip || !current() || cancelToolDrag || !['ArrowUp', 'ArrowDown'].includes(e.key)) return;
      e.preventDefault();
      const row = grip.parentElement, up = e.key === 'ArrowUp';
      const neighbor = up ? row.previousElementSibling : row.nextElementSibling;
      if (!neighbor) return;
      list.insertBefore(row, up ? neighbor : neighbor.nextElementSibling);
      grip.focus({preventScroll: true});
      row.scrollIntoView({block: 'nearest'});
      commit();
    });
    list.addEventListener('pointerdown', e => {
      const grip = e.target.closest('.tm-grip');
      if (!grip || !current() || cancelToolDrag || !e.isPrimary || e.button !== 0) return;
      e.preventDefault();
      const row = grip.parentElement, originalNext = row.nextElementSibling;
      const id = e.pointerId, offset = e.clientY - row.getBoundingClientRect().top;
      const events = new AbortController(), options = {signal: events.signal};
      let y = e.clientY, dragging = false, frame = 0;
      // Capture on the stable list so moving a row cannot drop capture or open a tool.
      list.setPointerCapture(id);
      function position() {
        frame = 0;
        if (!current()) return finish(false);
        const viewport = body.getBoundingClientRect();
        const scroll = y < viewport.top + 24 ? -7 : y > viewport.bottom - 24 ? 7 : 0;
        if (scroll) {
          const before = body.scrollTop;
          body.scrollTop += scroll;
          if (body.scrollTop !== before) frame = requestAnimationFrame(position);
        }
        row.style.transform = '';
        const bounds = list.getBoundingClientRect(), height = row.getBoundingClientRect().height;
        const top = Math.max(bounds.top, Math.min(bounds.bottom - height, y - offset));
        const rows = Array.from(list.children);
        const target = rows.findIndex(el => {
          const rect = el.getBoundingClientRect();
          return top < rect.top + rect.height / 2;
        });
        const index = rows.indexOf(row);
        if (target !== index && target >= 0) list.insertBefore(row, rows[target + (target > index ? 1 : 0)] || null);
        row.style.transform = `translateY(${top - row.getBoundingClientRect().top}px)`;
      }
      function finish(accept) {
        events.abort();
        cancelAnimationFrame(frame);
        cancelToolDrag = null;
        if (list.hasPointerCapture(id)) list.releasePointerCapture(id);
        row.style.transform = '';
        row.classList.remove('tm-moving');
        if (accept && dragging && current()) commit();
        else if (row.nextElementSibling !== originalNext) list.insertBefore(row, originalNext);
      }
      cancelToolDrag = () => finish(false);
      list.addEventListener('pointermove', move => {
        if (move.pointerId !== id) return;
        y = move.clientY;
        if (!dragging && Math.abs(y - e.clientY) < 4) return;
        dragging = true;
        row.classList.add('tm-moving');
        if (!frame) frame = requestAnimationFrame(position);
      }, options);
      list.addEventListener('pointerup', up => {
        if (up.pointerId !== id) return;
        if (dragging && current()) {
          cancelAnimationFrame(frame);
          y = up.clientY;
          position();
        }
        finish(true);
      }, options);
      for (const type of ['pointercancel', 'lostpointercapture']) {
        list.addEventListener(type, ev => { if (ev.pointerId === id) finish(false); }, options);
      }
      window.addEventListener('blur', cancelToolDrag, options);
      window.addEventListener('keydown', key => {
        if (key.key === 'Escape') { key.preventDefault(); finish(false); }
      }, options);
    });
  }

  function renderModuleList(s) {
    leaveToolView();
    cancelToolDrag?.();
    leaveWake(renderedState);
    stopCow(renderedState);
    retireConfirmation(); disarm(); btrfsStopOverviewPoller(renderedSid);
    persist();
    renderedSid=s; renderedModule=null;
    const st = ensureState(s);
    renderedState=st;
    st.module = null;
    if (meta(s).lightMode) {
      st.needsProbe = false;
      body.innerHTML = '<div class="tool-foot-hint">轻量连接仅提供终端。</div>';
      updateHead(s);
      headSubtitle.textContent = '';
      return;
    }
    body.innerHTML = `<div class="tool-modules">${toolOrder.map(id => {
      const [icon, name, desc, detail = desc] = modules[id];
      const slot = id==='snapshot'?st.snap:st[id];
      const hint = slot.busy ? '执行中' : id==='wake' && slot.data?.running ? '监测中' :
        id==='btrfs' && slot.overviewCache?.volumes.some(v=>slot.stale.has(v.mount)) ? '待核对' :
        id==='btrfs' && slot.overviewCache?.volumes.some(v=>['starting','running','cancelling'].includes(v.balance?.state)) ? '运行中' :
        id==='recovery' && slot.jobs?.some(j=>j.stage==='flushing') ? '回写中' : '';
      return `<div class="tool-module-row">
        <button type="button" class="tm-grip" title="拖动排序，也可使用 ↑ ↓ 键" aria-label="调整${name}顺序，按上下方向键移动">
          <svg viewBox="0 0 16 20" aria-hidden="true"><path d="M5 4h0m6 0h0M5 10h0m6 0h0M5 16h0m6 0h0"/></svg>
        </button>
        <button type="button" class="tool-module-card" data-module="${id}" title="${detail}">
          <span class="tm-icon">${btduIcon(icon)}</span>
          <span class="tm-info"><span class="tm-name">${name}</span>${hint?`<span class="tm-state">${hint}</span>`:""}</span>
          <span class="tm-arrow" aria-hidden="true">›</span>
        </button>
      </div>`;
    }).join('')}</div>`;
    updateHead(s);
    const list = body.querySelector('.tool-modules');
    const current = () => list.isConnected && !body.parentElement.hidden && sid() === s &&
      renderedState === st && stateBySid.get(s) === st && !st.module && st.token === (meta(s).toolToken || '');
    bindToolOrder(list, current);
    list.addEventListener('click', e => {
      const card = e.target.closest('.tool-module-card');
      if (!card || !current() || cancelToolDrag) return;
      st.module = card.dataset.module;
      renderCurrent(s);
      if (st.module === 'btdu') btduDetect();
      persist();
    });
  }

  // ---------- 统一探测入口（头部按钮） ----------
  async function detect() {
    const st = ensureState(sid());
    if (st.module === "recovery") return recoveryRequest(sid());
    if (st.module === "btrfs") return btrfsDetect();
    if (st.module === "volscan") return volscanDetect();
    if (st.module === "wake") return wakeAction("info");
    if (st.module === "btdu") return btduDetect();
    return snapshotDetect();
  }

  // 探测结果属于发起它的会话和模块。后台完成时只缓存，重新进入时再绘制。
  // 同一模块重复探测只接受最后一次结果，已移除的会话不再恢复状态。
  function beginProbe(s, module) {
    const st = ensureState(s);
    const slot = module === "snapshot" ? st.snap : st[module];
    const sequence = slot.probeSequence = (slot.probeSequence || 0) + 1;
    slot.probing = true;
    const finish = (error, data) => {
      if (stateBySid.get(s) !== st || slot.probeSequence !== sequence || st.token !== (meta(s).toolToken || '')) return false;
      slot.probing = false;
      slot.renderCached = false;
      // Whichever view is active at completion, consume exactly the same result once.
      // Never fall back to a previous successful scan after a failed background probe.
      slot.pendingProbe = {error};
      if (module === 'btrfs') slot.scanFailed = !!error;
      if (module === 'btdu') { slot.cache = data || null; slot.lastResult = null; }
      if (!error) {
        if (slot.lastResult?.probeError) slot.lastResult = null;
        if (module === 'snapshot') {
          slot.lvmCache = data; slot.cowTime = new Date().toLocaleTimeString();
        } else if (module === 'volscan') {
          slot.cache = data; slot.summary = ''; slot.task = null; slot.lastResult = null;
        } else if (module === 'btrfs') slot.volCache = data;
      }
      if (sid() !== s || st.module !== module) return false;
      paintProbe(module, slot);
      return true;
    };
    return {apply: data => finish('', data), fail: e => finish(e.message || String(e))};
  }

  function paintProbe(module, slot) {
    const {error} = slot.pendingProbe;
    delete slot.pendingProbe;
    if (module === 'btdu') {
      if (error) body.innerHTML = '<div class="result-msg err" role="status">检测失败：' + escapeHtml(error) + '。请返回工具列表后重新打开。</div>';
      else renderBtdu(slot.cache);
    } else if (module === 'volscan') {
      if (error) {
        body.innerHTML = slot.html;
        restoreForm(slot); bindVolScanButtons();
        showVolResult(`<div class="result-msg err">扫描失败：${escapeHtml(error)}</div>`);
        logLine('扫描失败：' + error, 'err');
      } else {
        renderVolScan(slot.cache);
        logLine(slot.cache.total ? `扫描完成：${slot.cache.total} 个占用进程。` : '扫描完成：未发现用户态占用；仍需核对 NFS、子挂载及内核引用后卸载。', 'ok');
      }
    } else if (error) {
      const snapshot = module === 'snapshot', cached = snapshot ? slot.lvmCache : slot.volCache;
      const result = {ok:false, probeError:true, msg:(snapshot ? '探测失败：' : '扫描失败：') + error};
      if (cached) {
        if (snapshot) { slot.lastResult = result; renderForm(cached); showResult(result); }
        else { renderBtrfs(cached); btrfsShowResult(result); }
        setBanner('⚠ 连接异常：以下为最后一次数据，请重新连接会话');
      } else {
        body.replaceChildren();
        setBanner('⚠ 连接异常：无法获取数据，请重新连接会话');
        logLine(result.msg, 'err');
      }
    } else if (module === 'snapshot') {
      renderForm(slot.lvmCache);
      updateHead(sid());
      logLine('探测完成。', 'ok');
    } else {
      renderBtrfs(slot.volCache);
      const count = slot.volCache.volumes?.length || 0;
      logLine(count ? `扫描完成，发现 ${count} 个 BTRFS 存储卷。`
        : '扫描完成：/volume* 下未发现 BTRFS 文件系统。', count ? 'ok' : 'warn');
    }
  }

  // =====================================================================
  // 模块 1：自动打快照（LVM）—— 原有逻辑，原样保留
  // =====================================================================
  const GiB = 1024 ** 3;
  const defaultSnapshotSize = '10G';
  function snapshotWarning(d, size = defaultSnapshotSize) {
    if (!Number.isFinite(d.overlay_limit_bytes)) return "无法读取 /overlay 可用空间，请重新探测或更换镜像路径。";
    if (Math.ceil(parseFloat(size) * GiB) <= d.overlay_limit_bytes) return '';
    return `系统盘空间不足，/overlay 剩余 ${d.overlay_free}，无法创建 ${size} 快照。` +
      '请将镜像保存到其他独立存储空间（如 /volume2）。镜像元数据和系统各需预留 1 GiB。';
  }

  // Refresh free space independently of LVM discovery, including on return to
  // a cached form. The DOM node belongs to exactly one view and connection.
  async function checkSnapshotSpace(s, st) {
    const slot = st.snap, sequence = slot.probeSequence;
    const form = body.querySelector("#snap-img");
    let marker = form || body.querySelector("#snap-entry-space");
    if (!marker) {
      marker = document.createElement("div");
      marker.id = "snap-entry-space";
      marker.className = "tool-hint warn";
      marker.hidden = true;
      marker.setAttribute("role", "status");
      body.prepend(marker);
    }
    let space = {overlay_free: "未知", overlay_limit_bytes: null};
    if (form) {
      Object.assign(slot.lvmCache, space);
      body.querySelector('#snap-free').textContent = '正在核验…';
      form.dispatchEvent(new Event('spacechange'));
    }
    try {
      const j = await (await fetch("/api/lvm/space?sid=" + encodeURIComponent(s))).json();
      if (j.ok && Number.isFinite(j.data?.overlay_limit_bytes)) {
        space = {overlay_free: j.data.overlay_free, overlay_limit_bytes: j.data.overlay_limit_bytes};
      }
    } catch (_) { /* Unknown space must not enable creation on the system disk. */ }
    if (!marker.isConnected || stateBySid.get(s) !== st || sid() !== s || st.token !== (meta(s).toolToken || "") ||
        st.module !== "snapshot" || slot.busy || slot.probeSequence !== sequence) return;
    if (form) {
      Object.assign(slot.lvmCache, space);
      body.querySelector("#snap-free").textContent = space.overlay_free;
      form.dispatchEvent(new Event("spacechange"));
    } else {
      marker.textContent = snapshotWarning(space);
      marker.hidden = !marker.textContent;
    }
    persist();
  }

  async function snapshotDetect() {
    const s = sid();
    if (!s) {
      clearLog();
      logLine("请先在左侧选择一个已连接的会话。", "err");
      persist();
      return;
    }
    if (ensureState(s).snap.busy) return;
    stopCow(renderedState);
    body.querySelector("#snap-confirm")?.parentElement?.remove();
    const probe = beginProbe(s, "snapshot");
    paintTask();
    clearLog();
    clearBanner(); // v1.74：新一轮探测开始，先撤掉旧提示
    logLine("正在探测远端 LVM 拓扑（vgs / lvs / losetup）…", "info");
    persist();
    try {
      const r = await fetch("/api/lvm/info?sid=" + encodeURIComponent(s));
      const j = await r.json();
      if (!j.ok) throw new Error(j.message || "探测失败");
      if (!probe.apply(j.data || {})) return;
    } catch (e) {
      if (!probe.fail(e)) return;
    }
    persist();
    watchCow();
  }

  function renderForm(d) {
    if (!d.ok) {
      clearLog();
      logLine("探测失败：" + (d.msg || "未知错误"), "err");
      return;
    }
    const rawVgs = (d.vgs || []).filter((v) => (v.lvs || []).length > 0);
    // 找出所有「缓存池 VG」名字（如 ug_xxx_pool4_bcache），其下全是缓存元件
    const cachePoolNames = new Set(
      (d.vgs || []).filter((v) => isCacheRelated(v.name, "")).map((v) => v.name)
    );
    // 过滤规则：
    // 1) 本身是缓存池 VG → 直接过滤掉
    // 2) 普通 VG 若存在同名「真身」对应的缓存池（本VG名 + "_bcache" 命中）→ 也过滤掉
    //    例如 ug_1063BC_1787543172_pool4 对应缓存池 ug_1063BC_1787543172_pool4_bcache
    const hiddenVgs = [];
    const vgs = rawVgs.filter((v) => {
      if (isCacheRelated(v.name, "")) {
        hiddenVgs.push(v.name);
        return false;
      }
      const baseName = v.name;
      if (cachePoolNames.has(baseName + "_bcache") || cachePoolNames.has(baseName + "_lvmcache")) {
        hiddenVgs.push(v.name);
        return false;
      }
      return true;
    });
    const rawSnaps = d.snaps || [];
    const snaps = rawSnaps.filter((s) => !isCacheRelated(s.name, s.origin));
    const freeLoops = d.free_loops || [];
    const overlayFree = d.overlay_free || "未知";

    let vgOpts = '<option value="">选择卷组</option>';
    vgs.forEach((v) => {
      vgOpts += `<option value="${escapeHtml(v.name)}">${escapeHtml(v.name)}（空闲 ${escapeHtml(v.free)}）</option>`;
    });

    const snapRows = renderSnapList(snaps);

    // 联动：选 VG 后填充 LV
    const html = `
      <div class="tool-form tool-card snapshot-form">
        <div class="lv-pair"><div class="tool-row">
          <label for="snap-vg">卷组 (VG)</label>
          <select id="snap-vg">${vgOpts}</select>
        </div>
        <div class="tool-row">
          <label for="snap-lv">逻辑卷 (LV)</label>
          <select id="snap-lv"><option value="">先选择卷组</option></select>
        </div>
        </div><div class="tool-hint warn" id="snap-vg-hint" style="display:none">请先选择VG卷组。</div>
        <div class="lv-space">
          <div class="tool-row"><label for="snap-size">快照大小</label>
            <input autocomplete="off" type="text" id="snap-size" value="${defaultSnapshotSize}" placeholder="如 10G" aria-describedby="snap-space-hint" /></div>
          <div class="tool-hint warn" id="snap-space-hint" role="status" hidden></div>
          <div class="lv-readout">/overlay 剩余 <b id="snap-free">${escapeHtml(overlayFree)}</b></div>
        </div>
        <div class="tool-row"><label for="snap-img">镜像路径</label><input autocomplete="off" type="text" id="snap-img" value="/overlay/snap.img" aria-describedby="snap-path-hint" /></div>
        <div class="lv-readout" id="snap-path-hint">填写独立 ext4/XFS 目录或完整 .img 路径。仅填目录时使用 snap.img；重名自动加序号，保留原文件。</div>
        <div class="lv-readout">可用 loop <span>${freeLoops.length ? freeLoops.map(escapeHtml).join('、') : '自动探测'}</span></div>
        <div class="tool-actions">
          <button class="btn btn-sm btn-primary" id="snap-create" disabled>创建快照</button>
        </div>
        <div class="tool-hint warn" id="snap-cache-hint" style="display:none">当前 LV 已启用缓存，请先卸载缓存后再创建快照。</div>
        <div class="tool-hint warn" id="snap-exist-hint" style="display:none">当前 LV 已存在快照，同一逻辑卷不可重复创建（如需重建请先删除旧快照）。</div>
      </div>
      <div class="tool-result" id="snap-result"></div>
      <div class="tool-snaps">
        <div class="tool-snaps-title">已有快照（${snaps.length}）</div>
        ${snaps.length ? `<div class="snap-usage-bar"><span id="snap-usage-status">COW · 每 5 秒刷新</span>
          <button type="button" id="snap-usage-refresh" class="btn btn-sm">刷新</button></div>` : ''}
        ${snapRows}
      </div>
      ${logPanel()}
      <div class="tool-foot-hint" id="tool-foot-hint"></div>
    `;
    body.innerHTML = html;

    const footHint = document.getElementById("tool-foot-hint");
    if (footHint) {
      if (hiddenVgs.length) {
        footHint.style.display = "block";
        footHint.innerHTML = "⚠️ 以下卷组因检测到缓存配置已被隐藏："
          + hiddenVgs.map((n) => `<code>${escapeHtml(n)}</code>`).join("、")
          + "。若某卷未出现在列表中，请检查对应卷组是否已配置缓存。";
      } else {
        footHint.style.display = "none";
      }
    }

    // The shared panel survives switches. Keep the filtered topology in this session only.
    ensureState(sid()).snap.topology = {vgs, snaps};
    rebind(); // 重新绑定创建按钮、快照操作按钮、VG 联动
  }

  function bindVgChange() {
    const vgSel = document.getElementById("snap-vg");
    const lvSel = document.getElementById("snap-lv");
    if (!vgSel || !lvSel || vgSel.dataset.bound) return;
    vgSel.dataset.bound = "1";
    const {vgs = [], snaps = []} = ensureState(sid()).snap.topology || {};
    const createBtn = document.getElementById("snap-create");
    const cacheHint = document.getElementById("snap-cache-hint");
    const size = document.getElementById("snap-size");
    const img = document.getElementById("snap-img");
    const hint = document.getElementById("snap-space-hint");
    const space = ensureState(sid()).snap.lvmCache || {};
    // v1.50: 已有快照的源 LV 集合（vg/origin），用于置灰不可选
    const snapOrigins = new Set(snaps.map(s => (s.vg || "") + "/" + (s.origin || ""))
      .filter(x => !x.endsWith("/")));

    function updateCreateState() {
      const selected = lvSel.selectedOptions[0];
      const hasCache = selected && selected.dataset.cache === "1";
      const hasSnap = selected && selected.dataset.hassnap === "1";
      const overlay = /^\/overlay(?:\/|$)/.test(img.value.trim());
      const validSize = /^\d+(?:\.\d+)?G$/i.test(size.value.trim()) && parseFloat(size.value) > 0;
      const warning = overlay && validSize ? snapshotWarning(space, size.value.trim()) : '';
      const exceeds = !!warning;
      hint.textContent = warning;
      hint.hidden = !hint.textContent;
      if (createBtn) createBtn.disabled = !lvSel.value || !selected?.dataset.uuid || hasCache || hasSnap || !validSize || !img.value.trim().startsWith("/") || exceeds;
      if (cacheHint) cacheHint.style.display = hasCache ? "block" : "none";
      const existHint = document.getElementById("snap-exist-hint");
      if (existHint) existHint.style.display = hasSnap ? "block" : "none";
    }

    vgSel.addEventListener("change", () => {
      // v2.14: 选了 VG 后撤掉「请先选择VG卷组」提示
      const vgHint = document.getElementById("snap-vg-hint");
      if (vgHint) vgHint.style.display = "none";
      const v = vgs.find((x) => x.name === vgSel.value);
      lvSel.innerHTML = '<option value="">选择逻辑卷</option>';
      if (v) {
        v.lvs.forEach((l) => {
          const o = document.createElement("option");
          o.value = l.name;
          const cache = isCacheRelated(l.name, l.origin);
          const hasSnap = snapOrigins.has(vgSel.value + "/" + l.name);
          o.dataset.uuid = l.lv_uuid || "";
          o.dataset.cache = cache ? "1" : "0";
          o.dataset.hassnap = hasSnap ? "1" : "0";
          o.textContent = `${l.name}（${l.size}）${cache ? " [缓存]" : ""}${hasSnap ? " [已有快照]" : ""}`;
          o.disabled = cache || hasSnap;
          lvSel.appendChild(o);
        });
      }
      updateCreateState();
    });

    lvSel.addEventListener("change", updateCreateState);
    size.addEventListener("input", updateCreateState);
    img.addEventListener("input", updateCreateState);
    img.addEventListener("spacechange", updateCreateState);
    updateCreateState();

    // v2.14: 未选 VG 直接点 LV 下拉 → LV 下方常驻黄色提示（不刷日志）；
    // 选择 VG 或重新探测 LVM（面板重绘）后提示消失
    lvSel.addEventListener("mousedown", () => {
      if (!vgSel.value) {
        const hint = document.getElementById("snap-vg-hint");
        if (hint) hint.style.display = "block";
      }
    });
  }

  function cowText(row) {
    const value = String(row.data_percent ?? '').trim();
    return 'COW ' + (/^\d+(?:\.\d+)?$/.test(value) && Number(value) <= 100 ? value + '%' : '—');
  }
  function snapBlock(row) {
    if (row.changed) return '快照已变化';
    if (!row.binding) return '归属待核实';
    if (row.invalid) return '已失效';
    if (Number(row.data_percent) >= 100) return 'COW 已满';
    if (row.origin_mounted !== false) return row.origin_mounted ? '已挂载' : '挂载状态未知';
    return '';
  }
  function stopCow(st) {
    if (!st) return;
    clearTimeout(st.snap.cowTimer);
    st.snap.cowView = (st.snap.cowView || 0) + 1;
  }
  function watchCow(immediate = false) {
    const s = sid(), st = stateBySid.get(s), slot = st?.snap;
    const marker = body.querySelector('#snap-usage-status'), refresh = body.querySelector('#snap-usage-refresh');
    if (!slot || !marker || !refresh || !slot.lvmCache?.snaps?.length || st.module !== 'snapshot') return;
    stopCow(st);
    const view = slot.cowView, cache = slot.lvmCache;
    const visible = () => st === stateBySid.get(s) && s === sid() && st.module === 'snapshot' &&
      st.token === (meta(s).toolToken || '') && meta(s).status === 'connected' &&
      slot.cowView === view && cache === slot.lvmCache && marker.isConnected && !document.hidden && !body.parentElement.hidden && !document.body.classList.contains('details-collapsed');
    if (!visible()) return;
    const schedule = () => { if (visible()) slot.cowTimer = setTimeout(readUsage, 5000); };
    async function readUsage() {
      if (!visible()) return;
      if (slot.busy || slot.probing) { schedule(); return; }
      clearTimeout(slot.cowTimer);
      refresh.disabled = true;
      try {
        const j = await (await fetch('/api/lvm/usage?sid=' + encodeURIComponent(s))).json();
        if (!visible() || slot.busy) return;
        if (!j.ok || !Array.isArray(j.data?.snaps)) throw Error(j.message || '读取失败');
        const byName = new Map(j.data.snaps.map(row => [row.vg + '/' + row.name, row]));
        const rows = cache.snaps.filter(row => !isCacheRelated(row.name, row.origin));
        const table = body.querySelectorAll('.tool-snap-table tbody tr');
        let changed = false, unknown = false;
        rows.forEach((row, i) => {
          const next = byName.get(row.vg + '/' + row.name), tr = table[i];
          if (!tr) return;
          if (!next || next.origin !== row.origin || (row.lv_uuid && row.lv_uuid !== next.lv_uuid)) {
            row.changed = true;
          } else if (!row.changed) {
            row.data_percent = next.data_percent;
            row.invalid = next.invalid;
          }
          if (row.changed) row.data_percent = null;
          changed ||= !!row.changed;
          const value = tr.querySelector('.snap-cow');
          value.textContent = cowText(row);
          unknown ||= value.textContent === 'COW —';
          const blocked = snapBlock(row);
          const restore = tr.querySelector('[data-action="snap-restore"]');
          restore.disabled = !!blocked;
          tr.querySelector('[data-action="snap-delete"]').disabled = !!row.changed || !row.binding;
          let badge = tr.querySelector('.tool-badge');
          if (blocked) {
            if (!badge) { badge = document.createElement('span'); badge.className = 'tool-badge warn'; tr.cells[1].firstElementChild.append(badge); }
            badge.textContent = blocked;
          } else badge?.remove();
          const confirm = body.querySelector('#snap-confirm');
          if (confirm && confirm.dataset.target === row.vg + '/' + row.name &&
              (row.changed || (confirm.dataset.kind === 'restore' && blocked))) confirm.parentElement.remove();
        });
        slot.cowTime = new Date().toLocaleTimeString();
        marker.textContent = changed ? '快照已变化，请重新探测' : unknown ? '部分 COW 未知 · ' + slot.cowTime : 'COW · ' + slot.cowTime + ' 更新';
        marker.classList.toggle('warn', changed || unknown);
        marker.title = '每 5 秒自动刷新';
      } catch (e) {
        if (!visible()) return;
        marker.classList.add('warn');
        marker.textContent = '刷新失败 · 保留' + (slot.cowTime || '上次') + '读数';
        marker.title = e.message;
      } finally {
        if (visible()) { refresh.disabled = false; schedule(); }
      }
    }
    refresh.disabled = false;
    refresh.onclick = readUsage;
    if (immediate) readUsage(); else schedule();
  }

  function renderSnapList(snaps) {
    if (!snaps.length) {
      return '<div class="tool-empty">暂无快照。选择 VG/LV 并点击「创建快照」可生成新快照。</div>';
    }
    let html = '<table class="tool-snap-table"><thead><tr><th>卷组</th><th>快照名</th><th>源 LV</th><th>大小</th><th>操作</th></tr></thead><tbody>';
    snaps.forEach((s) => {
      const blocked = snapBlock(s);
      const mountBadge = blocked ? `<span class="tool-badge warn">${blocked}</span>` : '';
      const restoreBtn = `<button class="btn btn-sm btn-warn" data-action="snap-restore" data-vg="${escapeHtml(s.vg)}" data-snap="${escapeHtml(s.name)}" ${blocked ? 'disabled' : ''}>还原</button>`;
      html += `<tr>
        <td data-label="卷组">${escapeHtml(s.vg)}</td>
        <td data-label="快照名"><span>${escapeHtml(s.name)}${mountBadge}</span>
          <small class="snap-image" title="${escapeHtml(s.ownership_error || s.image || '')}">${escapeHtml(s.image || (s.binding ? '无镜像记录' : '无法核实镜像'))}</small></td>
        <td data-label="源 LV">${escapeHtml(s.origin || "—")}</td>
        <td data-label="大小"><span>${escapeHtml(s.size)} <b class="snap-cow">${cowText(s)}</b></span></td>
        <td data-label="操作" class="tool-snap-actions">
          <div class="tool-actions-col">
            ${restoreBtn}
            <button class="btn btn-sm" data-action="snap-delete" data-vg="${escapeHtml(s.vg)}" data-snap="${escapeHtml(s.name)}" ${s.changed || !s.binding ? "disabled" : ""}>删除</button>
          </div>
        </td>
      </tr>`;
    });
    html += '</tbody></table>';
    return html;
  }

  function showResult(obj) {
    const el = document.getElementById("snap-result");
    if (!el) return;
    const steps = (obj.steps || []).map((s) => "• " + escapeHtml(s)).join("<br/>");
    const cls = obj.ok ? (obj.delayed_merge || obj.warning ? "warn" : "ok") : "err";
    el.innerHTML = `<div class="result-msg ${cls}">${escapeHtml(obj.msg || "")}</div>`
      + (steps ? `<div class="result-steps">${steps}</div>` : "");
  }

  async function refreshSnapshot(ctx) {
    if(!ctx.valid())return;
    const j=await (await fetch(ctx.url("/api/lvm/info"))).json();
    if(!j.ok)throw new Error(j.message || "刷新失败");
    if(!ctx.valid())return;
    ctx.slot.lvmCache=j.data;
    ctx.slot.cowTime = new Date().toLocaleTimeString();
    ctx.slot.renderCached=!ctx.visible();
    ctx.ui(()=>{renderForm(j.data); if(ctx.slot.lastResult)showResult(ctx.slot.lastResult);paintTask();});
  }
  function confirmSnapshot(kind, vg, snap) {
    const el=document.getElementById("snap-result"), s=sid(), st=ensureState(s);
    if(!el || st.snap.busy)return;
    const detail=(st.snap.lvmCache?.snaps || []).find(x=>x.vg===vg&&x.name===snap);
    if (!detail?.binding || detail.changed || st.snap.probing) return;
    const image = detail.image ? '镜像 ' + detail.image : '旧快照无镜像记录，仅操作快照，保留磁盘资源';
    el.innerHTML=`<div class="result-msg warn">确认${kind==="delete"?"删除":"还原"}：${escapeHtml(deviceLabel(s))} · ${escapeHtml(vg)}/${escapeHtml(snap)} · 源 LV ${escapeHtml(detail.origin)} · ${escapeHtml(image)}。${kind==="restore"?"源卷数据将恢复到快照时点。":"该快照将无法再用于还原。"}<br><button id="snap-confirm" class="btn btn-sm btn-warn">确认${kind==="delete"?"删除":"还原"}</button> <button id="snap-confirm-cancel" class="btn btn-sm">取消</button></div>`;
    const confirm = document.getElementById('snap-confirm');
    confirm.dataset.target = vg + '/' + snap;
    confirm.dataset.kind = kind;
    confirm.onclick = () => {
      if (confirm.isConnected && stateBySid.get(s) === st && sid() === s && st.module === 'snapshot' &&
          st.token === (meta(s).toolToken || '') && !st.snap.probing && !detail.changed &&
          st.snap.lvmCache?.snaps?.includes(detail) && (kind !== 'restore' || !snapBlock(detail))) {
        snapshotAction(kind,vg,snap,{snap, binding:detail.binding});
      }
    };
    document.getElementById("snap-confirm-cancel").onclick=()=>{el.innerHTML="";persist();};
    // Confirmation is intentionally invalidated by navigation.
    persist();
  }
  function createSnapshot() {
    const vg=getInputValue("snap-vg",""), lv=getInputValue("snap-lv",""), size=getInputValue("snap-size","");
    const img = getInputValue('snap-img', '');
    const lv_uuid = document.getElementById('snap-lv')?.selectedOptions[0]?.dataset.uuid;
    if(!vg || !lv || !lv_uuid || !img || document.getElementById('snap-create')?.disabled) return;
    return snapshotAction('create',vg,lv,{lv, lv_uuid, size, img});
  }
  const deleteSnapshot=(vg,snap)=>confirmSnapshot("delete",vg,snap);
  const restoreSnapshot=(vg,snap)=>confirmSnapshot("restore",vg,snap);
  async function snapshotAction(kind,vg,name,params) {
    const ctx=taskContext("snapshot",`${vg}/${name}`,{create:"创建快照",delete:"删除快照",restore:"还原快照"}[kind]);
    if(!ctx)return;
    ctx.result({ok:true,msg:"正在执行，请等待远端状态确认…"});
    try{
      const url=ctx.url("/api/snapshot/"+kind)+"&"+new URLSearchParams({vg,...params});
      const j=await (await fetch(url,{method:"POST"})).json();
      if(!j.ok){ctx.result({...j.data,ok:false,msg:j.message||"操作失败"});return;}
      ctx.result({...j.data,ok:true});
      if(kind==="restore"&&j.data.merging){ctx.ui(()=>logLine("正在监视进度，任务固定在原设备。","info"));await pollRestoreProgress(ctx,j.data.task_id);}
      else await refreshSnapshot(ctx);
    }catch(e){ctx.result({ok:false,msg:e.message});}
    finally{ctx.finish(); if (ctx.visible()) watchCow();}
  }
  async function pollRestoreProgress(ctx,jobId) {
    while(ctx.valid()){
      await new Promise(r=>setTimeout(r,2000)); if(!ctx.valid())return;
      const j=await (await fetch(ctx.url("/api/snapshot/restore/progress"))).json();
      if(!j.ok)throw new Error(j.message||"进度查询失败");
      const d=j.data||{};
      if(jobId&&d.id!==jobId)throw new Error("还原任务身份不一致，状态待核实");
      ctx.result({ok:d.status!=="error",...d,msg:(d.msg||"还原状态待核实")+(d.percent==null?"":`（${d.percent}%）`)});
      if(d.status==="done"){await refreshSnapshot(ctx);return;}
      if(d.status==="error")return;
      if(!["merging","cleaning"].includes(d.status))throw new Error("还原状态未知，请核对原设备");
    }
  }

  // =====================================================================
  // 模块 4：卷占用扫描（v1.95）—— fuser + /proc 归并到服务/容器/会话，可停启
  // =====================================================================
  const VOLUME_PROTECTED_SERVICES = {
    "ssh.service": "SSH 连接", "sshd.service": "SSH 连接",
    "nginx.service": "网页与管理入口", "gateway_serv.service": "网页与管理入口",
    "entry_serv.service": "网页与管理入口", "nasagent_serv.service": "UGLink 远程连接",
    "net_serv.service": "网络管理", "ctl_serv.service": "NAS 控制服务",
    "ugos_serv.service": "系统基础服务", "ugbus.service": "系统共享依赖",
    "redis-server.service": "网关共享依赖", "redis.service": "网关共享依赖",
    "storage_serv.service": "存储管理"
  };
  function volumeServiceProtection(unit) {
    if (unit.startsWith("ssh")) return "SSH 连接";
    if (unit.startsWith("systemd-")) return "系统基础服务";
    const base = unit.includes("@") && unit.endsWith(".service") ? unit.split("@")[0] + ".service" : unit;
    return VOLUME_PROTECTED_SERVICES[base] || "";
  }
  // Wake operations belong to their original session, transport and view.
  function leaveWake(st) {
    if (!st?.wake) return;
    const w = st.wake;
    clearTimeout(w.timer); w.view++; w.pending=null; w.poll=null;
    // A fresh view can refresh immediately. Keep mutating actions locked until completion.
    if (w.busy==='info') w.busy='';
    w.dialog?.close(); w.dialog?.remove(); w.dialog = null;
    if (w.refresh) {
      w.refresh.parentElement?.classList.remove('wake-heading');
      w.refresh.remove(); w.refresh = null;
    }
  }
  function wakeVisible(s, st) {
    return st && stateBySid.get(s) === st && sid() === s && st.module === 'wake' &&
      renderedState === st && renderedModule === 'wake' && (meta(s).toolToken || '') === st.token;
  }
  function wakeSize(size) {
    if (size < 1024) return `${size || 0} B`;
    return size < 1048576 ? `${(size/1024).toFixed(1)} KiB` : `${(size/1048576).toFixed(1)} MiB`;
  }
  function wakeElapsed(seconds) {
    const n=Math.max(0,Number(seconds)||0);
    return n<60?`${n} 秒`:`${Math.floor(n/3600)} 小时 ${Math.floor(n%3600/60)} 分钟`;
  }
  const wakePowerLabel=state=>({sleep:'休眠',awake:'唤醒',unknown:'未知'})[state]||'未知';
  const wakeDrives=d=>(d?.power||[]).filter(x=>/^sd[a-z]{1,3}$/.test(x.name));
  const sleepable=d=>!d?.supported||d.run==='unknown'?[]:wakeDrives(d).filter(x=>
    x.can_sleep===true && !x.reason && ['awake','unknown'].includes(x.state) && /^[a-f0-9]{64}$/.test(x.key));
  const sleepLabel=x=>x.state==='unknown' && x.can_sleep===true?'尝试休眠':'休眠';
  // Both timestamps are from the NAS. Keep the fallback on the accepted
  // session snapshot, never on the DOM, a shared disk name or a second timer.
  function acceptWakeData(w,data) {
    const previous=new Map(wakeDrives(w.data).map(x=>[x.name,x]));
    for (const x of wakeDrives(data)) {
      const now=x.sample_ms, old=previous.get(x.name);
      if (x.state!=='sleep' || !x.key || !Number.isSafeInteger(now)) continue;
      const prev=old?.key===x.key && old.sample_ms<=now ? old : null;
      const lastAwake=prev?.state==='awake'?prev.sample_ms:prev?.clock?.after||0;
      const after=Math.max(lastAwake,x.last_wake_ms||0);
      // Don't count a long gap without a valid log as continuous sleep.
      const observed=prev?.clock && prev.clock.observed>=after && now-prev.sample_ms<=35000
        ?prev.clock.observed:now;
      const logged=Number.isSafeInteger(x.sleep_ms) && x.sleep_ms>after && x.sleep_ms<=now;
      x.clock={after,observed,since:logged?x.sleep_ms:observed,logged};
    }
    w.data=data;
  }
  function updateSleepTime(row,x) {
    const el=row.querySelector('.wake-duration');
    let text='—', title='';
    if (x.state==='sleep' && x.clock) {
      const seconds=Math.floor((x.sample_ms-x.clock.since)/1000);
      const digits=n=>String(n).padStart(2,'0');
      const duration=[Math.floor(seconds/3600),Math.floor(seconds/60)%60,seconds%60].map(digits).join(':');
      text=(x.clock.logged?'':'≈')+duration;
      title=x.clock.logged?`进入休眠时间（NAS） ${x.sleep_at}`:'从本次连续检测到休眠时开始估算，实际休眠可能更早';
    }
    if (el.textContent!==text) el.textContent=text;
    if (el.title!==title) el.title=title;
  }
  function updateWakeDrives(d) {
    const eligible=sleepable(d);
    for (const x of wakeDrives(d)) {
      const row=body.querySelector(`[data-drive="${x.name}"]`);
      if(!row)continue;
      const tag=row.querySelector('.wake-power'), label=wakePowerLabel(x.state);
      if (tag.textContent!==label) {tag.textContent=label;tag.dataset.power=x.state;}
      updateSleepTime(row,x);
      const btn=row.querySelector('button'), disabled=!eligible.includes(x);
      if(btn.disabled!==disabled) btn.disabled=disabled;
      if(btn.textContent!==sleepLabel(x)) btn.textContent=sleepLabel(x);
      const reason=row.querySelector('small');
      if(reason.textContent!==(x.reason||''))reason.textContent=x.reason||'';
    }
    const all=body.querySelector('#wake-sleep-all');
    if (all && all.disabled!==!eligible.length) all.disabled=!eligible.length;
  }
  // The heading is shared by tools. Keep its button owned by the visible wake session.
  function paintWakeRefresh(s, st) {
    const w = st.wake;
    if (!w.refresh) {
      const btn = document.createElement('button');
      btn.id = 'wake-info'; btn.type = 'button'; btn.className = 'btn';
      btn.title = '刷新状态'; btn.setAttribute('aria-label', '刷新状态');
      btn.innerHTML = btduIcon('refresh') + '<span>刷新</span>';
      btn.onclick = () => {
        if (w.refresh === btn && btn.isConnected && !btn.disabled && wakeVisible(s, st) && !w.pending && !w.dialog?.open) wakeAction('info');
      };
      w.refresh = btn;
      headTitle.parentElement.classList.add('wake-heading');
      headTitle.parentElement.append(btn);
    }
    w.refresh.disabled = !!w.busy || !!w.pending || meta(s).status !== 'connected';
  }
  function paintWakeExport(s, st) {
    if (!wakeVisible(s, st)) return;
    const w = st.wake, job = w.exportJob;
    const btn = body.querySelector('#wake-export');
    if (!btn) return;
    btn.disabled = !!(job?.active || w.busy || w.pending) || !w.data?.total || meta(s).status !== 'connected';
    btn.querySelector('span').textContent = job?.active ? '正在导出…' : '导出休眠唤醒日志';
    const status = body.querySelector('#wake-export-status');
    status.hidden = !job;
    if (!job) return;
    const meter = status.querySelector('progress');
    status.classList.toggle('wake-error', !!job.error);
    const percent = job.complete ? 100 : job.total ? Math.min(99, Math.floor(100 * job.done / job.total)) : 0;
    meter.hidden = !!job.error;
    if (job.total) meter.value = percent;
    else meter.removeAttribute('value');
    status.querySelector('strong').textContent = job.total && !job.error ? percent+'%' : '';
    status.querySelector('.wake-export-detail').textContent = job.message || `${wakeSize(job.done)} / ${wakeSize(job.total)}`;
    status.title = job.name || '';
  }

  async function exportWakeLogs(s, st) {
    const w = st.wake, token = st.token;
    if (!token || !wakeVisible(s, st) || meta(s).status !== 'connected' || !w.data?.total ||
        w.busy || w.pending || w.exportJob?.active) return;
    const controller = new AbortController();
    const job = w.exportJob = {active:true, controller, message:'请选择保存位置…'};
    const valid = () => stateBySid.get(s) === st && st.token === token && meta(s).toolToken === token &&
      meta(s).status === 'connected' && w.exportJob === job;
    paintWakeExport(s,st);
    try {
      const query = new URLSearchParams({sid:s,token});
      const res = await window.fetch(`/api/wake/export?${query}`, {
        method:'POST', headers:{'X-Wake-Export':'1'}, signal:controller.signal, cache:'no-store'
      });
      if (!res.ok) throw new Error((await res.json().catch(()=>null))?.message || '导出失败，请刷新后重试');
      const reader = res.body.getReader(), decoder = new TextDecoder();
      let buffer = '';
      while (valid()) {
        const {value,done} = await reader.read();
        if (!valid()) return;
        if (done) throw new Error('导出中断，请检查连接后重试');
        const lines = (buffer + decoder.decode(value,{stream:true})).split('\n');
        buffer = lines.pop();
        for (const line of lines) {
          const part = JSON.parse(line);
          if (part.cancelled) { w.exportJob = null; paintWakeExport(s,st); return; }
          if (part.ok === false) throw new Error(part.message || '导出失败，请重试');
          if (part.ok) {
            Object.assign(job,{complete:true, total:part.total, name:part.name, message:`已导出 ${part.count} 份日志`});
            return;
          }
          if (part.preparing) job.message = '正在读取日志…';
          else Object.assign(job,{done:part.done,total:part.total,message:part.done===part.total?'正在保存压缩包…':''});
          paintWakeExport(s,st);
        }
      }
    } catch (error) {
      if (valid()) { job.error = true; job.message = error.message; }
    } finally {
      controller.abort();
      job.active = false;
      delete job.controller;
      if (valid()) paintWakeExport(s,st);
    }
  }
  function paintWake(s, st) {
    if (!wakeVisible(s, st)) return;
    paintWakeRefresh(s, st);
    const w=st.wake, d=w.data, busy=!!w.busy, connected=meta(s).status==='connected';
    const manual=!!d?.standalone, older=d?.state==='older'&&!manual;
    const pending=d&&w.pending?.data===d?w.pending.action:'';
    const manualFiles=d?.manual_files||[], disk=manualFiles.find(f=>f.name===d.standalone);
    const noTool=d?.supported && !d.running && d.state==='missing' && manualFiles.length===0;
    const idle=d?.state==='missing' && !d.running ? d.idle_file : null;
    const versionsDiffer=manual&&d.replaced&&disk?.build!==d.active_build;
    const stateText={unknown:'文件未识别',newer:'NAS 版本较新',newer_hint:'可能是更高版本'};
    const label=!connected?'未连接':!d?(busy?'正在检测…':'待检测'):d.running?(manual?'独立版监测中':'监测中'):
      !d.supported?'不支持注入':stateText[d.state]||(d.installed||older?'已停止':manualFiles.length?'独立版已停止':d.total?'仅有历史日志':'待注入');
    const issue=d?.state==='newer_hint'?'版本标记较新，哈希未经验证。保留原程序，请使用匹配的客户端。':
      d?.state==='newer'?'NAS 版本较新，已禁止降级。':d?.conflict?'文件校验未通过，已禁止执行和覆盖。':
      d?.running&&!d.owned&&!manual?'无法核实进程归属。请核对运行路径、输出目录和文件权限。':
      d?.total>=d?.limit?'日志已达上限，请先备份并移走旧日志。':
      older&&d.running&&!d.can_upgrade?'无法安全续跑，请先核对启动参数、时限和容量。':
      manualFiles.some(f=>f.state==='unknown')?'独立文件的权限或校验值异常，已禁止执行该文件。':
      !d?.running&&manualFiles.length&&d.state==='missing'&&!idle?.state?'独立文件版本未核实，已保留原程序。':'';
    const button=(id,title,can,cls='')=>`<button type="button" id="wake-${id==='report'?'view-report':id}" class="btn ${cls}" data-wake="${id}"${!can||busy||!connected?' disabled':''}>${title}</button>`;
    const pair=(name,val,key='')=>`<div class="wake-flex"><span>${escapeHtml(name)}</span><strong${key?` data-meter="${key}"`:''}>${escapeHtml(val)}</strong></div>`;
    const upgradeText='更新';
    const switchText=d?.migrate_resume?(d.active_build===d.bundled?'切换到客户端管理':'切换到新版监测'):'停止并注入';
    const confirmTitle=pending==='standby'?'休眠':pending==='stop_manual'?'停止独立版':pending==='migrate'?switchText:(d?.running?'停止并升级':'升级工具');
    const migrationNote=d?.migrate_resume?'短暂停止后按剩余时长续跑，累计最长 48 小时，日志合计上限 1 GiB。':'启动参数、剩余时长或容量不满足续跑条件。注入后保持停止。';
    const drives=wakeDrives(d), eligible=sleepable(d);
    const uncertain=pending==='standby'?w.pending.targets.filter(x=>x.state==='unknown').map(x=>x.name):[];
    const drivePanel=drives.length?`<div class="wake-box wake-drives" role="group" aria-label="硬盘状态">
      <div class="wake-drive-head"><strong>硬盘</strong><strong>状态</strong><strong>休眠时长</strong>${button('sleep-all','全部休眠',!!eligible.length,'wake-mini')}</div>
      ${drives.map(x=>`<div class="wake-drive" data-drive="${x.name}"><strong>${x.name}</strong>
        <span class="wake-power" data-power="${escapeHtml(x.state)}">${wakePowerLabel(x.state)}</span>
        <span class="wake-duration"></span>
        ${button('sleep-'+x.name,sleepLabel(x),eligible.includes(x),'wake-mini')}
        <small class="wake-note">${escapeHtml(x.reason||'')}</small></div>`).join('')}</div>`:
        (d?.power?'<div class="wake-note">未检测到机械硬盘</div>':'');
    body.innerHTML=`<section class="wake-panel">
      <div class="wake-box"><div class="wake-flex"><strong class="wake-state ${d?.running?'on':''}">${label}</strong><span class="wake-chip">${escapeHtml(d?.arch||'自动识别架构')}</span></div>
      ${d?.running?`<div class="wake-versions">${pair('运行版本',d.active_build||'未识别')}${pair('已运行',wakeElapsed(d.elapsed),'elapsed')}</div>`:''}
      ${pair('日志占用',wakeSize(d?.total)+' / 1 GiB','size')}
      <progress max="1073741824" value="${Number(d?.total)||0}"></progress>
      <button type="button" id="wake-export" class="btn" title="将 wake.log 和 evidence.jsonl 保存为 ZIP" disabled>
        <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3v12m-5-5 5 5 5-5M4 15v5h16v-5"/></svg><span>导出休眠唤醒日志</span>
      </button>
      <div id="wake-export-status" class="wake-note" role="status" hidden>
        <div class="wake-flex"><span class="wake-export-detail"></span><strong></strong></div>
        <progress aria-label="导出进度" max="100"></progress>
      </div>
      </div>
      ${pending?'':drivePanel}
      ${pending?`<div class="wake-confirm" role="group" aria-label="确认监测操作"><strong>确认${confirmTitle}？</strong>
        <div>${escapeHtml(meta(s).name||meta(s).host||s)} · ${escapeHtml(d.arch)}</div>
        ${pending==='standby'?`<div class="wake-targets">${escapeHtml(w.pending.targets.map(x=>x.name).join('、'))}</div>
          ${uncertain.length?`<div class="wake-uncertain">${escapeHtml(uncertain.join('、'))} 的电源状态未知。将尝试休眠，可能无法确认结果。</div>`:''}
          <div>将执行 hdparm -y。请先暂停读写，后续访问可能再次唤醒硬盘。</div>`:`
          <div>${escapeHtml(manual?d.active_build:idle?.build||d.build)}${pending==='stop_manual'?'':' → '+escapeHtml(d.bundled)}</div>
          ${pending==='update_manual'?'<div>保留原独立文件和日志，安装新版后保持停止。</div>':manual?`<div>${pending==='migrate'?migrationNote:'停止当前进程，保留独立版和历史日志。'}</div>`:'<div>保留历史日志，运行中的监测按剩余时间恢复。</div>'}`}
        ${button('confirm','确认'+confirmTitle,true,'btn-primary')}${button('cancel','取消',true)}</div>`:`
      ${manual?`${d.can_migrate?button('migrate',w.busy==='migrate'?'正在校验并切换…':d.active_build!==d.bundled?'更新':switchText,true,'btn-primary'):''}
        ${button('stop_manual',w.busy==='stop_manual'?'正在停止…':'停止独立版',true)}`:`
      ${older?button('upgrade',w.busy==='upgrade'?'正在校验并升级…':upgradeText,d.can_upgrade,'btn-primary'):
         idle?.state==='older'?button('update_manual',w.busy==='update_manual'?'正在更新…':'更新',true,'btn-primary'):
         noTool?button('install',w.busy==='install'?'正在注入…':'注入',true,'btn-primary'):''}
      ${idle?.state==='current'?button('start_manual',w.busy==='start_manual'?'正在启动…':'开始运行',d.total<d.limit,'btn-primary'):!older&&d?.installed&&!d?.running?button('start',w.busy==='start'?'正在启动…':'开始运行',d?.installed&&!d.running&&d.total<d.limit,'btn-primary'):''}
      ${d?.running?button('stop',w.busy==='stop'?'正在停止…':'停止运行',d.owned):''}`}
      ${button('report','查看报告',d?.total>0,d?.running && !older && !manual ? 'btn-primary' : '')}`}
      <div role="status" class="wake-note ${w.failed?'wake-error':''}">${escapeHtml(w.busy==='standby'?'正在休眠并复查硬盘状态…':w.notice||issue||(versionsDiffer?'独立文件已替换，原进程仍在运行。':d?.running?'断开 SSH 继续监测 · 48 小时或 1 GiB 自动停止':'日志保存在 NAS 的 /root 目录。'))}</div>
    </section>`;
    paintWakeExport(s,st);
    const exportButton = body.querySelector('#wake-export');
    exportButton.onclick = () => { if (exportButton.isConnected && !exportButton.disabled) exportWakeLogs(s,st); };
    if (!pending) for (const x of drives) updateSleepTime(body.querySelector(`[data-drive="${x.name}"]`),x);
    body.querySelectorAll('[data-wake]').forEach(btn=>btn.onclick=()=>{
      if (!btn.disabled && wakeVisible(s,st) && btn.isConnected) wakeAction(btn.dataset.wake);
    });
  }
  // Timer probes never own the action lock. Invalidate them when switching
  // views or starting a foreground action, including an upgrade confirmation.
  function scheduleWakePoll(s,st) {
    const w=st.wake, view=w.view;
    clearTimeout(w.timer);
    if ((!w.data?.running && !w.data?.power?.length) || w.busy || w.pending) return;
    w.timer=setTimeout(async()=>{
      if (!wakeVisible(s,st)||view!==w.view||w.pending||w.busy||meta(s).status!=='connected') return;
      if (body.closest('[hidden]')||w.dialog?.open) return scheduleWakePoll(s,st);
      const prev=w.data, token=st.token, request={}; w.poll=request;
      const current=()=>w.poll===request && view===w.view && wakeVisible(s,st) &&
        meta(s).status==='connected' && st.token===token && !w.pending && !w.busy;
      const layout=({sizes,elapsed,total,power,power_result,resumed,ok,msg,...rest})=>
        JSON.stringify([Object.keys(rest).sort().map(k=>[k,rest[k]]),power?.map(x=>x.name),total>0,total>=rest.limit]);
      try {
        const q=new URLSearchParams({sid:s,token});
        const j=await (await fetch('/api/wake/info?'+q,{cache:'no-store'})).json();
        if (!current() || w.data!==prev) return;
        if (!j.ok || !j.data) throw new Error('probe');
        acceptWakeData(w,j.data);
        if (layout(prev)!==layout(w.data)) {
          w.notice='';w.failed=false;paintWake(s,st);
        } else {
          const update=(key,value)=>{
            const el=body.querySelector(`[data-meter="${key}"]`);
            if(el && el.textContent!==value) el.textContent=value;
          };
          updateWakeDrives(w.data);
          update('elapsed',wakeElapsed(w.data.elapsed));
          update('size',wakeSize(w.data.total)+' / 1 GiB');
          const meter=body.querySelector('.wake-panel progress');
          if (meter && meter.value!==w.data.total) meter.value=w.data.total;
          body.querySelector('.wake-poll-error')?.remove();
        }
      } catch {
        if(current()&&!body.querySelector('.wake-poll-error')){
          const error=document.createElement('div');error.className='wake-note wake-error wake-poll-error';
          error.textContent='自动刷新失败，显示上次状态。将自动重试。';
          body.querySelector('.wake-panel')?.append(error);
        }
      } finally {
        if(current()){w.poll=null;scheduleWakePoll(s,st);}
      }
    },w.data.power?.length?10000:30000);
  }
  async function wakeAction(action) {
    const s=sid(), st=stateBySid.get(s);
    if (!wakeVisible(s,st)||meta(s).status!=='connected'||st.wake.busy) return;
    const w=st.wake, d=w.data, token=st.token;
    if (action==='report') {clearTimeout(w.timer);w.poll=null;return openWakeReport(s,st);}
    w.poll=null;
    let targets=[];
    if (action.startsWith('sleep-')) {
      const disk=action.slice(6);
      targets=sleepable(d).filter(x=>disk==='all'||x.name===disk);
      if (!targets.length || targets.length>32 || !token || !d.supported) return;
      clearTimeout(w.timer);w.pending={data:d,action:'standby',targets};w.notice='';paintWake(s,st);
      body.querySelector('#wake-cancel')?.focus();return;
    }
    const confirmable={update_manual:d?.idle_file?.state==='older',standby:!!w.pending?.targets?.length,upgrade:d?.can_upgrade, migrate:d?.can_migrate, stop_manual:!!d?.standalone};
    if(action==='standby')return;
    if (Object.hasOwn(confirmable,action)) {
      if (!confirmable[action]||!token) return;
      clearTimeout(w.timer);w.pending={data:d,action};w.notice='';paintWake(s,st);
      body.querySelector('#wake-cancel')?.focus();return;
    }
    if (action==='confirm') {
      if (!d||w.pending?.data!==d||!confirmable[w.pending.action]||!token) return;
      action=w.pending.action;
      if(action==='standby') {
        targets=w.pending.targets;
        if(!targets.every(x=>sleepable(d).includes(x))) return;
      }
    }
    if (action==='cancel') action='info';
    w.pending=null;
    const view=w.view;
    const ownsRequest=()=>action!=='info' || view===w.view;
    const valid=()=>ownsRequest() && stateBySid.get(s)===st && (meta(s).toolToken||'')===token && meta(s).status==='connected';
    clearTimeout(w.timer); w.busy=action; w.failed=false; w.notice=''; paintWake(s,st);
    const q=new URLSearchParams({sid:s,token});
    if (action!=='info') {q.set('arch',d.arch);q.set('run',d.run||'');}
    if (action==='standby') q.set('targets',targets.map(x=>x.name+':'+x.key+(x.state==='unknown'?':unknown':'')).join(','));
    if (action==='start_manual'||action==='update_manual'){q.set('filename',d.idle_file.name);q.set('expected',d.idle_file.sha);}
    if (action==='upgrade') q.set('expected',d.digest);
    if (action==='stop_manual'||action==='migrate') {
      q.set('expected',d.standalone_sha);q.set('expected_disk',d.disk_sha);
      if (action==='migrate') q.set('resume',d.migrate_resume?'1':'0');
    }
    try {
      const j=await (await fetch(`/api/wake/${action}?${q}`,action==='info'?{cache:'no-store'}:{method:'POST'})).json();
      if (!valid()) return;
      if (!j.ok) throw new Error(j.message||'操作未确认，请刷新状态');
      acceptWakeData(w,j.data);
      w.notice=({start_manual:'已启动现有独立版。',update_manual:'更新完成，原独立文件和历史日志已保留。',standby:j.data.power_result,install:'已校验监控程序，可以开始运行。',start:'已在 NAS 后台启动，断开 SSH 后继续运行。',stop:'监测已停止，历史日志已保留。',
        stop_manual:'独立版已停止，原程序和历史日志已保留。',
        migrate:j.data.resumed?'已切换到客户端管理，继续按剩余时长监测。':'已注入并保留独立版，当前未启动监测。',
        upgrade:j.data.resumed?'升级完成，已按原剩余时长继续监测。':'升级完成，已保留历史日志。'})[action]||'';
    } catch (e) {
      if(valid()){w.data=null;w.failed=true;w.notice=e.message;}
    } finally {
      if (ownsRequest()) w.busy='';
      if(valid() && wakeVisible(s,st)) {
        paintWake(s,st);
        scheduleWakePoll(s,st);
      }
    }
  }
  function openWakeReport(s,st) {
    const w=st.wake, view=++w.view, d=w.data;
    const dialog=document.createElement('dialog');w.dialog=dialog;
    dialog.id='wake-report'; dialog.setAttribute('aria-labelledby','wake-report-title');
    dialog.innerHTML=`<header><div><h2 id="wake-report-title">休眠监测报告</h2><div class="wake-note" id="wake-device"></div></div><div class="wake-head-actions"><select id="wake-group" aria-label="记录显示方式"><option value="group">合并同轮</option><option value="disk">逐盘显示</option></select>
        <button class="btn" id="wake-review" title="只读复核本页旧证据，不改原日志">复核本页</button><button class="btn" id="wake-close">关闭</button></div></header>
      <div class="wake-controls"><select id="wake-source" aria-label="日志来源">${d.sizes.evidence?'<option value="evidence">证据日志</option>':''}${d.sizes.plain?'<option value="plain">明文日志</option>':''}</select>
      <select id="wake-filter" aria-label="事件类型" title="服务和应用启停只显示 systemctl 命令记录和应用中心操作日志"><option value="">全部事件</option><option value="wake">确认唤醒</option><option value="sleep">待机</option><option value="clue">相关线索</option><option value="service">服务启停命令</option><option value="app">应用中心操作</option><option value="run">监测启停</option></select>
      <input type="search" id="wake-search" placeholder="搜索本页硬盘、服务、UID 或用户名" aria-label="搜索本页"><button class="btn" id="wake-reload">刷新</button></div>
      <div class="wake-stats"></div><section class="wake-list" tabindex="0"></section>
      <footer><span class="wake-note" id="wake-count" role="status"></span>
        <nav class="wake-pages" aria-label="报告分页" hidden>
          <button class="btn" id="wake-first">首页</button><button class="btn" id="wake-newer">上一页</button>
          <strong id="wake-position"></strong>
          <button class="btn" id="wake-older">下一页</button><button class="btn" id="wake-last">末页</button>
          <form id="wake-jump"><input id="wake-page" type="number" aria-label="跳到第几页" min="1" step="1" required><button class="btn" type="submit">跳转</button></form>
        </nav></footer>`;
    document.getElementById('files-pane').append(dialog);
    const $=sel=>dialog.querySelector(sel), source=$('#wake-source'), list=$('.wake-list'), filter=$('#wake-filter'), search=$('#wake-search');
    $('#wake-device').textContent=`${meta(s).name||meta(s).host||s} · ${d.arch} · ${wakeSize(d.total)}`;
    const current=()=>w.dialog===dialog&&dialog.open&&view===w.view&&wakeVisible(s,st)&&meta(s).status==='connected';
    const labels={sleep:'待机',wake:'确认唤醒',clue:'相关线索',service:'服务启停',app:'应用中心',run:'监测启停'};
    const text=(node,tag,cls,value)=>{const el=document.createElement(tag);el.className=cls;el.textContent=value;node.append(el);return el;};
    const review=$('#wake-review'), grouping=$('#wake-group');
    const pager=$('.wake-pages'), input=$('#wake-page'), status=$('#wake-count');
    let page=null, seq=0, index=0, snapshot=null, jumpSeq=0, loading=false, shown=0;
    function controls(){
      const {total,offsets,more,skipped}=snapshot;
      const pages=offsets.length;
      pager.hidden=pages<=1;
      review.hidden=grouping.hidden=source.value!=='evidence';
      review.disabled=loading||!d.can_review||!page?.rows.some(r=>r.kind==='wake');
      review.title=d.can_review?'只读复核本页旧证据，不改原日志':'请先注入或升级监测程序，再复核旧证据';
      const matched=page&&shown!==page.rows.length?` · 本页匹配 ${shown} 条`:'';
      status.textContent=loading?'正在读取 NAS 日志…':
        (more?`已统计 ${total} 条 · 统计中…`:`共 ${total} 条 · 每页 100 条`)+matched+(skipped?` · 跳过 ${skipped} 条异常记录`:'');
      $('#wake-position').textContent=`第 ${index+1} / ${pages}${more?'+':''} 页`;
      $('#wake-first').disabled=$('#wake-newer').disabled=loading||index===0;
      $('#wake-older').disabled=loading||index+1>=pages;
      $('#wake-last').disabled=loading||!!more||index+1>=pages;
      input.max=pages;input.disabled=$('#wake-jump button').disabled=loading;
    }
    function draw(){
      if(!page||!current())return;
      const rows=page.rows, q=search.value.trim().toLowerCase();
      const groups=[], byBurst=new Map();
      for(const r of rows){
        const key=source.value==='evidence'&&grouping.value==='group'&&r.kind==='wake'&&r.burst&&[r.burst,r.user||'',r.target||'',r.control?r.text:''].join('|');
        let group=key&&byBurst.get(key);
        if(!group||group.some(other=>other.disk===r.disk)){
          group=[];groups.push(group);if(key)byBurst.set(key,group);
        }
        group.push(r);
      }
      const visible=groups.filter(group=>(!filter.value||group[0].kind===filter.value)&&group.some(r=>
        [r.time,r.disk,r.text,r.user,r.target,r.control,r.first,r.event,r.lead,r.later,...(r.nearby||[]),...(r.storage||[]),...(r.detail||[]).flatMap(a=>[a.unit,...a.processes])].join(' ').toLowerCase().includes(q)));
      list.replaceChildren();list.scrollTop=0;
      const stats=$('.wake-stats');stats.replaceChildren();
      for(const [title,value] of [['本页记录',rows.length],[groups.length<rows.length?'唤醒组数':'确认唤醒',groups.filter(g=>g[0].kind==='wake').length],['待机',rows.filter(r=>r.kind==='sleep').length],['涉及硬盘',new Set(rows.map(r=>r.disk).filter(Boolean)).size]]){
        const box=text(stats,'div','','');text(box,'span','wake-note',title);text(box,'strong','',value);
      }
      for(const group of visible){
        const r=group[0];
        const row=text(list,'article','wake-row','');text(row,'time','',r.time);
        text(row,'span','wake-badge '+r.kind,labels[r.kind]||'记录');const cell=text(row,'div','wake-desc','');
        if(r.disk)text(cell,'b','wake-disk',group.map(it=>it.disk).sort().join(' · '));
        const same=group.every(it=>it.text===r.text);
        text(cell,'span','wake-title',same?r.text:'同轮唤醒，展开查看各盘记录');
        const evidence = text(cell,'details','wake-evidence','');
        text(evidence,'summary','','查看证据');
        if(r.user)text(evidence,'strong','wake-user',[r.user,r.target].filter(Boolean).join('  →  '));
        const ctl=group.find(it=>it.control?.includes('PID'))?.control||r.control;
        if(ctl)text(evidence,'div','wake-note',`触发服务  ${ctl} · ModifyUser`);
        for(const value of [r.lead,r.later])if(value)text(evidence,'div','wake-note',value);
        const details=group.flatMap(it=>it.detail||[]);
        const firstBytes=new Map();
        for(const a of details){
          if(a.role!=='首轮'||!a.exact)continue;
          firstBytes.set(a.unit,(firstBytes.get(a.unit)||0)+Number(a.read)+Number(a.write));
        }
        if(firstBytes.size>1){
          const sorted=[...firstBytes].sort((a,b)=>b[1]-a[1]);
          if(sorted[0][1]>sorted[1][1])text(evidence,'div','wake-note',`首轮读写量最大  ${sorted[0][0]} · ${wakeSize(sorted[0][1])}`);
        }
        for(const role of ['首轮','后续','会话线索']){
          const lines=[...new Set(details.filter(a=>a.role===role).flatMap(a=>a.exact&&a.processes.length?a.processes:[a.unit]))];
          if(lines.length)text(evidence,'div','wake-io-phase',`${role}  ${lines.slice(0,4).join('、')}${lines.length>4?' 等':''}`);
        }
        const nearby=[...new Set(group.flatMap(it=>it.nearby||[]))];
        if(nearby.length){
          const changes=text(evidence,'details','wake-nearby','');
          text(changes,'summary','',`首笔前 60 秒内的启停操作（${nearby.length}）`);
          text(changes,'div','wake-note','按时间接近程度排列，仅供排查，不能单凭这些记录确定唤醒原因。');
          for(const value of nearby)text(changes,'div','wake-io-phase',value);
        }
        if(evidence.childElementCount===1) evidence.remove();
        if(details.length||group.length>1||r.timeline?.length||r.storage?.length){
          const more=text(cell,'details','','');text(more,'summary','',group.length>1?`查看 ${group.length} 块硬盘的读写证据`:'查看读写证据');
          if(r.timeline?.length)text(more,'div','wake-note',r.timeline.join(' · '));
          const shared=(r.storage||[]).filter(value=>group.every(it=>it.storage?.includes(value)));
          if(shared.length)text(more,'strong','wake-io-phase','存储层证据');
          for(const value of shared)text(more,'div','wake-note',value);
          for(const it of group){
            if(it.event)text(more,'div','wake-evidence-ID',`${it.disk} · ${it.event} · 首笔 ${it.first} · 确认 ${it.time.slice(11)}`);
            if(!same)text(more,'div','wake-note',it.text);
            for(const value of it.storage||[])if(!shared.includes(value))text(more,'div','wake-note',value);
            for(const a of it.detail||[])text(more,'div','wake-note',`${a.first}  ${a.unit}  ${a.exact?'首次采样':'窗口合计'}读 ${wakeSize(Number(a.read))}  写 ${wakeSize(Number(a.write))}  ${a.processes.join('、')}`);
          }
        }
      }
      if(!visible.length)text(list,'p','wake-note',rows.length?'本页没有匹配的记录。':'本段没有可显示的事件，可查看更早记录或切换日志。');
      shown=visible.reduce((n,g)=>n+g.length,0);controls();
    }
    async function request(mode,cursor,count,identity,recheck=false){
      const q=new URLSearchParams({sid:s,token:st.token,source:source.value,mode,cursor,count,identity,review:recheck?'1':'0'});
      const j=await (await fetch('/api/wake/report?'+q,{cache:'no-store'})).json();
      if(!j.ok)throw new Error(j.message||'报告读取失败');
      return j.data;
    }
    function fail(e){
      ++seq; ++jumpSeq; page=null; pager.hidden=true;list.replaceChildren();$('.wake-stats').replaceChildren();
      status.textContent=e.message||'读取失败，请刷新报告';
    }
    async function refresh(){
      if(!current())return;
      const id=++seq; ++jumpSeq; index=0; loading=true; page=null; input.value='';
      snapshot={identity:'',total:0,offsets:[],more:0,skipped:0};
      const first=[];
      list.replaceChildren();$('.wake-stats').replaceChildren();controls();
      try{
        do {
          const part=await request('index',snapshot.more,snapshot.total,snapshot.identity);
          if(!current()||id!==seq)return;
          snapshot.identity=part.identity; snapshot.total=part.total;
          snapshot.more=part.more; snapshot.skipped+=part.skipped;
          snapshot.offsets.push(...part.offsets);
          if(!page){
            first.push(...part.rows);
            if(first.length===100||!part.more){page={rows:first};loading=false;draw();}
          }
          controls();
        }while(snapshot.more&&current()&&id===seq);
      }catch(e){if(current()&&id===seq)fail(e);}
    }
    async function load(target,recheck=false){
      if(!current()||loading||!Number.isInteger(target)||target<0||target>=snapshot.offsets.length)return;
      const id=++jumpSeq, rows=[]; let cursor=snapshot.offsets[target];
      loading=true;controls();input.value='';
      if(recheck)status.textContent='正在复核存储层、首轮进程、业务日志和服务启停…';
      try{
        do {
          const part=await request('page',cursor,rows.length,snapshot.identity,recheck);
          if(!current()||id!==jumpSeq)return;
          rows.push(...part.rows);cursor=part.more;
        }while(cursor);
        loading=false;index=target;page={rows};draw();
        if(recheck){
          const count=rows.filter(r=>r.reviewed).length;
          status.textContent=count?`已复核 ${count} 条分盘记录 · 原日志未修改`:'本页没有可复核的旧唤醒证据';
        }
      }catch(e){if(current()&&id===jumpSeq){loading=false;controls();status.textContent=e.message;}}
    }
    dialog.onclose=()=>{
      dialog.remove();
      if(w.dialog!==dialog||w.view!==view||!wakeVisible(s,st))return;
      w.dialog=null;
      // Only the originating view can resume its 10 s / 30 s status loop.
      if(meta(s).status==='connected')scheduleWakePoll(s,st);
    };
    $('#wake-close').onclick=()=>dialog.close();$('#wake-older').onclick=()=>load(index+1);$('#wake-newer').onclick=()=>load(index-1);
    $('#wake-first').onclick=()=>load(0);$('#wake-last').onclick=()=>load(snapshot.offsets.length-1);
    $('#wake-jump').onsubmit=e=>{e.preventDefault();load(input.valueAsNumber-1);};
    review.onclick=()=>load(index,true);grouping.onchange=draw;
    $('#wake-reload').onclick=source.onchange=refresh;search.oninput=filter.onchange=draw;
    dialog.showModal();refresh();
  }

  async function btduDetect() {
    const s = sid(); if (!s) return;
    const st = ensureState(s), slot = st.btdu;
    if (slot.busy || slot.probing) return;
    const probe = beginProbe(s, "btdu");
    body.innerHTML = BTDU_EMPTY; persist();
    try {
      const j = await (await fetch("/api/btdu/info?sid=" + encodeURIComponent(s))).json();
      if (!j.ok) throw new Error(j.message || "检测失败");
      if (!probe.apply(j.data || {})) return;
    } catch (e) {
      if (!probe.fail(e)) return;
    }
    persist();
  }

  function renderBtdu(d) {
    if (!d) { body.innerHTML = BTDU_EMPTY; return; }
    const slot = ensureState(sid()).btdu;
    const selected = d.mounts.includes(slot.mount) ? slot.mount : d.mounts[0] || "";
    const volumes = d.mounts.map(m => `<option value="${escapeHtml(m)}"${m === selected ? ' selected' : ''}>${escapeHtml(m)}</option>`).join('');
    body.innerHTML = `<div class="tool-form btdu-form">
      ${volumeField('btdu-mount', volumes || '<option value="">未发现 Btrfs 卷</option>', {
        note: '仅显示 Btrfs 卷', disabled: !d.mounts.length || slot.busy
      })}
      <div class="btdu-actions"><button type="button" class="btn" id="btdu-install"${slot.busy || d.installed ? ' disabled' : ''}>${btduIcon('inject')}<span>${slot.busy ? '正在注入…' : d.installed ? '已存在工具，无需重复注入' : '注入工具'}</span></button>
      <button type="button" class="btn" id="btdu-copy">${btduIcon('copy')}<span>复制运行命令</span></button></div>
      <div id="btdu-result" role="status" hidden></div></div>`;
    updateBtduSelection();
    if (slot.lastResult?.ok === false) {
      const r = document.getElementById('btdu-result');
      r.hidden = false; r.className = 'result-msg err'; r.textContent = slot.lastResult.msg;
    }
    rebind();
  }

  function updateBtduSelection() {
    const slot = ensureState(sid()).btdu, d = slot.cache;
    const mount = document.getElementById('btdu-mount')?.value || '';
    if (!d) return;
    slot.mount = mount;
    const copy = document.getElementById('btdu-copy');
    copy.disabled = !!slot.busy || !d.installed || !d.mounts.includes(mount);
    copy.title = slot.busy ? '正在注入工具' : !d.installed ? '请先注入工具' : !mount ? '未发现 Btrfs 卷' : '';
  }

  function btduCommand() {
    const slot = ensureState(sid()).btdu, d = slot.cache;
    if (!d?.installed || slot.busy || !slot.mount || !d.mounts.includes(slot.mount)) return '';
    // POSIX quoting also handles mountpoints with spaces and apostrophes.
    const quote = s => /^[a-zA-Z0-9_./-]+$/.test(s) ? s : "'" + s.replace(/'/g, "'\\''") + "'";
    return quote(d.path) + ' ' + quote(slot.mount);
  }

  async function btduInstall() {
    const mount = document.getElementById('btdu-mount')?.value || '';
    const ctx = taskContext('btdu', mount, '注入 btdu'); if (!ctx) return;
    ctx.ui(() => renderBtdu(ctx.slot.cache));
    try {
      const j = await (await fetch(ctx.url('/api/btdu/install') + '&mount=' + encodeURIComponent(mount), {method:'POST'})).json();
      if (!j.ok) throw new Error(j.message || '注入失败');
      if (!ctx.valid()) return;
      ctx.slot.cache = j.data;
      ctx.result(j.data);
      if (ctx.visible()) toolToast(j.data.already_installed ? '已存在工具，无需重复注入' : '注入成功', '', 'ok', 3000, {compact:true});
    } catch (e) {
      ctx.result({ok:false, msg:e.message});
      if (ctx.visible()) toolToast('注入失败', e.message, 'err', 4000);
    }
    finally { ctx.finish(); }
  }

  async function volscanDetect() {
    const s = sid();
    if (!s) {
      logLine("请先在左侧选择一个已连接的会话。", "err");
      persist();
      return;
    }
    if (ensureState(s).volscan.busy) return;
    ensureState(s).volscan.pending = null;
    const probe = beginProbe(s, "volscan");
    const mount = getInputValue("volscan-mount", "");
    for (const id of ['volscan-stopall','volscan-startlast','volscan-stopall-go']) {
      const button = document.getElementById(id); if (button) button.disabled = true;
    }
    showVolResult(`<div class="result-msg">正在扫描 ${escapeHtml(mount)} 的占用进程…</div>`);
    persist();
    try {
      const r = await fetch("/api/volume/occupants?sid=" + encodeURIComponent(s)
        + "&mount=" + encodeURIComponent(mount));
      const j = await r.json();
      if (!j.ok) throw new Error(j.message || "扫描失败");
      if (!probe.apply(j.data || {})) return;
    } catch (e) {
      if (!probe.fail(e)) return;
    }
    persist();
  }

  function volumeRecovery(d) {
    return (d.recovery || []).filter(r => r.mount && r.mount === d.mount && r.device && r.device === d.device && !r.unit.endsWith('.scope'));
  }
  function renderVolScan(d) {
    const st = ensureState(sid());
    const mount = d.mount || "/volume1";
    st.volscan.stopped = volumeRecovery(d);
    // v2.03：原生 datalist 样式与 UI 不匹配，改为与 VG/LV 一致的下拉列表
    const mountOpts = (d.mounts || []).map((m) =>
      `<option value="${escapeHtml(m)}"${m === mount ? " selected" : ""}>${escapeHtml(m)}</option>`).join("");
    const actions = buildStopAllList(d);
    const retained = (d.services || []).filter(x => x.protected || volumeServiceProtection(x.unit));
    const passive = [...(d.sessions || []).map(x=>x.unit), ...(d.containers || []).map(x=>`容器 · ${x.unit}`), ...(d.loose || []).map(x=>`${x.comm || '?'} · PID ${x.pid}`)];
    const group = (label, items, render, cls = '', open = false) =>
      `<details class="vol-group ${cls}"${open ? ' open' : ''}><summary>${label} · ${items.length} 项</summary>
        <div class="vol-items" tabindex="0" aria-label="${label}清单">${items.map(render).join('') || '<p>没有可停用的服务</p>'}</div></details>`;
    const rows = group('可停用', actions, x => `<div class="vol-item"><span>${escapeHtml(x.label)}</span><small>${Number(x.count)||1} 处占用</small></div>`,
      'vol-candidates', actions.length > 0 && actions.length <= 3) +
      group('受保护', retained, x => `<div class="vol-item"><span>${escapeHtml(x.unit)}</span><small class="muted">已保护 · ${escapeHtml(x.protection_reason || volumeServiceProtection(x.unit) || '关键服务')}</small></div>`, 'volscan-list-box') +
      (passive.length ? group('仅展示', passive, x => `<div class="vol-item">${escapeHtml(x)}</div>`) : '');
    // NFS 导出也属于占用结果，保留其操作范围说明。
    let extraMsgs = "";
    const nfs = d.nfs || { exports: [], active: false };
    if ((nfs.exports || []).length) {
      extraMsgs += `<div class="result-msg warn">⚠️ NFS 导出占用（nfsd 内核持有，lsof/fuser 看不见）：${escapeHtml(nfs.exports.join("、"))}` +
        `（nfsd ${nfs.active ? "运行中" : "未运行，但内核导出仍生效"}）。确认后仅撤销此设备关联路径的导出，并记录原客户端和选项供恢复。</div>`;
    }
    const summary = d.total
      ? ""
      : `<div class="result-msg ok">本次未发现用户态进程占用 ${escapeHtml(mount)}；不代表可安全卸载。</div>`;
    const stoppedN = (st.volscan.stopped || []).length;
    const startBtn = stoppedN
      ? `<button class="btn btn-sm" id="volscan-startlast" title="${escapeHtml(st.volscan.stopped.map(r => r.unit).join('、'))}">▶ 一键启动上次停用（${stoppedN}）</button>` : "";
    body.innerHTML = `
      ${volumeField('volscan-mount', mountOpts)}
      <div class="tool-actions vol-actions"><button class="btn btn-sm btn-primary" id="volscan-stopall" ${d.complete === false ? 'disabled' : ''}>核对停用清单（${actions.length} 项）</button>${startBtn}</div>
      <div class="tool-result" id="volscan-result">${d.complete === false ? `<div class="result-msg err">扫描不完整：${escapeHtml((d.issues || []).join("；"))}。已禁止批量停用。</div>` : ""}${extraMsgs}${summary}${rows}</div>
      ${logPanel()}`;
    body.scrollTop = 0;
    updateHead(sid());
    bindVolScanButtons();
    persist();
  }

  function bindVolScanButtons() {
    const bind = (id, fn) => {
      const el = document.getElementById(id);
      if (el && !el.dataset.bound) {
        el.dataset.bound = "1";
        el.addEventListener("click", fn);
      }
    };
    const mount=document.getElementById("volscan-mount");
    if(mount&&!mount.dataset.bound){mount.dataset.bound="1";mount.addEventListener("change",()=>{
      const st=ensureState(sid());st.volscan.pending=null;st.volscan.probing=false;st.volscan.probeSequence=(st.volscan.probeSequence||0)+1;
      document.getElementById("volscan-stopall").disabled=true;
      const restore = document.getElementById('volscan-startlast'); if (restore) restore.disabled = true;
      showVolResult('<div class="result-msg warn">目标挂载点已改变，请重新扫描后操作。</div>');persist();
    });}
    bind("volscan-stopall", () => requestStopAll());
    bind("volscan-stopall-go", () => executeStopAll());
    bind("volscan-stopall-cancel", () => volscanDetect());
    bind("volscan-startlast", () => startLastStopped());
  }

  function showVolResult(html) {
    const el = document.getElementById("volscan-result");
    if (el) el.innerHTML = html;
    else if (body.querySelector('.tool-empty')) body.innerHTML = `<div id="volscan-result" role="status">${html}</div>`;
  }

  // 关键服务继续显示占用，但从确认清单及最终请求中排除；后台独立校验。
  function buildStopAllList(d) {
    const list = [];
    // 只撤销扫描到的当前卷导出。
    const nfs = d.nfs || { exports: [], active: false };
    if ((nfs.exports || []).length) {
      list.push({ unit: "nfs:exports", kind: "NFS", label: "撤销此卷的 NFS 导出", count: nfs.exports.length });
    }
    (d.services || []).forEach((x) => {
      if (!x.protected && !volumeServiceProtection(x.unit)) list.push({ unit: x.unit, kind: "服务", label: x.unit, count: x.count });
    });
    return list;
  }
  // 确认区单独滚动完整清单，让目标、确认与取消始终在清单外。
  function requestStopAll() {
    const st = ensureState(sid());
    const scan=st.volscan.cache;
    if(st.volscan.busy || !scan || scan.complete===false || scan.mount!==getInputValue("volscan-mount",""))return;
    const list = buildStopAllList(scan);
    const el = document.getElementById("volscan-result");
    if (!el) return;
    const old = document.getElementById("volscan-stopall-banner");
    if (old) old.remove();
    if (!list.length) {
      const tip = document.createElement("div");
      tip.className = "result-msg ok";
      tip.textContent = "当前没有可停用的应用（Docker 容器不在此列，基础服务已排除）。";
      el.insertBefore(tip, el.firstChild);
      persist();
      return;
    }
    st.volscan.pending = {list, scan, token:st.token, until:performance.now()+30000};
    const banner = document.createElement("div");
    banner.id = "volscan-stopall-banner";
    banner.className = "result-msg warn";
    banner.innerHTML = `目标 ${escapeHtml(deviceLabel(sid()))} · ${escapeHtml(scan.mount)}。将停用 ${list.length} 项，已保护的关键服务继续运行。` +
      (list.length > 4 ? '<div class="vol-review-hint">滚动查看完整清单</div>' : '') +
      `<ul tabindex="0" aria-label="待停用清单">${list.map(x=>`<li>${escapeHtml(x.label)}</li>`).join('')}</ul>` +
      `<div class="vol-confirm-actions"><button class="btn btn-sm btn-warn" id="volscan-stopall-go">确认停用（${list.length} 项）</button>` +
      `<button class="btn btn-sm" id="volscan-stopall-cancel">取消</button></div>`;
    el.insertBefore(banner, el.firstChild);
    banner.querySelector(".vol-confirm-actions").scrollIntoView({block:"nearest"});
    persist();
    bindVolScanButtons();
  }
  function setStopAllBanner(html) {
    const b = document.getElementById("volscan-stopall-banner");
    if (b) b.innerHTML = html;
    persist();
  }
  async function executeStopAll() { return volumeBatch("stop"); }
  async function startLastStopped() { return volumeBatch("start"); }
  async function volumeBatch(action) {
    const st=ensureState(sid()), scan=st.volscan.cache;
    const allowed=new Set(buildStopAllList(scan||{}).map(x=>x.unit));
    const pending = st.volscan.pending;
    if (action==='stop' && (!pending || pending.scan!==scan || pending.token!==(meta(sid()).toolToken||'') || pending.until <= performance.now())) {
      st.volscan.pending = null; setStopAllBanner('确认已过期，请重新核对清单。'); return;
    }
    const list=action==="stop" ? pending.list.filter(x=>allowed.has(x.unit)) : [...(st.volscan.stopped||[])].reverse();
    if(!list.length || !scan || scan.mount!==getInputValue('volscan-mount','') || (action==='stop' && scan.complete===false))return;
    const ctx=taskContext("volscan",scan?.mount||"原设备恢复清单",action==="stop"?"批量停用":"批量恢复");if(!ctx)return;
    const errors=[];let count=0;ctx.slot.pending=null;
    ctx.slot.stopped=ctx.slot.stopped||[];
    try{
      for(const [i,x] of list.entries()){
        if(!ctx.valid())break;
        ctx.result({ok:true,msg:`${action==="stop"?"停用":"恢复"} ${i+1}/${list.length}：${x.unit}`});
        try{
          const j=await (await fetch(ctx.url("/api/volume/service")+"&unit="+encodeURIComponent(x.unit)+"&action="+action+"&mount="+encodeURIComponent(scan?.mount||"")+"&scan_id="+encodeURIComponent(scan?.scan_id||""),{method:"POST"})).json();
          if(!ctx.valid())return;
          if(!j.ok)throw new Error(j.message||"操作失败");count++;
          if(action==="stop"&&j.data.changed!==false&&(x.kind==="服务"||x.kind==="NFS")&&!ctx.slot.stopped.some(y=>y.unit===x.unit))ctx.slot.stopped.push(j.data.recovery||x);
          if(action==="start")ctx.slot.stopped=ctx.slot.stopped.filter(y=>y.unit!==x.unit);
        }catch(e){errors.push(x.unit+"："+e.message);}
      }
      if(!ctx.valid())return;
      ctx.slot.summary=`${action==="stop"?"停用":"恢复"}完成：成功 ${count}/${list.length}。`+(errors.length?"失败项："+errors.join("；"):"");
      ctx.result({ok:!errors.length,msg:ctx.slot.summary});
      if(ctx.valid()){
        const j=await (await fetch(ctx.url("/api/volume/occupants")+"&mount="+encodeURIComponent(scan?.mount||"/volume1"))).json();
        if(j.ok && ctx.valid()){ctx.slot.cache=j.data;ctx.slot.stopped=volumeRecovery(j.data);ctx.slot.renderCached=!ctx.visible();ctx.ui(()=>{renderVolScan(j.data);logLine(ctx.slot.summary,errors.length?"err":"ok");});}
      }
    }catch(e){ctx.result({ok:false,msg:e.message});}
    finally{ctx.finish();}
  }

  function getInputValue(id, fallback) {
    const el = document.getElementById(id);
    return el ? el.value.trim() : fallback;
  }

  // =====================================================================
  // 模块 3：BTRFS 平衡（BTRFS Balance，v1.79 新增）
  //   扫描 /volume* btrfs 卷 → fi us 解析（Unallocated/Metadata 风险提示）→
  //   自定义 dusage 单次 / 渐进 10→N（relocate=0 自动 +10）→
  //   nohup 后台运行（关客户端不影响）+ 每 5 分钟轮询 btrfs balance status
  // =====================================================================
  const btrfsPollers = {}; // sid -> setInterval id

  function btrfsStopPoller(s,mount) {
    for(const key of Object.keys(btrfsPollers))if(key.startsWith(s+"|")&&(!mount||key===s+"|"+mount)){clearInterval(btrfsPollers[key]);delete btrfsPollers[key];}
  }

  // 轻量总览与单卷状态轮询独立。
  const btrfsOverviewPollers = {}; // sid -> setInterval id

  function btrfsStopOverviewPoller(s) {
    if (btrfsOverviewPollers[s]) { clearInterval(btrfsOverviewPollers[s]); delete btrfsOverviewPollers[s]; }
  }

  function btrfsStartOverviewPoller(s) {
    btrfsStopOverviewPoller(s);
    // v2.14: 20 秒轻量 watch（等效 watch -n 20）——只刷各卷 balance 进度百分比，
    // 不再做 df / btrfs fi us 等重探测
    btrfsOverviewPollers[s] = setInterval(() => {
      // 仅在 btrfs 模块视图时刷新（避免后台无谓抓取）
      if (balanceVisible(s)) btrfsBalanceWatch(s);
      else btrfsStopOverviewPoller(s);
    }, 20 * 1000);
  }

  // Full scans, the light watch and manual refreshes may finish out of order.
  // Keep fresh health data, but never roll back a newer status on the same mount.
  function mergeBalance(slot, volume, status, readNo) {
    if ((slot.progressNo.get(volume.mount) || 0) > readNo) return;
    slot.progressNo.set(volume.mount, readNo);
    if (!status || status.ok === false || !status.state || status.state === 'unknown') {
      if (slot.prog?.mount === volume.mount && slot.prog.active) {
        slot.prog.active = false;
        if (slot.sel === volume.mount) slot.lastResult = {ok:false,msg:'进度更新失败，已停止自动步进。本轮仍可能运行。'};
      }
      slot.stale.set(volume.mount, status?.msg || '进度更新失败');
      return;
    }
    slot.stale.delete(volume.mount);
    slot.lastSeen.set(volume.mount, new Date().toLocaleTimeString());
    if (status?.state === "none" && volume.balance?.state === "done") return;
    volume.balance = status;
  }

  async function btrfsOverview(s) {
    const st = stateBySid.get(s);
    if (!s || !st) return;
    const slot = st.btrfs;
    if (slot.scanningOverview) { slot.refreshOverview = true; return; }
    const readNo = ++slot.readNo;
    slot.scanningOverview = true;
    try {
      const r = await fetch("/api/btrfs/overview?sid=" + encodeURIComponent(s));
      const j = await r.json();
      if (stateBySid.get(s) !== st) return;
      if (!j.ok || !Array.isArray(j.data?.volumes)) throw new Error(j.message || "总览读取失败");
      const previous = new Map((slot.overviewCache?.volumes || []).map(v => [v.mount, v]));
      slot.overviewCache = j.data;
      for (const volume of slot.overviewCache.volumes) {
        const status = volume.balance;
        const old = previous.get(volume.mount);
        if (old && old.device !== volume.device) {
          if (slot.sel === volume.mount) slot.sel = slot.infoCache = slot.lastResult = null;
          slot.drafts.delete(volume.mount);
          if (slot.prog?.mount === volume.mount) slot.prog.active = false;
          delete slot.jobs[volume.mount]; btrfsStopPoller(s, volume.mount);
        }
        volume.balance = old?.device === volume.device ? old?.balance : undefined;
        mergeBalance(slot, volume, status, readNo);
      }
      for (const mount of previous.keys()) if (!slot.overviewCache.volumes.some(v => v.mount === mount)) {
        if (slot.prog?.mount === mount) slot.prog.active = false;
        slot.drafts.delete(mount); delete slot.jobs[mount]; btrfsStopPoller(s, mount);
      }
      if (slot.sel && !slot.overviewCache.volumes?.some(v => v.mount === slot.sel)) {
        slot.sel = slot.infoCache = slot.lastResult = null;
      }
      if (s === sid() && st.module === "btrfs") {
        renderBtrfsOverview();
        updateHead(s);
        persist();
      }
    } catch (e) {
      if (stateBySid.get(s) === st) failWatch(s, st, readNo);
      if (stateBySid.get(s) === st && s === sid() && st.module === "btrfs" && !slot.overviewCache)
        btrfsShowResult({ok:false, msg:"总览读取失败：" + e.message});
    } finally {
      slot.scanningOverview = false;
      if (slot.refreshOverview && stateBySid.get(s) === st) {
        slot.refreshOverview = false;
        btrfsOverview(s);
      }
    }
  }

  // v1.81：健康徽标
  function btrfsHealthBadge(h) {
    if (h === "urgent") return `<span class="bf-badge urgent">${btduIcon("warn")}紧急</span>`;
    if (h === "advise") return `<span class="bf-badge advise">${btduIcon("balance")}建议平衡</span>`;
    if (h !== "ok") return `<span class="bf-badge advise">${btduIcon("confirm")}未知</span>`;
    return `<span class="bf-badge ok">${btduIcon("healthy")}正常</span>`;
  }

  // v1.82：当前选中卷（状态优先，DOM 兜底）
  function btrfsMount() {
    const st = ensureState(sid());
    if (st && st.btrfs && st.btrfs.sel) return st.btrfs.sel;
    const el = document.getElementById("btrfs-mount");
    return el ? el.value : "";
  }

  let armed = null;
  const balanceVisible = s => sid() === s && stateBySid.get(s)?.module === 'btrfs' && !body.parentElement.hidden && !document.hidden && !document.body.classList.contains('details-collapsed');
  function disarm() {
    if (!armed) return;
    clearTimeout(armed.timer);
    armed.button.textContent = armed.label;
    armed.button.removeAttribute('data-armed');
    armed = null;
  }
  function retireConfirmation() {
    if (!renderedState) return;
    renderedState.recovery.checked = {};
    renderedState.volscan.pending = null;
    renderedState.wake.pending = null;
    body.querySelector('#volscan-stopall-banner')?.remove();
    body.querySelector('#snap-confirm')?.parentElement?.remove();
  }
  function paneChanged() {
    disarm();
    if (renderedModule === 'snapshot') watchCow(true);
    if (body.parentElement.hidden || document.hidden || document.body.classList.contains('details-collapsed')) {
      retireConfirmation();
      if (renderedModule === 'recovery') paintRecovery(renderedState.recovery);
      if (renderedModule === 'wake') paintWake(renderedSid,renderedState);
    }
    const s = sid(), st = stateBySid.get(s);
    if (!balanceVisible(s)) { btrfsStopOverviewPoller(s); return; }
    if (st.btrfs.overviewCache) { btrfsBalanceWatch(s); btrfsStartOverviewPoller(s); }
  }
  document.addEventListener('visibilitychange', paneChanged);
  // Observe the final collapsed state after the button's own click handler.
  document.addEventListener('click', event => {
    if (event.target.closest('#btn-toggle-details')) paneChanged();
  });
  window.addEventListener('blur', disarm);
  body.addEventListener('input', disarm);
  body.addEventListener('toggle', e => { if (!e.target.open && e.target.contains(armed?.button || null)) disarm(); }, true);
  function rememberDraft(slot) {
    const ops = body.querySelector('#btrfs-ops');
    if (!slot.sel || ops?.dataset.mount !== slot.sel) return;
    const fields = {};
    for (const el of ops.querySelectorAll('input')) fields[el.id] = el.type === 'checkbox' ? el.checked : el.value;
    slot.drafts.set(slot.sel, {fields, progressive: !ops.querySelector('#btrfs-prog-panel').hidden});
  }
  function renderBtrfsOverview() {
    const health = document.getElementById('btrfs-health');
    if (!health) return;
    const slot = ensureState(sid()).btrfs, vols = slot.overviewCache?.volumes || [];
    const ops = document.getElementById('btrfs-ops');
    if (ops.dataset.mount !== (slot.sel || '')) {
      disarm();
      renderBtrfsOps(); btrfsShowResult(slot.lastResult);
    }
    health.innerHTML = vols.map(v => `<button type="button" data-mount="${escapeHtml(v.mount)}" class="bf-vol-card ${v.mount===slot.sel?'sel':''}" aria-pressed="${v.mount===slot.sel}">
      <span class="bf-device">${btduIcon('drive')}<span><b>存储空间 ${escapeHtml(String(v.num))}</b><small>${escapeHtml(v.mount)}</small></span></span>
      ${v.health==='ok'?'':btrfsHealthBadge(v.health)}
      <span class="bf-used">已用 ${escapeHtml(v.used || '—')} / ${escapeHtml(v.size || '—')}</span>
      ${v.health_msg ? `<span class="bf-vol-msg">${escapeHtml(v.health_msg)}</span>` : ''}</button>`).join('') || '<div class="tool-empty-sm">'+(slot.overviewCache?'未发现 Btrfs 存储卷':'正在读取存储卷…')+'</div>';
    for (const card of health.querySelectorAll('.bf-vol-card')) card.onclick = () => {
      if (slot.busy || slot.sel === card.dataset.mount || !card.isConnected) return;
      disarm(); rememberDraft(slot);
      slot.sel = card.dataset.mount; slot.lastResult = slot.infoCache = null;
      renderBtrfsOverview(); persist();
    };
    renderBtrfsProgress(vols);
  }

  // v2.14: 底部「Balance 进度」卡独立渲染（watch 只刷新这一块，不重绘健康卡）
  function renderBtrfsProgress(vols) {
    const progEl = document.getElementById("btrfs-progress");
    if (!progEl) return;
    if (!vols || !vols.length) {
      progEl.innerHTML = '<div class="tool-empty-sm">暂无 balance 状态数据。</div>';
      return;
    }
    const slot = ensureState(sid()).btrfs;
    progEl.innerHTML = vols.map((v) => {
      const b = v.balance || {};
      let inner;
      if (b.state === "running" || b.state === "active" || b.state === "paused") {
        const p = b.progress;
        const label = b.state === "paused" ? "已暂停" : "平衡中";
        inner = p
          ? `<div class="bf-prog-bar"><div class="bf-prog-fill" style="width:${p.pct}%"></div></div>`
            + `<div class="bf-prog-txt">${label} ${p.pct}%（${p.done} / 约 ${p.total} 块）</div>`
          : `<div class="bf-prog-txt">${label}…</div>`;
      } else if (b.state === "done") {
        inner = `<div class="bf-prog-txt ok">已完成（已迁移 ${b.relocated || 0} / ${b.chunks || 0} 块）</div>`;
      } else if (b.state === "starting") {
        inner = '<div class="bf-prog-txt">等待任务启动…</div>';
      } else if (b.state === 'cancelling' || b.state === 'cancelled') {
        inner = `<div class="bf-prog-txt">${b.state === 'cancelling'?'正在确认取消结果…':'已取消'}</div>`;
      } else if (b.state === "unknown") {
        inner = '<div class="bf-prog-txt">状态暂时未知，请刷新确认</div>';
      } else if (b.state === "error") {
        inner = `<div class="bf-prog-txt err">⚠️ 异常结束：${escapeHtml(b.text || "详见日志区")}</div>`;
      } else {
        inner = '<div class="bf-prog-txt">无任务</div>';
      }
      const stale = slot.stale.has(v.mount);
      const since = slot.lastSeen.get(v.mount);
      return `<div class="bf-prog-row" ${slot.sel && slot.sel !== v.mount ? "hidden" : ""}><div class="bf-prog-name">${slot.sel ? (stale?'上次进度':'当前进度') : '存储空间 '+escapeHtml(String(v.num))}</div>${!b.state && stale?'':inner}
        ${stale?`<div class="bf-stale" role="alert">更新失败，${since?'显示 '+escapeHtml(since)+' 的进度':'当前状态未知'}</div>`:''}</div>`;
    }).join("");
    syncBalanceActions(slot);
  }
  function failWatch(s, st, readNo) {
    const slot = st.btrfs, volumes = slot.overviewCache?.volumes || [];
    for (const volume of volumes) mergeBalance(slot, volume, null, readNo);
    if (s === sid() && st.module === 'btrfs') { disarm(); renderBtrfsProgress(volumes); btrfsShowResult(slot.lastResult); }
  }

  // v2.14: 20 秒轻量 watch——只拉各卷 balance 状态与百分比，合并进缓存后单刷进度卡
  async function btrfsBalanceWatch(s) {
    const st = stateBySid.get(s);
    if (!s || !st || st.btrfs.watching) return;
    const slot = st.btrfs, readNo = ++slot.readNo;
    slot.watching = true;
    try {
      const r = await fetch("/api/btrfs/balance/overview?sid=" + encodeURIComponent(s));
      const j = await r.json();
      if (stateBySid.get(s) !== st) return;
      if (!j.ok || !Array.isArray(j.data?.volumes)) throw new Error('进度读取失败');
      const volumes = slot.overviewCache?.volumes || [];
      for (const volume of volumes) {
        const status = j.data.volumes.find(v => v.mount === volume.mount);
        mergeBalance(slot, volume, status?.balance || status, readNo);
      }
      if (s === sid() && st.module === 'btrfs') {renderBtrfsProgress(volumes); if (slot.lastResult) btrfsShowResult(slot.lastResult);}
    } catch { if (stateBySid.get(s) === st) failWatch(s, st, readNo); }
    finally { slot.watching = false; }
  }

  function renderBtrfsOps() {
    const ops = document.getElementById('btrfs-ops'), slot = ensureState(sid()).btrfs;
    if (!ops) return;
    ops.dataset.mount = slot.sel || '';
    if (!slot.sel) { ops.replaceChildren(); return; }
    const draft = slot.drafts.get(slot.sel);
    const input = (id, val, label, min=0) => `<label>${label}<input type="number" autocomplete="off" id="btrfs-${id}" min="${min}" max="100" step="1" value="${val}"></label>`;
    const metaBox = prefix => `<label class="bf-ck"><input type="checkbox" id="btrfs-${prefix}musage"> 元数据</label>`;
    ops.innerHTML = `<div class="bf-links"><button class="btn btn-sm" id="btrfs-info-btn" aria-controls="btrfs-volume-info" aria-expanded="false">${btduIcon('down')} <span>用量详情</span></button><button class="btn btn-sm" id="btrfs-status-btn">${btduIcon('refresh')} 刷新进度</button></div>
      <div class="tool-info" id="btrfs-volume-info" aria-live="polite"></div>
      <div class="bf-modes"><button id="btrfs-single">单次平衡</button><button id="btrfs-prog">渐进平衡</button></div>
      <div id="bf-single-panel"><div class="bf-fields">${input('dusage',10,'dusage (%)')}${metaBox('')}</div>
        <button class="btn btn-primary" id="btrfs-start">开始单次平衡</button></div>
      <div id="btrfs-prog-panel" hidden><div class="bf-fields">${input('prog-start',0,'起点 (%)')}${input('prog-end',10,'终点 (%)')}${input('prog-step',5,'步长',1)}</div>
        ${metaBox('prog-')}<p class="bf-note">每轮结束后自动步进，后续轮次需保持连接。</p>
        <button class="btn btn-primary" id="btrfs-prog-go">开始渐进平衡</button></div>
      <div id="bf-invalid" role="alert"></div><div id="bf-chain"></div>
      <div id="bf-cancel-row"><button class="btn btn-warn" id="btrfs-cancel">取消当前任务</button></div>
      <details class="bf-extra"><summary>高级操作 · 全量平衡</summary><p>全量平衡可能持续数小时。请先确认工作空间和目标卷。</p><button class="btn btn-warn" id="btrfs-full">全量平衡</button></details>`;
    for (const el of ops.querySelectorAll('input')) {
      const val = draft?.fields[el.id];
      if (val != null) el[el.type==='checkbox'?'checked':'value'] = val;
    }
    paintBtrfsInfo(slot);
    setBalanceMode(!!draft?.progressive);
    rebind();
  }
  function setBalanceMode(progressive) {
    disarm();
    document.getElementById('bf-single-panel').hidden = progressive;
    document.getElementById('btrfs-prog-panel').hidden = !progressive;
    document.getElementById('btrfs-single').setAttribute('aria-pressed', String(!progressive));
    document.getElementById('btrfs-prog').setAttribute('aria-pressed', String(progressive));
    document.getElementById('bf-invalid').textContent = '';
  }
  function syncBalanceActions(slot) {
    const ops = body.querySelector('#btrfs-ops');
    if (!slot.sel || !ops?.querySelector('#btrfs-start')) return;
    const v = slot.overviewCache?.volumes.find(x=>x.mount===slot.sel), b = v?.balance;
    const stale = slot.stale.has(slot.sel) || !b || !!slot.scanFailed || !!slot.probing;
    const active = ['running','starting','cancelling','paused','active'].includes(b?.state);
    const prog = slot.prog, own = prog?.active && prog.mount === slot.sel;
    const locked = stale || slot.busy || active || !!prog?.active || !['none','done','error','cancelled'].includes(b?.state);
    for (const id of ['btrfs-start','btrfs-prog-go','btrfs-full']) ops.querySelector('#'+id).disabled = locked;
    if (armed?.st?.btrfs === slot && ((locked && armed.kind === 'full') || (armed.kind === 'cancel' && (stale || !active || armed.job !== b?.task_id)))) disarm();
    const query = ops.querySelector('#btrfs-status-btn');
    query.textContent = slot.scanFailed ? '需重新扫描' : stale ? '重新查询进度' : '刷新进度';
    query.disabled = !!slot.scanFailed || !!slot.busy || !!slot.polling?.[slot.sel];
    ops.classList.toggle('bf-tracking', !!(active || stale));
    const cancel = ops.querySelector('#btrfs-cancel');
    cancel.parentElement.hidden = !active;
    cancel.disabled = stale || slot.busy || b?.state === 'cancelling' || !b?.task_id || slot.jobs[slot.sel] !== b.task_id;
    const unowned = active && !stale && (!b.task_id || slot.jobs[slot.sel] !== b.task_id);
    cancel.title = unowned ? '仅可取消已确认身份的本会话任务' : '';
    if (!cancel.hasAttribute('data-armed')) cancel.textContent = unowned ? '其他任务 · 仅查看进度' : b?.state === 'cancelling' ? '正在确认取消结果…' : '取消当前任务';
    ops.querySelector('#bf-chain').innerHTML = own ? `<p>渐进平衡 · 当前 ${prog.cur}% / 目标 ${prog.end}%</p><button class="btn btn-sm" id="btrfs-prog-stop">停止自动步进</button>` : '';
  }
  function balanceNumber(id, label, min=0) {
    const el = document.getElementById('btrfs-'+id), val = el.value;
    if (/^[0-9]{1,3}$/.test(val) && +val >= min && +val <= 100) return +val;
    document.getElementById('bf-invalid').textContent = `${label}须为 ${min}–100 的整数`;
    el.focus(); return null;
  }

  function btrfsLog(msg, cls) {
    // 轮询回调可能在其他模块视图触发，仅当正处于 btrfs 模块时才写日志区
    if (sid() && ensureState(sid()).module === "btrfs") logLine(msg, cls);
  }

  function btrfsShowResult(obj) {
    const st = ensureState(sid());
    if (st && st.btrfs) st.btrfs.lastResult = obj || null;
    const el = document.getElementById("btrfs-result");
    if (!el) return;
    if (!obj) { el.replaceChildren(); return; }
    const steps = (obj.steps || []).map((x) => "• " + escapeHtml(x)).join("<br/>");
    el.innerHTML = `<div class="result-msg ${obj.ok ? "ok" : "err"}">${escapeHtml(obj.msg || "")}</div>`
      + (steps ? `<div class="result-steps">${steps}</div>` : "");
    // v1.82：不再 scrollIntoView——结果区在页面下方，主动滚动会打断当前操作视图
  }

  async function btrfsDetect() {
    const s = sid();
    if (!s) {
      clearLog();
      logLine("请先在左侧选择一个已连接的会话。", "err");
      persist();
      return;
    }
    disarm(); persist();
    const slot = ensureState(s).btrfs;
    slot.infoCache = null;
    paintBtrfsInfo(slot);
    const probe = beginProbe(s, "btrfs");
    paintTask();
    clearLog();
    clearBanner();
    logLine("正在扫描 /volume* 下的 BTRFS 挂载点…", "info");
    persist();
    try {
      const r = await fetch("/api/btrfs/scan?sid=" + encodeURIComponent(s));
      const j = await r.json();
      if (!j.ok) throw new Error(j.message || "扫描失败");
      if (!probe.apply(j.data || {})) return;
    } catch (e) {
      if (!probe.fail(e)) return;
    }
    persist();
  }

  function btrfsInfoHtml(u, overviewWarning) {
    const row = (k, v, cls) =>
      `<div class="bc-kv"><span class="k">${escapeHtml(k)}</span><span class="v ${cls || ""}">${escapeHtml(v)}</span></div>`;
    let html = `<div class="bc-dev-card"><div class="bc-dev-title">btrfs fi usage — ${escapeHtml(u.mount)}</div>`;
    if (u.data) {
      html += row("Data", `${u.data.used_h} / ${u.data.size_h}（${u.data.pct}%）`,
        u.data.pct < 90 ? "warn" : "ok");
    }
    if (u.metadata) {
      html += row("Metadata", `${u.metadata.used_h} / ${u.metadata.size_h}（${u.metadata.pct}%）`,
        u.metadata.pct > 80 ? "warn" : "ok");
    }
    html += row("Unallocated", u.unalloc_h || "—", "ok");
    for (const warning of u.warnings || []) {
      if (!overviewWarning?.includes(warning)) html += `<div class="bf-vol-msg">${escapeHtml(warning)}</div>`;
    }
    html += "</div>";
    return html;
  }

  function renderBtrfs(d, restored = false) {
    const st = ensureState(sid());
    body.innerHTML = `<section class="bf-summary"><div id="btrfs-health"></div>
        <div id="btrfs-progress" role="status"></div></section>
      <div id="btrfs-ops"></div><div class="tool-result" id="btrfs-result"></div>
      ${logPanel(st.btrfs.logs, false)}`;
    const stB = ensureState(sid());
    if (stB && stB.btrfs && stB.btrfs.lastResult) btrfsShowResult(stB.btrfs.lastResult);
    // v1.81：先渲染缓存总览，再拉最新数据并启动轻量轮询；操作面板按选中态联动
    renderBtrfsOps();
    renderBtrfsOverview();
    if (!restored || !st.btrfs.overviewCache) btrfsOverview(sid());
    if (balanceVisible(sid())) btrfsStartOverviewPoller(sid());
  }

  function paintBtrfsInfo(slot) {
    const btn = body.querySelector('#btrfs-info-btn'), panel = body.querySelector('#btrfs-volume-info');
    if (!btn || !panel) return;
    const info = slot.infoCache;
    btn.setAttribute('aria-expanded', String(!!info));
    btn.querySelector('span').textContent = info ? '收起详情' : '用量详情';
    if (!info) panel.replaceChildren();
    else if (info.data) {
      const volume = slot.overviewCache?.volumes.find(v => v.mount === info.mount);
      panel.innerHTML = btrfsInfoHtml(info.data, volume?.health_msg);
    } else panel.textContent = info.error || '正在读取空间用量…';
  }

  async function btrfsInfo() {
    const s = sid(), st = stateBySid.get(s), slot = st?.btrfs, mount = slot?.sel;
    if (!mount || st.module !== 'btrfs') return;
    disarm();
    if (slot.infoCache) {
      slot.infoCache = null;
      paintBtrfsInfo(slot);
      return;
    }
    // This disclosure is a read, not a balance task. Closing it retires just this request.
    const info = slot.infoCache = {mount};
    paintBtrfsInfo(slot);
    try {
      const query = new URLSearchParams({sid:s, mount});
      const j = await (await fetch('/api/btrfs/info?' + query, {method:'GET'})).json();
      if (!j.ok) throw new Error(j.message || '读取失败');
      if (j.data?.mount !== mount) throw new Error('目标存储卷已变化，请重新扫描');
      info.data = j.data;
    } catch (e) { info.error = '读取失败：' + e.message; }
    if (stateBySid.get(s) !== st || slot.infoCache !== info || slot.sel !== mount || st.token !== (meta(s).toolToken || '')) return;
    if (sid() === s && st.module === 'btrfs') paintBtrfsInfo(slot);
  }
  async function btrfsStart(mode) {
    const mount=btrfsMount(),st=ensureState(sid());
    if(!mount){btrfsShowResult({ok:false,msg:"请先选择目标存储卷"});return;}
    const slot = st.btrfs;
    if (slot.busy || slot.prog?.active || slot.stale.has(mount) || !balanceVisible(sid()) || st.token !== (meta(sid()).toolToken || '')) return;
    document.getElementById('bf-invalid').textContent = '';
    if (mode === 'progressive') {
      const start = balanceNumber('prog-start','起点'); if (start == null) return;
      const end = balanceNumber('prog-end','终点'); if (end == null) return;
      const step = balanceNumber('prog-step','步长',1); if (step == null) return;
      if (start > end) { document.getElementById('bf-invalid').textContent = '起点不能大于终点'; return; }
      const musage = document.getElementById('btrfs-prog-musage').checked;
      slot.prog = {active:true, start, end, step, cur:start, mount, musage};
      return balanceStart(sid(),mount,start,musage,false,true);
    }
    const full = mode === 'full', dusage = full ? 100 : balanceNumber('dusage','dusage');
    if (dusage == null) return;
    await balanceStart(sid(), mount, dusage, !full && document.getElementById('btrfs-musage').checked, full, false);
  }
  async function balanceStart(s,mount,dusage,musage,full,progressive) {
    // Background rounds must not create a task on whichever NAS is currently selected.
    const st=stateBySid.get(s);if(!st)return;
    const token=st.token;
    const volume = st.btrfs.overviewCache?.volumes.find(v=>v.mount===mount);
    if(st.btrfs.busy || st.btrfs.probing || !volume || !['none','done','error','cancelled'].includes(volume.balance?.state) || st.btrfs.scanFailed || st.btrfs.stale.has(mount)) {
      if (progressive) st.btrfs.prog.active = false;
      return;
    }
    if (armed?.st === st) disarm();
    st.btrfs.busy=true;
    const valid=()=>stateBySid.get(s)===st&&(meta(s).toolToken||"")===token;
    const visible=()=>valid()&&sid()===s&&st.module==="btrfs"&&st.btrfs.sel===mount;
    st.btrfs.task={id:crypto.randomUUID(),device:deviceLabel(s),target:mount,operation:progressive?"渐进平衡":"启动平衡",started:Date.now(),status:"正在提交"};
    if(visible())paintTask();
    const result=obj=>{if(!valid()||st.btrfs.sel!==mount)return;st.btrfs.lastResult=obj;if(visible()){btrfsShowResult(obj);persist();}};
    try {
      const j=await (await fetch("/api/btrfs/balance/start?sid="+encodeURIComponent(s)+"&token="+encodeURIComponent(token)+"&mount="+encodeURIComponent(mount)+"&device="+encodeURIComponent(volume.device || "")+"&dusage="+dusage+(musage?"&musage=1":"")+(full?"&full=1":""),{method:"POST"})).json();
      if(!j.ok)throw new Error(j.message||"启动失败");
      if(!valid())return;
      if(!j.data?.task_id) throw new Error("未收到任务编号，请重新扫描确认状态");
      st.btrfs.jobs=st.btrfs.jobs||{};st.btrfs.jobs[mount]=j.data.task_id;
      st.btrfs.task.status="NAS 本轮执行中";
      updateBalanceProgress(s, st, mount, {state:"starting",task_id:j.data.task_id});
      if(visible())btrfsLog(`${mount} · balance 已启动。${full?"全量平衡":`dusage=${dusage}${musage?"，包含元数据":""}`}`,"ok");
      btrfsStartPoller(s,mount,progressive?20000:60000);
      const job = j.data.task_id;
      setTimeout(()=>{if(valid() && st.btrfs.jobs[mount]===job)btrfsPollFor(s,mount);},3000);
    } catch(e) {
      if(st.btrfs.prog?.mount===mount)st.btrfs.prog.active=null;
      st.btrfs.task.status="失败／待核实";
      result({ok:false,msg:e.message});
    } finally {st.btrfs.busy=false;if(visible()){paintTask();persist();}}
  }

  // Confirmation belongs only to this live button, never to a session draft.
  function confirmBalance(kind) {
    const s = sid(), st = stateBySid.get(s), slot = st?.btrfs, mount = slot?.sel;
    const vol = slot?.overviewCache?.volumes.find(v=>v.mount===mount);
    const button = document.getElementById('btrfs-'+kind);
    if (!balanceVisible(s) || !vol || !button || button.disabled || slot.busy || slot.stale.has(mount) || st.token !== (meta(s).toolToken || '')) return;
    const job = slot.jobs[mount];
    const ok = armed && armed.kind === kind && armed.button === button && armed.st === st && armed.mount === mount &&
      armed.device === vol.device && armed.job === job && performance.now() < armed.until;
    disarm();
    if (ok) return kind === 'full' ? btrfsStart('full') : btrfsCancel();
    armed = {kind, button, label:button.textContent, job, st, mount, device:vol.device, until:performance.now()+6000, timer:setTimeout(disarm,6000)};
    button.dataset.armed='1'; button.textContent = `再次点击确认${kind==='full'?'全量平衡':'取消'} · ${mount}`;
  }
  body.addEventListener('click', e => {
    if (!e.target.closest('#btrfs-prog-stop')) return;
    const slot = stateBySid.get(sid())?.btrfs;
    if (slot?.prog?.mount !== slot?.sel) return;
    slot.prog.active = false;
    btrfsShowResult({ok:true,msg:'已停止自动步进，本轮仍在 NAS 执行。'});
    syncBalanceActions(slot); persist();
  });

  function updateBalanceProgress(s, st, mount, status, readNo = ++st.btrfs.readNo) {
    const slot = st.btrfs;
    const volumes = slot.overviewCache?.volumes || [];
    const volume = volumes.find(v => v.mount === mount);
    if (volume) mergeBalance(slot, volume, status, readNo);
    if (slot.sel === mount) slot.lastResult = null;
    if (s !== sid() || st.module !== "btrfs") return;
    if (slot.sel === mount) btrfsShowResult(null);
    renderBtrfsProgress(volumes);
  }

  async function btrfsPollFor(s, mount) {
    const expected=stateBySid.get(s);if(!expected)return;
    expected.btrfs.polling=expected.btrfs.polling||{};
    if(expected.btrfs.polling[mount])return;
    expected.btrfs.polling[mount]=true;
    if (s === sid() && expected.module === 'btrfs') syncBalanceActions(expected.btrfs);
    const readNo = ++expected.btrfs.readNo, job = expected.btrfs.jobs?.[mount];
    const valid=()=>stateBySid.get(s)===expected&&(meta(s).toolToken||"")===expected.token && expected.btrfs.jobs?.[mount] === job;
    const ui = (fn) => { if(valid()&&s===sid()&&expected.module==="btrfs"&&expected.btrfs.sel===mount)fn(); };
    try {
      const r = await fetch("/api/btrfs/balance/status?sid=" + encodeURIComponent(s)
        + "&mount=" + encodeURIComponent(mount));
      const j = await r.json();
      if (!j.ok) throw new Error(j.message || "查询失败");
      const d = j.data || {};
      if(!valid())return;
      const st=expected;
      if ((st.btrfs.progressNo.get(mount) || 0) > readNo) return;
      if (job && job !== d.task_id) {
        btrfsStopPoller(s, mount);
        if (st.btrfs.prog?.mount === mount) st.btrfs.prog.active = false;
        updateBalanceProgress(s, st, mount, d, readNo);
        if (st.btrfs.sel === mount) st.btrfs.lastResult = {ok:false,msg:'任务身份改变，已停止自动步进，请重新扫描。'};
        ui(()=>btrfsShowResult(st.btrfs.lastResult));
        delete st.btrfs.jobs[mount];
        return;
      }
      if (!d.state || d.state==='unknown') throw new Error('任务状态未知');
      updateBalanceProgress(s, st, mount, d, readNo);
      if (d.state === "done") {
        btrfsStopPoller(s,mount);
        // v2.14: 渐进链——区间步进，跑到结束值为止；不以 relocate 0 判断停止
        if (st.btrfs.prog && st.btrfs.prog.mount===mount && st.btrfs.prog.active && typeof st.btrfs.prog.end === "number") {
          const p = st.btrfs.prog;
          if (p.cur < p.end) {
            const prev = p.cur;
            const next = Math.min(prev + p.step, p.end);
            p.cur = next;
            ui(() => btrfsLog(`【渐进平衡】dusage=${prev} 轮完成，步进到 ${next}。`, "info"));
            balanceStart(s, mount, next, p.musage, false, true);
          } else {
            p.active = null;
            ui(() => btrfsLog(`【渐进平衡】完成：区间 ${p.start}-${p.end} 已全部跑完。`, "ok"));
          }
        } else {
          ui(() => btrfsLog("balance 已完成。", "ok"));
        }
      } else if (["error","cancelled","none"].includes(d.state)) {
        btrfsStopPoller(s,mount);
        if (st.btrfs.prog?.mount === mount) st.btrfs.prog.active = null;
        if (d.state === 'error') ui(() => btrfsLog("平衡异常结束，请查看平衡进度。", "err"));
      }
    } catch (e) {
      if (!valid()) return;
      if ((expected.btrfs.progressNo.get(mount) || 0) > readNo) return;
      const volume = expected.btrfs.overviewCache?.volumes.find(v=>v.mount===mount);
      const prog = expected.btrfs.prog;
      const stopped = prog?.mount === mount && prog.active;
      if (volume) mergeBalance(expected.btrfs, volume, null, readNo);
      if (stopped) prog.active = null;
      const msg = stopped ? "状态查询失败，自动步进已停止：" : "状态查询失败：";
      if (expected.btrfs.sel === mount) expected.btrfs.lastResult = {ok:false, msg:msg + e.message};
      ui(() => btrfsShowResult(expected.btrfs.lastResult));
    } finally {
      expected.btrfs.polling[mount]=false;
      if (stateBySid.get(s) === expected && sid() === s && expected.module === 'btrfs') {
        renderBtrfsProgress(expected.btrfs.overviewCache?.volumes);
      }
    }
    if(valid()&&s===sid())persist();
  }

  function btrfsPoll() {
    const s = sid();
    const mount = btrfsMount();
    if (!s || !mount) return;
    btrfsPollFor(s, mount);
  }

  function btrfsStartPoller(s, mount, interval) {
    btrfsStopPoller(s,mount);
    // 渐进链 20 秒，单次/全量 60 秒，取消后 5 秒确认最终状态。
    btrfsPollers[s+"|"+mount] = setInterval(() => btrfsPollFor(s, mount), interval || 5 * 60 * 1000);
  }

  async function btrfsCancel() {
    const mount=btrfsMount(),ctx=taskContext("btrfs",mount,"取消平衡");if(!ctx)return;
    // Cancel automatic continuation before waiting for the remote cancel command.
    if(ctx.slot.prog?.mount===mount)ctx.slot.prog.active=null;
    try{
      const id = ctx.slot.jobs[mount];
      if (!id) return;
      const j = await (await fetch(ctx.url('/api/btrfs/balance/cancel')+'&mount='+encodeURIComponent(mount)+'&task_id='+encodeURIComponent(id),{method:'POST'})).json();
      if (!ctx.valid() || ctx.slot.jobs[mount] !== id) return;
      if (j.data?.task_id === id && j.data.state) {
        // A refused early cancel can still carry an authoritative starting state.
        updateBalanceProgress(ctx.s,ctx.st,mount,{...j.data,ok:true});
      }
      ctx.result({ok:j.ok,msg:j.message || j.data?.msg || '请重新查询当前状态'});
    } catch(e){ctx.result({ok:false,msg:e.message});}
    finally {
      ctx.finish();
      if (ctx.valid() && ctx.slot.jobs[mount]) btrfsStartPoller(ctx.s,mount,5000);
    }
  }

  // =====================================================================
  // 事件绑定
  // =====================================================================
  function rebind() {
    // ---- 快照模块 ----
    document.getElementById("snap-confirm")?.parentElement?.remove();
    bindVgChange();
    const create = document.getElementById("snap-create");
    if (create && !create.dataset.bound) {
      create.dataset.bound = "1";
      create.addEventListener("click", () => createSnapshot());
    }
    document.querySelectorAll("[data-action='snap-delete']").forEach((btn) => {
      if (!btn.dataset.bound) {
        btn.dataset.bound = "1";
        btn.addEventListener("click", () => deleteSnapshot(btn.dataset.vg, btn.dataset.snap));
      }
    });
    document.querySelectorAll("[data-action='snap-restore']").forEach((btn) => {
      if (!btn.dataset.bound) {
        btn.dataset.bound = "1";
        btn.addEventListener("click", () => restoreSnapshot(btn.dataset.vg, btn.dataset.snap));
      }
    });
    // ---- BTRFS 平衡模块（v1.79） ----
    const btrfsBtn = (id, fn) => {
      const el = document.getElementById(id);
      if (el && !el.dataset.bound) {
        el.dataset.bound = "1";
        el.addEventListener("click", fn);
      }
    };
    btrfsBtn("btrfs-info-btn", () => btrfsInfo());
    btrfsBtn("btrfs-start", () => btrfsStart("manual"));
    btrfsBtn('btrfs-single', () => {setBalanceMode(false); persist();});
    btrfsBtn('btrfs-prog', () => {setBalanceMode(true); persist();});
    btrfsBtn('btrfs-prog-go', () => btrfsStart('progressive'));
    btrfsBtn("btrfs-status-btn", btrfsPoll);
    btrfsBtn("btrfs-cancel", () => confirmBalance('cancel'));
    btrfsBtn("btrfs-full", () => confirmBalance('full'));
    btrfsBtn("btdu-install", btduInstall);
    const btduMount = document.getElementById('btdu-mount');
    if (btduMount) btduMount.onchange = () => { updateBtduSelection(); persist(); };
    btrfsBtn("btdu-copy", async () => {
      const s = sid(), st = ensureState(s), command = btduCommand();
      if (!command) return;
      const visible = () => stateBySid.get(s) === st && sid() === s && st.module === 'btdu' && (meta(s).toolToken || '') === st.token;
      try {
        if (!await Status.copyText(command)) throw new Error('复制失败，请重试');
        if (visible()) toolToast('复制成功', '', 'ok', 3000, {compact:true});
      } catch (e) { if (visible()) toolToast('复制失败', e.message, 'err', 4000); }
    });
    // ---- 卷占用扫描模块（v2.00：统一走 bindVolScanButtons） ----
    bindVolScanButtons();
    paintTask();
  }

  // 头部「返回模块列表」按钮（静态 DOM，绑定一次即可）
  if (headBack && !headBack.dataset.bound) {
    headBack.dataset.bound = "1";
    headBack.addEventListener("click", () => renderModuleList(sid()));
  }

  const recoveryStates = new Map(Object.entries({
    online: ['good', '✓', '正常'], clean: ['good', '✓', '无需回写'],
    eligible: ['attention', '!', '待回写'], starting: ['active', '…', '准备中'],
    flushing: ['active', '↻', '回写中'], mounted: ['good', '✓', '已挂载'],
    unmounted: ['neutral', '−', '已卸载'], removing: ['attention', '…', '删除中'],
    manual_mount: ['attention', '!', '待手动挂载'], done: ['good', '✓', '已恢复'], blocked: ['error', '!', '任务已停止'],
    abnormal: ['error', '!', '状态异常'], scanning: ['active', '↻', '扫描中'],
    empty: ['neutral', '−', '无缓存卷'], failed: ['error', '!', '请求失败'],
  }));

  function recoveryHeading(name, state) {
    const [tone, icon, label] = recoveryStates.get(state) || recoveryStates.get('abnormal');
    return `<div class="rc-heading"><h3>${escapeHtml(name)}</h3><span role="status" class="rc-badge rc-${tone}"><i aria-hidden="true">${icon}</i>${label}</span></div>`;
  }

  function recoveryMetrics(label, dirty, device) {
    if (!label && !device) return '';
    const parts = /^(\d+(?:\.\d+)?)([kKMGTPE]?)$/.exec(dirty || '');
    const value = parts ? `${parts[1]} <small>${parts[2] || 'B'}</small>` : '—';
    return `<div class="rc-metrics">${label ? `<div><span>${label}</span><strong>${value}</strong></div>` : ''}
      ${device ? `<div><span>当前设备</span><code>${escapeHtml(device)}</code></div>` : ''}</div>`;
  }

  function recoveryDetails(record, slot) {
    const fields = [['配置来源', record.device_only ? '现场 LVM 与 bcache 超级块' : record.from_backup ? '已用现场设备核对数据库备份' : ''], ['逻辑卷', record.name], ['缓存头卷', record.header], ['缓存数据卷', record.cache],
      ['原始数据卷', record.origin]].filter(([, value]) => value);
    if (!fields.length) return '';
    const key = record.id || record.cache || record.header || record.name;
    return `<details class="rc-details" data-rc-key="${escapeHtml(key)}" ${slot.openDetails.has(key) ? 'open' : ''}>
      <summary><span class="rc-closed-label">设备详情</span><span class="rc-open-label">收起详情</span></summary><dl>${fields.map(([label,value]) => `<div><dt>${label}</dt><dd><code>${escapeHtml(value)}</code></dd></div>`).join('')}</dl></details>`;
  }

  const recoveryModes = new Map([['writeback','读写缓存'],['writethrough','只读缓存'],['writearound','写绕过缓存'],['none','无缓存模式']]);
  function recoveryCard(record, state, content, slot) {
    const mode = recoveryModes.get(record.mode) || '';
    return `<section class="rc-card" data-rc-state="${escapeHtml(state)}">
      ${recoveryHeading((record.private_target ? record.name : record.target) || record.name || '待核对存储空间', state)}${content}
      <footer class="rc-foot"><span title="${escapeHtml(record.mode)}">${mode}</span>${recoveryDetails(record, slot)}</footer></section>`;
  }

  function recoveryItemCard(item, slot) {
    const eligible = item.status === 'eligible' && item.ready === true && item.id && item.revision;
    let state = item.status, content = '';
    if (state === 'online') {
      content = recoveryMetrics('当前脏数据', item.dirty, item.device);
    } else if (state === 'clean') {
      content = '<p class="rc-note">当前缓存无脏数据，无需回写</p>';
    } else if (eligible) {
      content = `<div class="rc-actions"><button type="button" class="btn btn-sm" data-bc="start" data-key="${escapeHtml(item.id)}" ${slot.busy?'disabled':''}>开始回写</button></div>`;
    } else {
      state = 'abnormal';
      content = `<p role="alert" class="rc-alert">${escapeHtml(item.error || '缓存状态未确认，请重新扫描。')}</p>`;
    }
    if (eligible && item.private_target) content += '<p class="rc-note">原挂载点未知，恢复后需手动挂载原卷。</p>';
    return recoveryCard(item, state, content, slot);
  }

  const recoveryCatalogQuery = `sqlite3 -readonly -header -column /etc/nas_storage/storage_db.db "SELECT 'cache_volume' AS source, vg_name, lv_name, lv_uuid AS uuid FROM cache_volume UNION ALL SELECT 'cache_pool', vg_name, NULL, vg_uuid FROM cache_pool ORDER BY vg_name, source;"`;

  function recoveryJobCard(job, slot) {
    const key = escapeHtml(job.id), ready = job.stage === 'unmounted' && job.can_delete === true && !slot.busy && !slot.error && !slot.pollErrors.has(job.id);
    const parts = [];
    if (job.stage === 'flushing') {
      const progress = Number.isFinite(job.progress) ? Math.max(0, Math.min(99, job.progress)) : null;
      parts.push(recoveryMetrics('剩余脏数据', job.dirty, job.device));
      parts.push(`<div class="rc-progress"><progress aria-label="回写进度" max="100" ${progress === null ? '' : `value="${progress}"`}></progress>${progress === null ? '' : `<span>${progress}%</span>`}</div>`);
    }
    const stage = {flushing:0,mounted:1,unmounted:3,done:4}[job.stage];
    if (stage != null && stage<4) {
      const steps = ['缓存回写','只读挂载，核对数据','卸载验证数据卷','确认后移除缓存'];
      parts.push(`<ol class="rc-steps">${steps.map((name,i)=>`<li class="${i<stage?'complete':i===stage?'current':''}">${name}</li>`).join('')}</ol>`);
    }
    if (job.writeback_verified === true && !job.manual_mount) parts.push('<p class="rc-note">缓存数据已回写完成，无需回写</p>');
    if (job.stage === 'done') {
      if (job.manual_mount) {
        parts.unshift('<div class="rc-readonly rc-manual-mount" role="status"><strong>原卷未自动挂载</strong><span>原挂载点未知，请手动选择挂载点。</span></div>');
      } else {
        parts.unshift(`<div class="rc-readonly"><strong>✓ 原卷已只读挂载</strong><code>${escapeHtml(job.mount)}</code></div>`);
      }
      if (job.cleanup_note) parts.push(`<p class="rc-note">${escapeHtml(job.cleanup_note)}</p>`);
      parts.push(`<p class="rc-note">${job.manual_mount ? '回写已完成，请检查数据库中是否有缓存残留。' : '存储已恢复，请检查数据库中是否有缓存残留。'}</p>
        <div class="rc-actions"><button type="button" class="btn btn-sm" data-rc-copy>复制查询命令</button></div>`);
    }
    if (job.stage === 'mounted') {
      parts.push(`<div class="rc-location"><span>验证数据卷只读挂载位置</span><code>${escapeHtml(job.mount)}</code></div>
        <div class="rc-actions"><button type="button" class="btn btn-sm" data-bc="unmount" data-key="${key}" ${slot.busy?'disabled':''}>卸载验证数据卷</button></div>`);
    }
    if (job.stage === 'unmounted') parts.push('<p class="rc-note">验证数据卷已卸载，请确认数据核对结果。</p>');
    const error = slot.unmountErrors.get(job.id) || slot.pollErrors.get(job.id) || job.error;
    if (error || job.stage === 'blocked') parts.push(`<p role="alert" class="rc-alert">${escapeHtml(error || '请核对设备状态。')}</p>`);
    if (['flushing','mounted','unmounted'].includes(job.stage)) {
      const reason = job.stage === 'mounted' ? '请先卸载验证数据卷，再勾选。'
        : job.stage === 'flushing' ? '请等待回写完成，核对数据并卸载验证数据卷。' : '等待确认验证数据卷可安全移除。';
      parts.push(`<div class="rc-actions rc-delete ${ready?'':'locked'}"><label><input type="checkbox" data-bc-check="${key}" ${ready && slot.checked?.[job.id]?'checked':''} ${ready?'':`disabled aria-describedby="rc-lock-${key}"`}>已核对数据无误</label>
        <button type="button" class="btn btn-sm" data-bc="delete" data-key="${key}" ${ready && slot.checked?.[job.id]?'':'disabled'}>删除 bcache</button>
        ${ready ? '' : `<span class="rc-locked" id="rc-lock-${key}"><b>已锁定</b>${reason}</span>`}</div>`);
    }
    const state = job.stage === 'done' && job.manual_mount ? 'manual_mount' : job.stage;
    return recoveryCard(job, state || 'abnormal', parts.join(''), slot);
  }

  function paintRecovery(slot) {
    headDetect.disabled = !!slot.busy;
    const groups = new Map();
    function add(record, card) {
      const pool = record.pool_name || '';
      if (!groups.has(pool)) groups.set(pool, {count: 0, cards: []});
      const group = groups.get(pool);
      group.count = Math.max(group.count, Number(record.pool_volumes) || 0);
      group.cards.push([`card:${record.id || record.cache || record.header || record.name}`, card]);
    }
    for (const item of slot.items || []) add(item, recoveryItemCard(item, slot));
    for (const job of slot.jobs || []) add(job, recoveryJobCard(job, slot));
    const rows = [];
    if (slot.error || !slot.loaded || !groups.size) {
      const state = slot.error ? 'failed' : slot.loaded ? 'empty' : 'scanning';
      const message = slot.error || (slot.loaded ? '未找到可恢复的 bcache 缓存卷。' : '正在读取缓存卷。');
      rows.push(['notice', `<section class="rc-card">${recoveryHeading(slot.error && groups.size ? '请求结果' : '缓存扫描', state)}<p class="${slot.error?'rc-alert':'rc-note'}" ${slot.error?'role="alert"':''}>${escapeHtml(message)}</p></section>`]);
    }
    for (const [pool, group] of groups) {
      if (pool) {
        const short = /(?:^|_)(pool\d+)(?:_bcache)?$/i.exec(pool)?.[1] || pool;
        rows.push([`pool:${pool}`, `<div class="rc-pool" title="${escapeHtml(pool)}"><strong>缓存池 ${escapeHtml(short)}</strong>${group.count ? `<span>${group.count} 个存储空间</span>` : ''}</div>`]);
      }
      rows.push(...group.cards);
    }
    let stack = body.firstElementChild;
    if (!stack?.classList.contains('rc-stack') || stack !== slot.stack) {
      stack = document.createElement('div');
      stack.className = 'rc-stack';
      body.replaceChildren(stack);
      slot.stack = stack;
      slot.views = new Map();
    }
    const next = new Map();
    let cursor = stack.firstElementChild;
    for (const [key, html] of rows) {
      // Opening details is a local DOM change, not a remote state update.
      const signature = html.replace(/(data-rc-key="[^"]*" )open>/, '$1>');
      let view = slot.views.get(key);
      if (view?.signature !== signature) {
        const template = document.createElement('template');
        template.innerHTML = html;
        const node = template.content.firstElementChild;
        if (view?.node === cursor && cursor) cursor = cursor.nextElementSibling;
        view?.node.remove();
        view = {node, signature};
      }
      if (view.node !== cursor) stack.insertBefore(view.node, cursor);
      cursor = view.node.nextElementSibling;
      next.set(key, view);
    }
    for (const [key, view] of slot.views) if (!next.has(key)) view.node.remove();
    slot.views = next;
  }

  body.addEventListener('click', event => {
    const summary = event.target.closest('details[data-rc-key] > summary');
    if (!summary || !body.contains(summary) || renderedModule !== 'recovery') return;
    event.preventDefault();
    const details = summary.parentElement;
    const open = stateBySid.get(renderedSid)?.recovery.openDetails;
    details.open = !details.open;
    if (details.open) open?.add(details.dataset.rcKey); else open?.delete(details.dataset.rcKey);
  });

  async function recoveryRequest(s, action='scan', id='') {
    if (!s) return;
    const st=ensureState(s), slot=st.recovery;
    if (slot.busy) return;
    const background = action === 'status';
    if (background && slot.poll) return;
    const visible=()=>stateBySid.get(s)===st && sid()===s && st.module==='recovery';
    const verified=slot.checked?.[id]===true;
    if (action==='delete' && !verified) return;
    if (action==='start' && !slot.items?.some(i=>i.id===id && i.ready===true && i.status==='eligible' && i.revision)) return;
    slot.poll?.abort();
    const poll = background ? new AbortController() : null;
    slot.poll = poll;
    if (action==='scan') { slot.items=[]; slot.loaded=false; slot.error=''; }
    slot.busy = !background;
    clearTimeout(slot.timer);
    if (!background && visible()) paintRecovery(slot);
    try {
      const r=await fetch('/api/bcache/recovery?sid='+encodeURIComponent(s),{method:'POST',signal:poll?.signal,headers:{'Content-Type':'application/json'},body:JSON.stringify({action,id,verified,revision:slot.items?.find(i=>i.id===id)?.revision})});
      const j=await r.json();
      if (poll?.signal.aborted) return;
      if(!j.ok) throw Error(j.message||'操作未获确认');
      if (!background) slot.error='';
      slot.pollErrors.delete(id);
      if (action === 'unmount' || (background && j.data.stage !== 'mounted')) slot.unmountErrors.delete(id);
      if (action === 'scan') {slot.pollErrors.clear(); slot.unmountErrors.clear();}
      if (j.data.stage && (j.data.stage !== 'unmounted' || j.data.can_delete !== true)) delete slot.checked[id];
      if(action==='scan') { slot.items=j.data.items; slot.jobs=j.data.jobs; slot.loaded=true; }
      else {
        slot.items = (slot.items || []).filter(item => item.id !== id);
        const jobs = slot.jobs || [];
        slot.jobs = jobs.some(job => job.id === id) ? jobs.map(job => job.id === id ? j.data : job) : [...jobs, j.data];
      }
      if(action==='delete') delete slot.checked[id];
    } catch(e) {
      if (poll?.signal.aborted) return;
      const message = e.message || String(e);
      if (background) {slot.pollErrors.set(id, message); delete slot.checked[id];}
      else if (action === 'unmount') slot.unmountErrors.set(id, message);
      else slot.error = message;
      if(action==='scan') slot.loaded=true;
      if(action==='start') {
        const item=slot.items?.find(i=>i.id===id);
        if(item) {item.ready=false; item.status='abnormal'; item.error=slot.error; slot.error='';}
      }
    }
    finally {
      if (!poll?.signal.aborted) {
        slot.busy=false;
        slot.poll=null;
      }
      if(!poll?.signal.aborted && visible()) {
        paintRecovery(slot);
        const active=(slot.jobs||[]).filter(j=>['starting','flushing','mounted','unmounted','removing'].includes(j.stage));
        if(active.length) {slot.index=(slot.index||0)%active.length; const target=active[slot.index++].id; slot.timer=setTimeout(()=>{if(visible()) recoveryRequest(s,'status',target);},3000);}
      }
    }
  }
  body.addEventListener('change', e=>{
    const key=e.target.dataset.bcCheck;
    if (e.target.disabled) return;
    if(!key || !sid()) return;
    const slot=ensureState(sid()).recovery;
    slot.checked[key]=e.target.checked; paintRecovery(slot);
  });
  body.addEventListener('click', async e=>{
    if (e.target.closest('[data-rc-copy]')) {
      const s = sid(), st = stateBySid.get(s), token = st?.token;
      if (!st || st.module !== 'recovery') return;
      const copied = await Status.copyText(recoveryCatalogQuery);
      if (stateBySid.get(s) === st && sid() === s && st.module === 'recovery' && (meta(s).toolToken || '') === token)
        toolToast(copied ? '复制成功' : '复制失败，请重试', '', copied ? 'ok' : 'err', 2400, {compact:true});
      return;
    }
    const btn=e.target.closest('[data-bc]');
    if(!btn || btn.disabled || !sid()) return;
    recoveryRequest(sid(),btn.dataset.bc,btn.dataset.key);
  });
  return { paneChanged, detect, renderForm, show, drop, pause, onReconnect, renderModuleList, initOrder };
})();

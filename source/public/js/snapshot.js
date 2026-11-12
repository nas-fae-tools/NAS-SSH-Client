/* v2.22 终端快照：
   - 左栏「历史连接 / 快照」双 tab 切换，快照视图按主机分组列出时段
   - 点击时段 → 中间终端区打开「快照回放」标签（只读 xterm，带快照标记）
   - 快照激活时右侧文件/设备/工具面板显示「当前为快照显示，不可用」遮罩
   依赖：xterm 全局、/api/termsnap/* 接口。与 TermMgr（真实会话）互不干扰。 */
const SnapMgr = (() => {
  const host = document.getElementById("term-host");
  const tabsEl = document.getElementById("tabs");
  const titleEl = document.getElementById("term-title");
  const welcomeEl = document.getElementById("terminal-welcome");
  const snapListEl = document.getElementById("snap-list");
  const savedListEl = document.getElementById("saved-list");
  const sideTabSaved = document.getElementById("side-tab-saved");
  const sideTabSnap = document.getElementById("side-tab-snap");

  const tabs = {};        // key -> { div, term, fit, host, name, label, loaded }
  let active = null;      // 当前激活的快照 key（null = 真实会话模式）
  let lastSession = null; // 从快照切回时恢复的会话 sid
  let headbar = null;     // 快照激活时注入 pane-head 的搜索/导出条
  let resizeTimer = null;
  const SESSION_KEY_PREFIX = "__snap__";

  // ---------- 尺寸自适应：跟随容器与窗口缩放（xterm reflow 自动重排长行） ----------
  function refit() {
    if (!active || !tabs[active]) return;
    const s = tabs[active];
    try { s.fit.fit(); } catch (e) {}
  }

  function onWindowResize() {
    if (!active) return;
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(refit, 150);
  }
  window.addEventListener("resize", onWindowResize);

  // ---------- 回放头部搜索条（注入 terminal-pane 的 pane-head） ----------
  function ensureHeadbar() {
    if (headbar) return headbar;
    const paneHead = document.querySelector("#terminal-pane .pane-head");
    if (!paneHead) return null;
    headbar = document.createElement("span");
    headbar.className = "snap-headbar";
    headbar.hidden = true;
    headbar.innerHTML = '<span class="snap-hint">⏺ 快照回放</span>'
      + '<input id="snap-q" placeholder="搜索（回车）…">'
      + '<button type="button" class="btn btn-sm" id="snap-next">下一处</button>'
      + '<button type="button" class="btn btn-sm" id="snap-export">导出 txt</button>'
      + '<span class="snap-dim" id="snap-count"></span>';
    paneHead.appendChild(headbar);
    headbar.querySelector("#snap-q").addEventListener("keydown", (e) => {
      if (e.key === "Enter") search();
    });
    headbar.querySelector("#snap-next").addEventListener("click", () => gotoMatch(matchIdx + 1));
    headbar.querySelector("#snap-export").addEventListener("click", exportTxt);
    return headbar;
  }

  let matches = [];
  let matchIdx = 0;

  function search() {
    const qEl = document.getElementById("snap-q");
    const countEl = document.getElementById("snap-count");
    if (!qEl || !active) return;
    matches = [];
    matchIdx = 0;
    const term = tabs[active] && tabs[active].term;
    if (!term) return;
    try { term.clearSelection(); } catch (e) {}
    const q = qEl.value.trim();
    if (!q) { if (countEl) countEl.textContent = ""; return; }
    const buf = term.buffer.active;
    const ql = q.toLowerCase();
    for (let i = 0; i < buf.length; i++) {
      const line = buf.getLine(i);
      if (line && line.translateToString(true).toLowerCase().includes(ql)) matches.push(i);
    }
    if (!matches.length) { if (countEl) countEl.textContent = "无匹配"; return; }
    gotoMatch(0);
  }

  function gotoMatch(idx) {
    const countEl = document.getElementById("snap-count");
    if (!matches.length || !active) return;
    matchIdx = ((idx % matches.length) + matches.length) % matches.length;
    const term = tabs[active].term;
    const line = matches[matchIdx];
    try {
      term.scrollToLine(line);
      term.selectLines(line, line);
    } catch (e) {}
    if (countEl) countEl.textContent = "命中 " + matches.length + " 处 · 第 " + (matchIdx + 1) + " 处";
  }

  async function exportTxt() {
    if (!active) return;
    const [hd, nm] = parseKey(active);
    try {
      const r = await fetch("/api/termsnap/text?host=" + encodeURIComponent(hd) + "&name=" + encodeURIComponent(nm));
      const j = await r.json();
      if (!j.ok) throw new Error(j.message || "导出失败");
      const blob = new Blob([j.text], { type: "text/plain;charset=utf-8" });
      const a = document.createElement("a");
      a.href = URL.createObjectURL(blob);
      a.download = labelOf(hd) + "-" + nm.replace(".snap", "") + ".txt";
      a.click();
      setTimeout(() => URL.revokeObjectURL(a.href), 3000);
    } catch (e) {
      if (window.Status && Status.toast) Status.toast("导出失败", e.message, "err");
    }
  }

  function keyOf(hostDir, name) { return SESSION_KEY_PREFIX + hostDir + "/" + name; }
  function parseKey(key) { return key.slice(SESSION_KEY_PREFIX.length).split("/"); }

  function labelOf(dirName) { return (dirName || "").replace(/-[0-9a-f]{8}$/i, "") || dirName || "未知主机"; }

  function fmtStart(stem) {
    if (!/^\d{8}-\d{6}/.test(stem || "")) return stem || "";
    return stem.slice(4, 6) + "-" + stem.slice(6, 8) + " " + stem.slice(9, 11) + ":" + stem.slice(11, 13);
  }

  function fmtSize(n) {
    if (n >= 1048576) return (n / 1048576).toFixed(1) + " MB";
    if (n >= 1024) return (n / 1024).toFixed(1) + " KB";
    return n + " B";
  }

  function esc(s) {
    return (s || "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  }

  function theme() {
    try { return window.TermMgr && TermMgr.termTheme ? TermMgr.termTheme() : undefined; }
    catch (e) { return undefined; }
  }

  // ---------- 左栏：视图切换 ----------
  function showSavedView() {
    sideTabSaved.classList.add("on");
    sideTabSnap.classList.remove("on");
    savedListEl.hidden = false;
    snapListEl.hidden = true;
  }

  function showSnapView() {
    sideTabSnap.classList.add("on");
    sideTabSaved.classList.remove("on");
    savedListEl.hidden = true;
    snapListEl.hidden = false;
    loadList();
  }

  sideTabSaved.addEventListener("click", showSavedView);
  sideTabSnap.addEventListener("click", showSnapView);

  async function loadList(prefer) {
    let j;
    try {
      const r = await fetch("/api/termsnap/list");
      j = await r.json();
    } catch (e) {
      snapListEl.innerHTML = '<li class="empty">快照列表加载失败：' + esc(e.message) + "</li>";
      return;
    }
    if (!j.ok) {
      snapListEl.innerHTML = '<li class="empty">' + esc(j.message || "快照列表加载失败") + "</li>";
      return;
    }
    const hosts = (j.data && j.data.hosts) || [];
    if (!hosts.length) {
      snapListEl.innerHTML = '<li class="empty">暂无快照。终端输出会自动全程记录，<br>断开重连后可在此回看。</li>';
      return;
    }
    let html = "";
    hosts.forEach((h) => {
      html += '<li class="snap-host">' + esc(labelOf(h.dir)) + ' <span class="snap-dim">' + fmtSize(h.total) + "</span></li>";
      h.segs.forEach((s) => {
        html += '<li class="snap-seg" data-host="' + esc(h.dir) + '" data-name="' + esc(s.name) + '" title="' + esc(labelOf(h.dir)) + " · " + esc(fmtStart(s.start)) + " · " + fmtSize(s.size) + '">'
          + '<span class="snap-t">⏺ ' + esc(fmtStart(s.start)) + "</span>"
          + '<span class="snap-dim">' + fmtSize(s.size) + "</span></li>";
      });
    });
    snapListEl.innerHTML = html;
    snapListEl.querySelectorAll(".snap-seg").forEach((el) => {
      el.addEventListener("click", () => open(el.dataset.host, el.dataset.name));
    });
    // 回放标签仍开着时同步选中态
    if (active) {
      const [hd, nm] = parseKey(active);
      markListSel(hd, nm);
    }
    if (prefer) markListSel(prefer.host, prefer.name);
  }

  function markListSel(hostDir, name) {
    snapListEl.querySelectorAll(".snap-seg").forEach((el) => {
      el.classList.toggle("on", el.dataset.host === hostDir && el.dataset.name === name);
    });
  }

  // ---------- 中间：回放标签 ----------
  function buildTab(key, hostDir, name, label) {
    const t = document.createElement("button");
    t.type = "button";
    t.className = "tab snap-tab";
    t.dataset.snapKey = key;
    t.title = "快照回放（只读） · " + labelOf(hostDir) + " · " + fmtStart(name.replace(".snap", ""));
    t.innerHTML = '<span class="tdot snap"></span>⏺ ' + esc(labelOf(hostDir)) + " " + esc(fmtStart(name.replace(".snap", "")));
    t.addEventListener("click", () => activate(key));
    tabsEl.appendChild(t);
    return t;
  }

  function renderTabs() {
    // app.js 的 render() 每次重建 #tabs，真实会话标签画完后把快照标签补在末尾
    if (!tabsEl) return;
    Object.entries(tabs).forEach(([key, s]) => {
      const old = tabsEl.querySelector('[data-snap-key="' + key + '"]');
      if (old) old.remove();
      const btn = buildTab(key, s.host, s.name, s.label);
      btn.classList.toggle("active", key === active);
    });
  }

  function hideAllRealTerms() {
    // 隐藏全部真实会话终端（快照激活期间）
    try {
      const mgr = window.TermMgr;
      if (mgr && mgr.sessions) Object.values(mgr.sessions).forEach((s) => { s.div.style.display = "none"; });
    } catch (e) {}
    if (welcomeEl) welcomeEl.hidden = true;
  }

  function activate(key) {
    const s = tabs[key];
    if (!s) return;
    if (active && active !== key && tabs[active]) tabs[active].div.style.display = "none";
    active = key;
    hideAllRealTerms();
    s.div.style.display = "block";
    // 标签高亮
    tabsEl.querySelectorAll(".tab").forEach((el) => {
      el.classList.toggle("active", el.dataset.snapKey === key);
    });
    markListSel(s.host, s.name);
    if (titleEl) titleEl.textContent = "快照回放（只读） — " + labelOf(s.host) + " · " + fmtStart(s.name.replace(".snap", ""));
    document.body.classList.add("snap-active");
    const hb = ensureHeadbar();
    if (hb) hb.hidden = false;
    // 容器就绪后自适应尺寸（首帧布局完成再 fit，避免 rows/cols 估算偏差）
    requestAnimationFrame(() => { refit(); setTimeout(refit, 60); });
    if (!s.loaded) loadReplay(s);
  }

  function deactivate() {
    // 切回真实会话：隐藏快照 div、解除快照态与搜索条
    if (active && tabs[active]) tabs[active].div.style.display = "none";
    active = null;
    document.body.classList.remove("snap-active");
    if (headbar) headbar.hidden = true;
    if (welcomeEl) welcomeEl.hidden = false; // 有会话时随后的 render 会立即修正
    if (tabsEl) tabsEl.querySelectorAll(".snap-tab").forEach((el) => el.classList.remove("active"));
  }

  function onSessionSelected(sid) {
    // app.js selectSession 时调用：从快照切回真实会话
    if (sid && sid.startsWith && sid.startsWith(SESSION_KEY_PREFIX)) return;
    lastSession = sid;
    deactivate();
  }

  async function loadReplay(s) {
    const term = s.term;
    try {
      const r = await fetch("/api/termsnap/raw?host=" + encodeURIComponent(s.host) + "&name=" + encodeURIComponent(s.name));
      if (!r.ok) throw new Error("HTTP " + r.status);
      const buf = new Uint8Array(await r.arrayBuffer());
      term.write(buf);
      s.loaded = true;
      s.bytes = buf.length;
    } catch (e) {
      try { term.write("\x1b[31m快照读取失败：" + e.message + "\x1b[0m"); } catch (e2) {}
    }
  }

  function open(hostDir, name) {
    const key = keyOf(hostDir, name);
    if (!tabs[key]) {
      const div = document.createElement("div");
      div.style.height = "100%";
      div.style.width = "100%";
      div.style.display = "none";
      div.style.position = "relative";
      div.style.overflow = "hidden";
      div.className = "snap-replay";
      host.appendChild(div);
      const term = new Terminal({
        disableStdin: true,
        scrollback: 100000,
        fontSize: 13,
        fontFamily: 'Consolas, "Courier New", monospace',
        theme: theme(),
      });
      const fit = new FitAddon.FitAddon();
      term.loadAddon(fit);
      term.open(div);
      tabs[key] = { div, term, fit, host: hostDir, name, label: labelOf(hostDir), loaded: false };
    }
    activate(key);
    renderTabs(); // 立即在顶部补出/刷新快照标签
    // 顶部会话列表/标签状态栏不变（快照不算会话）
  }

  function close(key) {
    const s = tabs[key];
    if (!s) return;
    if (active === key) {
      deactivate();
      // 恢复上一个真实会话（若有）
      if (lastSession) {
        try { window.__selectSessionExternal && window.__selectSessionExternal(lastSession); } catch (e) {}
      }
    }
    try { s.term.dispose(); } catch (e) {}
    s.div.remove();
    delete tabs[key];
    const btn = tabsEl.querySelector('[data-snap-key="' + key + '"]');
    if (btn) btn.remove();
  }

  function refreshList(prefer) { loadList(prefer); }
  function currentKey() { return active; }
  function isSnapshotMode() { return !!active; }

  return { open, close, activate, deactivate, onSessionSelected, renderTabs, refreshList, currentKey, isSnapshotMode, tabs };
})();
window.SnapMgr = SnapMgr;

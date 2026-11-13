/* v2.22 终端快照：
   - 左栏「历史连接 / 快照」双 tab 切换，快照视图按主机分组列出时段
   - 点击时段 → 中间终端区打开「会话记录回放」标签（只读，带快照标记）
   - 分页浏览模型：每页固定行数，任意大小的快照都能完整查看（不受 scrollback 限制）
     列宽按全段最长行固定 + 横向滚动，保证「文件行号 ↔ 回放行号」精确映射
   - 搜索：后端全量搜索（grep），命中行渲染时注入红底高亮，当前焦点黄底，
     上一处/下一处循环切换并显示「第 k / m 处 · 行 n」
   - 导出：Windows 另存为对话框（pywebview pick_save_path）→ 后端写文件 → 完成提示
   - 快照激活时右侧文件/设备/工具面板整块隐藏，回放铺满工作区 */
const SnapMgr = (() => {
  const host = document.getElementById("term-host");
  const tabsEl = document.getElementById("tabs");
  const titleEl = document.getElementById("term-title");
  const welcomeEl = document.getElementById("terminal-welcome");
  const snapListEl = document.getElementById("snap-list");
  const savedListEl = document.getElementById("saved-list");
  const sideTabSaved = document.getElementById("side-tab-saved");
  const sideTabSnap = document.getElementById("side-tab-snap");

  const PAGE = 3000;              // 每页行数
  const SEARCH_LIMIT = 20000;     // 搜索命中可跳转上限（总数仍真实统计）
  const tabs = {};                // key -> { div, term, fit, host, name, label, totalLines, page, loaded, cols, bufMap }
  let active = null;
  let lastSession = null;
  let snapViewOn = false;         // v2.22.3: 补声明——此前只有赋值无声明，isSnapViewOn() 在首次切视图前调用会抛 ReferenceError，炸断 app.js init（拖动监听注册不了，窗口拖不动）
  let recordTotal = 0;            // v2.22.3: 补声明——同型坑，立即清理按钮引用时若无记录列表会抛 ReferenceError
  let headbar = null;
  let resizeTimer = null;
  let wheelTimer = 0;
  const SESSION_KEY_PREFIX = "__snap__";
  const TD = new TextDecoder("utf-8", { fatal: false });

  // ---------- 尺寸自适应：cols/rows 均跟随窗口（长行自动软换行），bufMap 保证行号定位精准 ----------
  function refit() {
    if (!active || !tabs[active]) return;
    const s = tabs[active];
    try { s.fit.fit(); } catch (e) {}
    s.cols = Math.max(40, s.term.cols);
    alignScrollGrid(s);
    // 已有内容时按新列宽重渲染当前页（wrap 变化 → bufMap 与高亮都需重算）
    if (s.loaded) renderPage(s);
  }

  // v2.22.10: 行网格对齐——xterm 滚动区高度含小数修正项（syncScrollArea 加了
  // viewportH-canvasH），视口高度也非行高整数倍；两者 mod 行高余数不一致时，
  // 滚到底底边会切进行中间（"下面有一行一半的字体"）。把视口与滚动区都钳到
  // 行高整数倍，最大滚动量即恒为行高整数倍，底边永远落在行边界上。
  function alignScrollGrid(s) {
    try {
      const vp = s.div.querySelector(".xterm-viewport");
      const sa = s.div.querySelector(".xterm-scroll-area");
      const rowEl = s.div.querySelector(".xterm-rows > div");
      if (!vp || !sa || !rowEl) return;
      const rowH = rowEl.offsetHeight || 15;
      if (rowH < 5) return;
      const vh = vp.clientHeight;
      const alignedVh = Math.floor(vh / rowH) * rowH;
      if (alignedVh > 0 && alignedVh !== vh) vp.style.height = alignedVh + "px";
      const sh = parseInt(sa.style.height, 10) || 0;
      const alignedSh = Math.round(sh / rowH) * rowH;
      if (alignedSh > 0 && alignedSh !== sh) sa.style.height = alignedSh + "px";
    } catch (e) {}
  }
  window.addEventListener("resize", () => {
    if (!active) return;
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(refit, 200);
  });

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
  function escapeRe(s) { return s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"); }

  // ---------- 显示宽度估算（剥 ANSI；CJK 等宽字符按 2 列） ----------
  const ANSI_RE = /\x1b\[[0-9;?<=>! ]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-Z\\-_]/g;
  function dispWidth(line) {
    let s = line.replace(ANSI_RE, "");
    let w = 0;
    for (const ch of s) {
      const c = ch.codePointAt(0);
      w += (c >= 0x1100 && (c <= 0x115F || c === 0x2329 || c === 0x232A
        || (c >= 0x2E80 && c <= 0xA4CF && c !== 0x303F)
        || (c >= 0xAC00 && c <= 0xD7A3)
        || (c >= 0xF900 && c <= 0xFAFF)
        || (c >= 0xFE30 && c <= 0xFE4F)
        || (c >= 0xFF00 && c <= 0xFF60)
        || (c >= 0xFFE0 && c <= 0xFFE6))) ? 2 : 1;
    }
    return w;
  }

  // ---------- 搜索匹配说明构建 ----------
  // regex=true：整串一条正则；否则空格分隔多关键字（AND，每个子串分别标红）
  function buildSpec(q, useRegex) {
    if (!q.trim()) return null;
    if (useRegex) {
      try { return { regex: [new RegExp(q, "gi")], kws: [] }; }
      catch (e) { return { error: "正则无效：" + e.message }; }
    }
    const kws = q.split(/\s+/).filter(Boolean).map((k) => new RegExp(escapeRe(k), "gi"));
    return { regex: [], kws };
  }

  // ---------- 搜索高亮注入（ANSI-safe：只在普通文本片段中替换；多关键字分别标红） ----------
  function injectHi(line, spec, focus) {
    if (!spec || (!spec.regex.length && !spec.kws.length)) return line;
    const colOn = "\x1b[41m", colOff = "\x1b[39;49m";
    const focusOn = "\x1b[43;30m", focusOff = "\x1b[39;49m";
    let out = line;
    const apply = (re, on, off) => {
      // 按 ANSI 序列分片，仅文本片段参与替换（序列原样保留）
      const parts = out.split(/(\x1b\[[0-9;?<=>! ]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-Z\\-_])/);
      out = parts.map((p) => (!p || p[0] === "\x1b" ? p : p.replace(re, (m) => on + m + off))).join("");
    };
    const on = focus ? focusOn : colOn, off = focus ? focusOff : colOff;
    spec.regex.forEach((re) => apply(re, on, off));
    spec.kws.forEach((re) => apply(re, on, off));
    return out;
  }

  // ---------- 左栏：视图切换 + 搜索过滤 + 设置面板（排除 IP） ----------
  const snapToolbarEl = document.getElementById("snap-toolbar");
  let filterText = "";
  const snapFilterEl = document.getElementById("snap-filter");
  const snapGearEl = document.getElementById("snap-gear");
  const snapConfigModal = document.getElementById("snap-config-modal");
  function openConfigModal() {
    if (!snapConfigModal) return;
    snapConfigModal.classList.add("show");
    disarmClean();
    fetch("/api/termsnap/config").then((r) => r.json()).then((j) => {
      if (!j.ok) return;
      document.getElementById("snap-exclude").value = (j.data.exclude_ips || []).join("\n");
      const capEl = document.getElementById("snap-cap-gb");
      if (capEl) capEl.value = j.data.cap_gb || 10;
    }).catch(() => {});
  }
  function closeConfigModal() {
    if (snapConfigModal) snapConfigModal.classList.remove("show");
    disarmClean();
  }
  if (snapGearEl) snapGearEl.addEventListener("click", openConfigModal);
  const snapConfigClose = document.getElementById("snap-config-close");
  const snapConfigCancel = document.getElementById("snap-config-cancel");
  if (snapConfigClose) snapConfigClose.addEventListener("click", closeConfigModal);
  if (snapConfigCancel) snapConfigCancel.addEventListener("click", closeConfigModal);
  if (snapConfigModal) snapConfigModal.addEventListener("mousedown", (e) => {
    if (e.target === snapConfigModal) closeConfigModal(); // 点遮罩关闭（与客户端其它弹窗一致）
  });
  // v2.22.3: 清理二次确认改为按钮自身状态变化（不做弹窗/警示条）——
  // 首次点击进入确认态（变红、文字改"再次点击确认清理"），再次点击才执行；4 秒无操作或关闭弹窗自动复位。
  const snapCleanGo = document.getElementById("snap-clean-go");
  let cleanArmed = false, cleanArmTimer = null;
  function disarmClean() {
    cleanArmed = false;
    if (cleanArmTimer) { clearTimeout(cleanArmTimer); cleanArmTimer = null; }
    if (snapCleanGo) {
      snapCleanGo.textContent = "立即清理";
      snapCleanGo.classList.remove("btn-danger");
      snapCleanGo.classList.add("btn-warn");
    }
  }
  function armClean() {
    cleanArmed = true;
    if (snapCleanGo) {
      snapCleanGo.textContent = "再次点击确认清理";
      snapCleanGo.classList.remove("btn-warn");
      snapCleanGo.classList.add("btn-danger");
    }
    cleanArmTimer = setTimeout(disarmClean, 4000);
  }
  if (snapCleanGo) snapCleanGo.addEventListener("click", () => {
    if (!cleanArmed) { armClean(); return; }
    disarmClean();
    runCleanup();
  });
  async function runCleanup() {
    const days = parseInt(document.getElementById("snap-clean-days").value, 10) || 30;
    const capEl = document.getElementById("snap-cap-gb");
    const capGb = capEl ? (parseInt(capEl.value, 10) || 0) : 0;
    if (snapCleanGo) snapCleanGo.disabled = true;
    try {
      const r = await fetch("/api/termsnap/cleanup", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ days, cap_gb: capGb || undefined }),
      });
      const j = await r.json();
      if (!j.ok) throw new Error(j.message || "清理失败");
      const d = j.data || {};
      const st = (d.stats && d.stats.total) || 0;
      if (window.Status && Status.toast) {
        Status.toast("记录清理", "清理完成：删除 " + (d.removed || 0) + " 个记录段，当前总量 " + (st / 1024 / 1024 / 1024).toFixed(2) + " GB", "ok");
      }
      loadList();
    } catch (e) {
      if (window.Status && Status.toast) Status.toast("清理失败", e.message, "err");
    } finally {
      if (snapCleanGo) snapCleanGo.disabled = false;
    }
  }
  const snapOpenFolder = document.getElementById("snap-open-folder");
  if (snapOpenFolder) snapOpenFolder.addEventListener("click", async () => {
    try {
      // v2.22.5: 只调起资源管理器窗口，不再在弹窗里显示路径
      const r = await fetch("/api/termsnap/open-folder", { method: "POST" });
      const j = await r.json();
      if (!j.ok) throw new Error(j.message || "打开失败");
    } catch (e) {
      if (window.Status && Status.toast) Status.toast("打开目录失败", e.message, "err");
    }
  });
  // v2.22.5: 排除 IP 前端校验——非法行标红提示，不再静默删除
  function isValidIpOrCidr(s) {
    const parts = s.split("/");
    if (parts.length > 2) return false;
    const oct = parts[0].split(".");
    if (oct.length !== 4) return false;
    for (let i = 0; i < 4; i++) {
      if (!/^\d{1,3}$/.test(oct[i]) || parseInt(oct[i], 10) > 255) return false;
    }
    if (parts.length === 2) {
      if (!/^\d{1,2}$/.test(parts[1]) || parseInt(parts[1], 10) > 32) return false;
    }
    return true;
  }
  const snapExcludeEl = document.getElementById("snap-exclude");
  if (snapExcludeEl) snapExcludeEl.addEventListener("input", () => snapExcludeEl.classList.remove("invalid"));
  const snapExcludeSave = document.getElementById("snap-exclude-save");
  if (snapExcludeSave) snapExcludeSave.addEventListener("click", async () => {
    const lines = snapExcludeEl.value.split(/\r?\n/).map((x) => x.trim()).filter(Boolean);
    for (let i = 0; i < lines.length; i++) {
      if (!isValidIpOrCidr(lines[i])) {
        snapExcludeEl.classList.add("invalid");
        if (window.Status && Status.toast) {
          Status.toast("排除 IP 格式错误", "第 " + (i + 1) + " 行「" + lines[i] + "」不是合法的 IPv4 或 CIDR 段（示例：192.168.101.5 或 192.168.101.0/24），请修正后保存", "err");
        }
        snapExcludeEl.focus();
        return;
      }
    }
    if (snapExcludeEl) snapExcludeEl.classList.remove("invalid");
    const capEl = document.getElementById("snap-cap-gb");
    const capGb = capEl ? parseInt(capEl.value, 10) : 0;
    try {
      const r = await fetch("/api/termsnap/config", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ exclude_ips: lines, cap_gb: capGb || undefined }),
      });
      const j = await r.json();
      if (!j.ok) throw new Error(j.message || "保存失败");
      snapExcludeEl.value = (j.data.exclude_ips || []).join("\n");
      if (capEl) capEl.value = j.data.cap_gb || 10;
      // v2.22.2: 配置更新右下角提示
      if (window.Status && Status.toast) {
        Status.toast("会话记录设置", "配置已更新：排除 IP 共 " + (j.data.exclude_ips || []).length + " 条，容量上限 " + (j.data.cap_gb || 10) + " GB，新会话生效", "ok");
      }
    } catch (e) {
      if (window.Status && Status.toast) Status.toast("保存失败", e.message, "err");
    }
  });


  // ---------- 左栏：视图切换 ----------
  // v2.22.5: 补定义 updateSidebarCount——30fc881 数量联动调用了本函数但从未实现，
  // loadList 写徽标时抛 ReferenceError 炸断后续列表渲染（表现为：徽标有数、列表却停在"暂无记录"）。
  // 会话记录视图显示记录段总数；历史连接视图显示历史连接数（app.js renderSaved 同步，此处兜底）。
  function updateSidebarCount() {
    const count = document.getElementById("saved-count");
    if (!count) return;
    if (snapViewOn) count.textContent = String(recordTotal);
    else if (window.getSavedCount) count.textContent = String(window.getSavedCount());
  }
  function showSavedView() {
    sideTabSaved.classList.add("on");
    sideTabSnap.classList.remove("on");
    savedListEl.hidden = false;
    snapListEl.hidden = true;
    if (snapToolbarEl) snapToolbarEl.hidden = true;
    snapViewOn = false;
    updateSidebarCount();
  }
  function showSnapView() {
    sideTabSnap.classList.add("on");
    sideTabSaved.classList.remove("on");
    savedListEl.hidden = true;
    snapListEl.hidden = false;
    if (snapToolbarEl) snapToolbarEl.hidden = false;
    snapViewOn = true;
    updateSidebarCount();
    loadList();
  }
  sideTabSaved.addEventListener("click", showSavedView);
  sideTabSnap.addEventListener("click", showSnapView);


  async function loadList() {
    let j;
    try {
      const r = await fetch("/api/termsnap/list");
      j = await r.json();
    } catch (e) {
      snapListEl.innerHTML = '<li class="empty">记录列表加载失败：' + esc(e.message) + "</li>";
      return;
    }
    if (!j.ok) {
      snapListEl.innerHTML = '<li class="empty">' + esc(j.message || "记录列表加载失败") + "</li>";
      return;
    }
    let hosts = (j.data && j.data.hosts) || [];
    if (filterText) hosts = hosts.filter((h) => labelOf(h.dir).toLowerCase().includes(filterText));
    if (!hosts.length) {
      snapListEl.innerHTML = '<li class="empty">' + (filterText ? "无匹配的会话记录。" : "暂无记录。终端输出会自动全程保留，<br>断开重连后可在此回看。") + "</li>";
      return;
    }
    // v2.22.2: 与 SSH 会话列表同款的卡片样式——名称 + 记录徽标，下行时间/大小，无右侧操作按钮
    recordTotal = hosts.reduce((a, h) => a + h.segs.length, 0);
    updateSidebarCount();
    let html = "";
    hosts.forEach((h) => {
      const hostLabel = labelOf(h.dir);
      h.segs.forEach((s) => {
        const live = !!s.active;  // v2.22.13: 段仍在写入（会话未收尾）→ 绿色"记录中"
        html += '<li class="session-item snap-seg-card" data-host="' + esc(h.dir) + '" data-name="' + esc(s.name) + '"'
          + ' title="' + esc(hostLabel) + " · " + esc(fmtStart(s.start)) + " · " + fmtSize(s.size) + (live ? " · 记录中" : "") + '">'
          + '<span class="dot snap-dot' + (live ? " snap-dot-live" : "") + '"></span>'
          + '<div class="meta"><div class="name"><span class="snap-badge">记录</span>' + esc(hostLabel) + (live ? '<span class="snap-live">记录中</span>' : "") + "</div>"
          + '<div class="sub">' + esc(fmtStart(s.start)) + " · " + fmtSize(s.size) + (live ? " · 记录中" : "") + "</div></div>"
          + "</li>";
      });
    });
    snapListEl.innerHTML = html;
    snapListEl.querySelectorAll(".snap-seg-card").forEach((el) => {
      el.addEventListener("click", () => open(el.dataset.host, el.dataset.name));
    });
  }

  // ---------- 顶部记录标签 ----------
  function buildTab(key, hostDir, name) {
    const t = document.createElement("button");
    t.type = "button";
    t.className = "tab snap-tab";
    t.dataset.snapKey = key;
    t.title = "会话记录回放（只读） · " + labelOf(hostDir) + " · " + fmtStart(name.replace(".snap", ""));
    t.innerHTML = '<span class="tdot snap"></span>' + esc(labelOf(hostDir)) + " " + esc(fmtStart(name.replace(".snap", "")));
    t.addEventListener("click", () => activate(key));
    tabsEl.appendChild(t);
    return t;
  }

  function renderTabs() {
    if (!tabsEl) return;
    Object.entries(tabs).forEach(([key, s]) => {
      const old = tabsEl.querySelector('[data-snap-key="' + key + '"]');
      if (old) old.remove();
      const btn = buildTab(key, s.host, s.name);
      btn.classList.toggle("active", key === active);
    });
  }

  function hideAllRealTerms() {
    try {
      const mgr = window.TermMgr;
      if (mgr && mgr.sessions) Object.values(mgr.sessions).forEach((s) => { s.div.style.display = "none"; });
    } catch (e) {}
    if (welcomeEl) welcomeEl.hidden = true;
  }

  // ---------- 头部操作条（搜索 / 翻页 / 导出） ----------
  function ensureHeadbar() {
    if (headbar) return headbar;
    const paneHead = document.querySelector("#terminal-pane .pane-head");
    if (!paneHead) return null;
    headbar = document.createElement("span");
    headbar.className = "snap-headbar";
    headbar.hidden = true;
    headbar.innerHTML = '<span class="snap-hint">⏺ 会话记录回放</span>'
      + '<input id="snap-q" placeholder="搜索（空格分隔多关键字；回车）…">'
      + '<button type="button" class="btn btn-sm" id="snap-regex" title="正则表达式模式：整串按正则匹配">.*</button>'
      + '<button type="button" class="btn btn-sm" id="snap-prev">上一处</button>'
      + '<button type="button" class="btn btn-sm" id="snap-next">下一处</button>'
      + '<span class="snap-dim" id="snap-count"></span>'
      + '<span class="snap-dim" id="snap-pages"></span>'
      + '<button type="button" class="btn btn-sm" id="snap-npp" title="把整段记录交给 Notepad++ 打开；开启后上一处/下一处自动跳到对应行">Notepad++</button>'
      + '<button type="button" class="btn btn-sm btn-primary" id="snap-export">导出 txt</button>'
      + '<span class="snap-dim" id="snap-status">选中文字后 Ctrl+C 复制</span>';
    paneHead.appendChild(headbar);
    headbar.querySelector("#snap-q").addEventListener("keydown", (e) => { if (e.key === "Enter") runSearch(); });
    headbar.querySelector("#snap-regex").addEventListener("click", () => {
      const btn = headbar.querySelector("#snap-regex");
      btn.classList.toggle("on");
      btn.style.borderColor = btn.classList.contains("on") ? "#d29922" : "";
      runSearch();
    });
    headbar.querySelector("#snap-npp").addEventListener("click", () => toggleNpp());
    headbar.querySelector("#snap-prev").addEventListener("click", () => gotoMatch(matchIdx - 1));
    headbar.querySelector("#snap-next").addEventListener("click", () => gotoMatch(matchIdx + 1));
    headbar.querySelector("#snap-export").addEventListener("click", exportTxt);
    return headbar;
  }

  // ---------- Notepad++ 联动：整段交给 NPP 查找，上一处/下一处自动跳行 ----------
  let nppFollow = false;

  async function nppOpen(lineNo) {
    if (!active) return;
    const [hd, nm] = parseKey(active);
    try {
      const r = await fetch("/api/termsnap/npp-open", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ host: hd, name: nm, line: lineNo || 1, label: labelOf(hd) }),
      });
      const j = await r.json();
      if (!j.ok) throw new Error(j.message || "打开失败");
      return true;
    } catch (e) {
      if (window.Status && Status.toast) Status.toast("Notepad++", e.message, "err");
      nppFollow = false;
      syncNppBtn();
      return false;
    }
  }

  function syncNppBtn() {
    const btn = headbar && headbar.querySelector("#snap-npp");
    if (!btn) return;
    btn.classList.toggle("on", nppFollow);
    btn.style.borderColor = nppFollow ? "#d29922" : "";
    btn.title = nppFollow ? "已开启跟随：上一处/下一处自动在 Notepad++ 跳行（点击关闭）"
      : "把整段记录交给 Notepad++ 打开；开启后上一处/下一处自动跳到对应行";
  }

  async function toggleNpp() {
    if (!active) return;
    nppFollow = !nppFollow;
    syncNppBtn();
    if (nppFollow) {
      const lineNo = matches.length ? matches[matchIdx] : 1;
      const ok = await nppOpen(lineNo);
      if (ok && window.Status && Status.toast) {
        Status.toast("Notepad++", "已打开整段记录；上一处/下一处将自动同步跳行", "ok");
      }
    }
  }

  function setPages(s) {
    const el = document.getElementById("snap-pages");
    if (!el) return;
    const totalPages = Math.max(1, Math.ceil(s.totalLines / PAGE));
    if (totalPages <= 1) el.textContent = "共 " + s.totalLines.toLocaleString() + " 行";
    else el.textContent = "第 " + (s.page + 1) + " / " + totalPages + " 页 · 共 " + s.totalLines.toLocaleString() + " 行";
  }

  let matches = [];     // 命中行号（1-based，升序，可跳转部分）
  let totalMatches = 0; // 真实命中总数
  let matchIdx = 0;
  let curSpec = null;   // {regex:[], kws:[]} 或 {error}

  async function runSearch() {
    const qEl = document.getElementById("snap-q");
    const countEl = document.getElementById("snap-count");
    if (!qEl || !active) return;
    const s = tabs[active];
    const q = qEl.value.trim();
    const useRegex = !!(headbar && headbar.querySelector("#snap-regex").classList.contains("on"));
    curSpec = buildSpec(q, useRegex);
    matches = [];
    matchIdx = 0;
    if (curSpec && curSpec.error) { if (countEl) countEl.textContent = curSpec.error; return renderPage(s); }
    if (!q) { if (countEl) countEl.textContent = ""; return renderPage(s); }
    try {
      const r = await fetch("/api/termsnap/search?host=" + encodeURIComponent(s.host)
        + "&name=" + encodeURIComponent(s.name) + "&q=" + encodeURIComponent(q)
        + (useRegex ? "&regex=1" : ""));
      const j = await r.json();
      if (!j.ok) throw new Error(j.message || "搜索失败");
      matches = j.data.hits || [];
      totalMatches = j.data.total || matches.length;
      if (!matches.length) {
        if (countEl) countEl.textContent = "无匹配";
        return renderPage(s);
      }
      gotoMatch(0);
    } catch (e) {
      if (countEl) countEl.textContent = "搜索失败：" + e.message;
    }
  }

  async function gotoMatch(idx) {
    const countEl = document.getElementById("snap-count");
    if (!matches.length || !active) return;
    const s = tabs[active];
    matchIdx = ((idx % matches.length) + matches.length) % matches.length;
    const lineNo = matches[matchIdx];
    if (countEl) countEl.textContent = "第 " + (matchIdx + 1) + " / " + totalMatches.toLocaleString() + " 处 · 行 " + lineNo.toLocaleString()
      + (totalMatches > matches.length ? "（可跳转前 " + matches.length.toLocaleString() + " 处）" : "");
    // Notepad++ 跟随模式：命中定位交给 NPP（整段全文，无分页/缓冲限制），内嵌回放仅作快照视图
    if (nppFollow) { nppOpen(lineNo); return; }
    const targetPage = Math.floor((lineNo - 1) / PAGE);
    s.page = targetPage;
    await renderPage(s);
    scrollToLine(s, lineNo);
  }

  function scrollToLine(s, lineNo) {
    // 通过页内 bufMap 把文件行号映射到 buffer 行号（软换行行被正确计入）
    const idx = lineNo - 1 - s.page * PAGE;
    const bufLine = (s.bufMap && idx >= 0 && idx < s.bufMap.length) ? s.bufMap[idx] : Math.max(0, idx);
    try {
      // 目标行滚到视口内并稍留上文，避免估算偏差使其落在视口外
      s.term.scrollToLine(Math.max(0, bufLine - 2));
    } catch (e) {}
  }

  // ---------- 分页渲染 ----------
  async function renderPage(s, seq) {
    // 请求序号守卫：并发触发（快速上一处/下一处、搜索+翻页、窗口缩放）时，
    // 后完成但已过期的响应一律丢弃，保证内容/页码/计数三者一致
    const mySeq = (seq === undefined) ? ++s.renderSeq : seq;
    const start = s.page * PAGE;
    const statusEl = document.getElementById("snap-status");
    try {
      const r = await fetch("/api/termsnap/lines?host=" + encodeURIComponent(s.host)
        + "&name=" + encodeURIComponent(s.name) + "&start=" + start + "&count=" + PAGE);
      if (mySeq !== s.renderSeq) return; // 已有更新请求接管，本次作废
      if (!r.ok) throw new Error("HTTP " + r.status);
      const total = r.headers.get("X-Total-Lines");
      if (total !== null) s.totalLines = parseInt(total, 10) || s.totalLines;
      // 列宽跟随容器（FitAddon）：长行自动软换行，右侧不再截断；先 fit 取得实际 cols 再建映射
      try { s.fit.fit(); } catch (e) {}
      s.cols = Math.max(40, s.term.cols);
      s.term.resize(s.cols, Math.max(10, s.term.rows));
      alignScrollGrid(s);
      const chunk = await r.arrayBuffer();
      const text = TD.decode(chunk);
      const lines = text.split("\n");
      const out = [];
      const bufMap = [];   // bufMap[i] = 页内第 i 行在 buffer 中的起始行号（含软换行）
      let acc = 0;
      const pageStart = start + 1;
      for (let i = 0; i < lines.length; i++) {
        const lineNo = pageStart + i;
        // 先按显示宽度建立行号映射（注入的 ANSI 序列零显示宽度，不影响映射）
        bufMap[i] = acc;
        acc += Math.max(1, Math.ceil(dispWidth(lines[i]) / s.cols));
        const focus = matches.length > 0 && matchIdx < matches.length && matches[matchIdx] === lineNo;
        out.push(injectHi(lines[i], curSpec, focus));
      }
      s.bufMap = bufMap;
      // 动态 scrollback：本页软换行后的物理行数可能远超逻辑行数（长行×窄窗口），
      // 固定容量会裁掉页首内容导致 scrollToLine 失效——按实际物理行数扩容，整页必在缓冲内
      try { s.term.options.scrollback = acc + 300; } catch (e) {}
      s.term.reset();
      s.term.write(out.join("\n"));
      s.loaded = true;
      setPages(s);
      if (statusEl) statusEl.textContent = "";
    } catch (e) {
      if (statusEl) statusEl.textContent = "读取失败：" + e.message;
    }
  }

  function turnPage(s, delta) {
    const totalPages = Math.max(1, Math.ceil(s.totalLines / PAGE));
    const np = s.page + delta;
    if (np < 0 || np >= totalPages) return;
    s.page = np;
    renderPage(s);
  }

  // ---------- 激活 / 停用 ----------
  function activate(key) {
    const s = tabs[key];
    if (!s) return;
    // v2.22.14: 全量互斥——此前只隐藏"上一个激活"的 div，更早打开的回放 div 一直
    // display:block 叠在同一区域（回放层背景透明），下层滚到底的内容从底部透出
    //（表现为回放区底部露出别的记录的半行字）。改为遍历隐藏全部其他回放。
    Object.entries(tabs).forEach(([k, t]) => {
      t.div.style.display = k === key ? "block" : "none";
    });
    active = key;
    hideAllRealTerms();
    tabsEl.querySelectorAll(".tab").forEach((el) => {
      el.classList.toggle("active", el.dataset.snapKey === key);
    });
    // v2.22.13: 用户要求会话记录列表不显示选中绿框（取消 markListSel）
    if (titleEl) titleEl.textContent = "会话记录回放（只读） — " + labelOf(s.host) + " · " + fmtStart(s.name.replace(".snap", ""));
    document.body.classList.add("snap-active");
    const hb = ensureHeadbar();
    if (hb) hb.hidden = false;
    requestAnimationFrame(() => { refit(); setTimeout(refit, 80); });
    if (!s.loaded) {
      s.page = 0;
      initTotal(s);
    } else {
      renderPage(s);
    }
    if (window.renderSessionsUI) renderSessionsUI(); // v2.22.1: 左下角当前会话区同步快照卡片
  }

  async function initTotal(s) {
    // 先取总行数 → 默认显示末页（最新内容在文件尾部）
    const mySeq = ++s.renderSeq;
    try {
      const r = await fetch("/api/termsnap/lines?host=" + encodeURIComponent(s.host)
        + "&name=" + encodeURIComponent(s.name) + "&start=0&count=1");
      if (mySeq !== s.renderSeq) return; // 期间用户已搜索/翻页，本结果过期作废
      s.totalLines = parseInt(r.headers.get("X-Total-Lines") || "0", 10) || 0;
    } catch (e) { s.totalLines = 0; }
    const totalPages = Math.max(1, Math.ceil(s.totalLines / PAGE));
    s.page = totalPages - 1;
    renderPage(s);
  }

  function deactivate() {
    if (active && tabs[active]) tabs[active].div.style.display = "none";
    active = null;
    document.body.classList.remove("snap-active");
    if (headbar) headbar.hidden = true;
    if (window.renderSessionsUI) renderSessionsUI(); // v2.22.1: 会话区移除快照卡片
    if (welcomeEl) welcomeEl.hidden = false;
    // v2.22.13: 全局唯一选中——退出回放时清掉列表残留的选中绿框（.on/.active）
    if (snapListEl) snapListEl.querySelectorAll(".snap-seg-card").forEach((el) => el.classList.remove("on", "active"));
    if (tabsEl) tabsEl.querySelectorAll(".tab[data-snap-key]").forEach((el) => el.classList.remove("active"));
  }

  function onSessionSelected(sid) {
    if (sid && sid.startsWith && sid.startsWith(SESSION_KEY_PREFIX)) return;
    lastSession = sid;
    deactivate();
  }

  // ---------- 导出：Windows 另存为 + 后端写文件 + 完成提示 ----------
  async function exportTxt() {
    if (!active) return;
    const [hd, nm] = parseKey(active);
    const defaultName = labelOf(hd) + "-" + nm.replace(".snap", "") + ".txt";
    let dest = null;
    try {
      const api = window.pywebview && window.pywebview.api;
      if (api && typeof api.pick_save_path === "function") {
        dest = await api.pick_save_path(defaultName, "导出记录文本");
      }
    } catch (e) { dest = null; }
    if (!dest) {
      // 无对话框环境（浏览器调试）：回落浏览器下载
      if (!window.pywebview) { exportViaBlob(hd, nm, defaultName); return; }
      return;
    }
    const statusEl = document.getElementById("snap-status");
    const expBtn = document.getElementById("snap-export");
    if (expBtn) expBtn.disabled = true;
    if (statusEl) statusEl.textContent = "导出中…";
    try {
      const r = await fetch("/api/termsnap/export", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ host: hd, name: nm, dest }),
      });
      const j = await r.json();
      if (!j.ok) throw new Error(j.message || "导出失败");
      const size = (j.data && j.data.written) || 0;
      if (statusEl) statusEl.textContent = "";
      if (window.Status && Status.toast) {
        Status.toast("导出完成", "已保存到 " + dest + "（" + fmtSize(size) + "）", "ok");
      }
    } catch (e) {
      if (statusEl) statusEl.textContent = "";
      if (window.Status && Status.toast) Status.toast("导出失败", e.message, "err");
    } finally {
      if (expBtn) expBtn.disabled = false;
    }
  }

  async function exportViaBlob(hd, nm, defaultName) {
    try {
      const r = await fetch("/api/termsnap/text?host=" + encodeURIComponent(hd) + "&name=" + encodeURIComponent(nm));
      const j = await r.json();
      if (!j.ok) throw new Error(j.message || "导出失败");
      const blob = new Blob([j.text], { type: "text/plain;charset=utf-8" });
      const a = document.createElement("a");
      a.href = URL.createObjectURL(blob);
      a.download = defaultName;
      a.click();
      setTimeout(() => URL.revokeObjectURL(a.href), 3000);
    } catch (e) {
      if (window.Status && Status.toast) Status.toast("导出失败", e.message, "err");
    }
  }

  // ---------- 打开 / 关闭 ----------
  function open(hostDir, name) {
    const key = keyOf(hostDir, name);
    if (!tabs[key]) {
      const div = document.createElement("div");
      // v2.22.14: 不再写 inline position/height/width——它们会压过 CSS 的
      // #term-host > div 绝对定位隔离规则（inline 优先级更高），导致回放 div
      // 退回流式布局，多个回放同时可见时纵向叠加、底部裁出半行字。
      // 显隐完全交给 activate() 的全量互斥。
      div.style.display = "none";
      div.style.overflow = "hidden";
      div.className = "snap-replay";
      host.appendChild(div);
      const term = new Terminal({
        disableStdin: true,
        scrollback: PAGE + 500,
        fontSize: 13,
        fontFamily: 'Consolas, "Courier New", monospace',
        theme: theme(),
      });
      const fit = new FitAddon.FitAddon();
      term.loadAddon(fit);
      term.open(div);
      // 选中复制：Ctrl+C（有选区）/ Ctrl+Shift+C → 后端 Windows 剪贴板 API（绕过 WebView2 权限弹窗）
      term.attachCustomKeyEventHandler(async (ev) => {
        if (ev.type !== "keydown") return true;
        const hasSel = !!term.getSelection();
        if ((ev.ctrlKey && !ev.shiftKey && (ev.key === "c" || ev.key === "C") && hasSel)
          || (ev.ctrlKey && ev.shiftKey && (ev.key === "c" || ev.key === "C"))) {
          ev.preventDefault();
          ev.stopPropagation();
          const text = term.getSelection();
          if (!text) return true;
          try {
            await fetch("/api/clipboard/write", {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ text }),
            });
            if (window.Status && Status.toast) Status.toast("会话记录", "已复制选中内容到剪贴板", "ok", undefined, { compact: true });
          } catch (e) {
            if (window.Status && Status.toast) Status.toast("复制失败", e.message, "err");
          }
          return false;
        }
        return true;
      });
      // 滚动到 buffer 边界后继续滚动 → 自动翻页（连续浏览体验）
      div.addEventListener("wheel", (ev) => {
        if (!active || active !== key) return;
        const st = tabs[key];
        const buf = st.term.buffer.active;
        const atTop = buf.viewportY <= 0;
        const atBottom = buf.viewportY >= buf.length - st.term.rows;
        const now = Date.now();
        if (now - wheelTimer < 400) return;
        if (atTop && ev.deltaY < 0) { wheelTimer = now; turnPage(st, -1); }
        else if (atBottom && ev.deltaY > 0) { wheelTimer = now; turnPage(st, 1); }
      }, { passive: true });
      tabs[key] = { div, term, fit, host: hostDir, name, label: labelOf(hostDir), loaded: false, page: 0, totalLines: 0, cols: 160, renderSeq: 0 };
    }
    activate(key);
    renderTabs();
  }

  function close(key) {
    const s = tabs[key];
    if (!s) return;
    if (active === key) {
      deactivate();
      if (lastSession) {
        try { window.__selectSessionExternal && window.__selectSessionExternal(lastSession); } catch (e) {}
      }
    }
    try { s.term.dispose(); } catch (e) {}
    s.div.remove();
    delete tabs[key];
    const btn = tabsEl.querySelector('[data-snap-key="' + key + '"]');
    if (btn) btn.remove();
    if (window.renderSessionsUI) renderSessionsUI(); // v2.22.1: 会话区移除快照卡片
  }

  function refreshList() { loadList(); }
  // v2.22.13: 记录视图可见时轻量轮询（5s）——"记录中"绿标随后台收尾完成自动消失，
  // 新会话开始记录也自动出现；轮询仅在会话记录 tab 打开时进行
  setInterval(() => {
    if (snapViewOn && snapListEl && snapListEl.offsetParent !== null) loadList();
  }, 5000);
  function currentKey() { return active; }
  function isSnapshotMode() { return !!active; }
  function activeInfo() {
    if (!active || !tabs[active]) return null;
    const s = tabs[active];
    return { key: active, host: s.host, name: s.name, label: s.label, time: fmtStart(s.name.replace(".snap", "")) };
  }

  return { open, close, activate, deactivate, onSessionSelected, renderTabs, refreshList, currentKey, isSnapshotMode, isSnapViewOn: () => snapViewOn, activeInfo, openedInfos, tabs };

  // v2.22.8: 全部打开中的回放——当前会话区每开一个显示一张卡（此前只画 activeInfo 一张，
  // 用户开三个回放下面只显示一个）
  function openedInfos() {
    return Object.entries(tabs).map(([key, s]) => ({
      key,
      label: labelOf(s.host),
      time: fmtStart(s.name.replace(".snap", "")),
      active: key === active,
    }));
  }
})();
window.SnapMgr = SnapMgr;

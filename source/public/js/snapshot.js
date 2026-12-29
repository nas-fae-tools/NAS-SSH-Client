/* v2.23 会话记录：独立只读文本、逐处高亮、每标签搜索状态；实时 SSH 继续后台接收。 */
const SnapMgr = (() => {
  const host = document.getElementById("term-host");
  const tabsEl = document.getElementById("tabs");
  const titleEl = document.getElementById("term-title");
  const welcomeEl = document.getElementById("terminal-welcome");
  const snapListEl = document.getElementById("snap-list");
  const savedListEl = document.getElementById("saved-list");
  const sideTabSaved = document.getElementById("side-tab-saved");
  const sideTabSnap = document.getElementById("side-tab-snap");

  const PAGE = 1000;
  const tabs = {};
  let active = null;
  let lastSession = null;
  let snapViewOn = false;
  let recordTotal = null;
  let recordHosts = null, listError = "", listRequestSeq = 0, listPending = false;
  let renderedListHtml = "";
  let recordScrollTop = 0, savedScrollTop = 0;
  let headbar = null;
  const SESSION_KEY_PREFIX = "__snap__";

  function keyOf(hostDir, name) { return SESSION_KEY_PREFIX + hostDir + "/" + name; }
  function parseKey(key) { return key.slice(SESSION_KEY_PREFIX.length).split("/"); }
  function labelOf(dirName) { return (dirName || "").replace(/-[0-9a-f]{8}$/i, "") || dirName || "未知主机"; }
  function recordLabel(hostDir, name, segment) {
    const record = segment || recordHosts?.find(h => h.dir === hostDir)?.segs.find(s => s.name === name);
    const sns = Array.isArray(record?.device_sns) ? record.device_sns.filter(s => typeof s === "string") : [];
    const label = typeof record?.label === "string" ? record.label : labelOf(hostDir);
    if (!label) return name.replace(/\.snap$/, "").slice(0, 15) + (sns.length ? "_" + sns.join(" / ") : "");
    return label + (sns.length ? " · " + sns.join(" / ") : "");
  }
  function recordTitle(s) {
    return "会话记录（只读文本） — " + s.label + " · " + fmtStart(s.name.replace(".snap", ""));
  }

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
  // ---------- 左栏：视图切换 + 搜索过滤 + 设置面板（排除 IP） ----------
  const snapToolbarEl = document.getElementById("snap-toolbar");
  const savedToolbarEl = document.getElementById("saved-toolbar");
  const snapFilterSummary = document.getElementById("snap-filter-summary");
  let filterText = "";
  const snapFilterEl = document.getElementById("snap-filter");
  if (snapFilterEl) snapFilterEl.addEventListener("input", () => {
    filterText = snapFilterEl.value.trim().toLowerCase();
    recordScrollTop = 0;
    snapListEl.scrollTop = 0;
    renderList();
  });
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
        Status.toast("记录清理", "清理完成：删除 " + (d.removed || 0) + " 个记录段，当前总量 " + (st / 1024 / 1024 / 1024).toFixed(2) + " GB" + (d.protected_unarchived ? "；保留 " + d.protected_unarchived + " 条未完成 NAS 备份的记录" : ""), "ok");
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
  // 两个徽标始终各自显示总数；筛选结果单独显示，加载失败不伪装成 0。
  function updateRecordCount() {
    const count = document.getElementById("snap-total-count");
    const description = recordTotal === null ? (listError ? "加载失败" : "正在加载")
      : "共 " + recordTotal.toLocaleString() + " 段记录" + (listError ? "，刷新失败，显示上次结果" : "");
    count.textContent = recordTotal === null ? (listError ? "?" : "…") : recordTotal > 999 ? "999+" : String(recordTotal);
    count.title = description;
    count.classList.toggle("is-stale", !!listError);
    sideTabSnap.title = "会话记录 · " + description;
    sideTabSnap.setAttribute("aria-label", "会话记录，" + description);
  }
  function syncSideTabs() {
    for (const [tab, selected] of [[sideTabSaved, !snapViewOn], [sideTabSnap, snapViewOn]]) {
      tab.classList.toggle("on", selected);
      tab.setAttribute("aria-selected", String(selected));
      tab.tabIndex = selected ? 0 : -1;
    }
  }
  function showSavedView() {
    if (snapViewOn) recordScrollTop = snapListEl.scrollTop;
    savedListEl.hidden = false;
    snapListEl.hidden = true;
    if (snapToolbarEl) snapToolbarEl.hidden = true;
    if (savedToolbarEl) savedToolbarEl.hidden = false;
    if (snapViewOn) savedListEl.scrollTop = savedScrollTop;
    snapViewOn = false;
    syncSideTabs();
  }
  function showSnapView() {
    if (!snapViewOn) savedScrollTop = savedListEl.scrollTop;
    savedListEl.hidden = true;
    snapListEl.hidden = false;
    if (snapToolbarEl) snapToolbarEl.hidden = false;
    if (savedToolbarEl) savedToolbarEl.hidden = true;
    if (!snapViewOn) snapListEl.scrollTop = recordScrollTop;
    snapViewOn = true;
    syncSideTabs();
    loadList();
  }
  sideTabSaved.addEventListener("click", showSavedView);
  sideTabSnap.addEventListener("click", showSnapView);
  for (const tab of [sideTabSaved, sideTabSnap]) tab.addEventListener("keydown", (e) => {
    if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(e.key)) return;
    e.preventDefault();
    const next = e.key === "Home" ? sideTabSaved : e.key === "End" ? sideTabSnap
      : tab === sideTabSaved ? sideTabSnap : sideTabSaved;
    next.click();
    next.focus();
  });


  async function loadList() {
    const seq = ++listRequestSeq;
    listPending = true;
    try {
      const r = await fetch("/api/termsnap/list");
      const j = await r.json();
      if (seq !== listRequestSeq) return;
      if (!r.ok || !j.ok) throw new Error(j.message || "记录列表加载失败");
      recordHosts = (j.data && j.data.hosts) || [];
      recordTotal = recordHosts.reduce((n, h) => n + h.segs.length, 0);
      let renamed = false;
      Object.values(tabs).forEach(s => {
        const segment = recordHosts.find(h => h.dir === s.host)?.segs.find(r => r.name === s.name);
        if (!segment) return;
        const label = recordLabel(s.host, s.name, segment);
        if (label !== s.label) { s.label = label; renamed = true; }
      });
      if (renamed) {
        renderTabs();
        if (current() && titleEl) titleEl.textContent = recordTitle(current());
        if (window.renderSessionsUI) renderSessionsUI();
      }
      listError = "";
    } catch (e) {
      if (seq !== listRequestSeq) return;
      listError = e.message || "记录列表加载失败";
    } finally {
      if (seq === listRequestSeq) listPending = false;
    }
    updateRecordCount();
    renderList();
  }

  function renderList() {
    let hosts = recordHosts || [];
    if (filterText) hosts = hosts.map(h => ({ ...h,
      segs: h.segs.filter(s => recordLabel(h.dir, s.name, s).toLowerCase().includes(filterText)),
    })).filter(h => h.segs.length);
    const matches = hosts.reduce((n, h) => n + h.segs.length, 0);
    if (snapFilterSummary) {
      snapFilterSummary.hidden = !listError && (!filterText || recordTotal === null);
      snapFilterSummary.textContent = (listError ? (recordTotal === null ? "列表加载失败，稍后自动重试" : "刷新失败，显示上次结果") : "")
        + (listError && filterText && recordTotal !== null ? " · " : "")
        + (filterText && recordTotal !== null ? `匹配 ${matches.toLocaleString()} / 共 ${recordTotal.toLocaleString()} 段记录` : "");
    }
    if (recordTotal === null) {
      snapListEl.innerHTML = '<li class="empty">' + (listError ? "记录列表加载失败：" + esc(listError) : "正在加载记录…") + "</li>";
      return;
    }
    if (!matches) {
      snapListEl.innerHTML = '<li class="empty">' + (filterText ? "无匹配的会话记录。" : "暂无记录。终端输出会自动全程保留，<br>断开重连后可在此回看。") + "</li>";
      return;
    }
    // v2.22.2: 与 SSH 会话列表同款的卡片样式——名称 + 记录徽标，下行时间/大小，无右侧操作按钮
    let html = "";
    hosts.forEach((h) => {
      h.segs.forEach((s) => {
        const hostLabel = recordLabel(h.dir, s.name, s);
        const live = !!s.active;  // v2.22.13: 段仍在写入（会话未收尾）→ 绿色"记录中"
        html += '<li class="session-item snap-seg-card" data-host="' + esc(h.dir) + '" data-name="' + esc(s.name) + '"'
          + ' title="' + esc(hostLabel) + " · " + esc(fmtStart(s.start)) + " · " + fmtSize(s.size) + (live ? " · 记录中" : "") + '">'
          + '<span class="dot snap-dot' + (live ? " snap-dot-live" : "") + '"></span>'
          + '<div class="meta"><div class="name"><span class="snap-badge">记录</span>' + esc(hostLabel) + (live ? '<span class="snap-live">记录中</span>' : "") + "</div>"
          + '<div class="sub">' + esc(fmtStart(s.start)) + " · " + fmtSize(s.size) + (live ? " · 记录中" : "") + "</div></div>"
          + "</li>";
      });
    });
    // 相同列表不重建节点；后台刷新与视图切换都保留阅读位置。
    if (renderedListHtml === html && snapListEl.querySelector(".snap-seg-card")) return;
    if (snapViewOn) recordScrollTop = snapListEl.scrollTop;
    snapListEl.innerHTML = html;
    renderedListHtml = html;
    if (snapViewOn) snapListEl.scrollTop = recordScrollTop;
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
    const label = tabs[key]?.label || recordLabel(hostDir, name);
    t.title = "会话记录回放（只读） · " + label + " · " + fmtStart(name.replace(".snap", ""));
    t.innerHTML = '<span class="tdot snap"></span>' + esc(label) + " " + esc(fmtStart(name.replace(".snap", "")));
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

  // ---------- 每条记录独立的文本搜索、分页和定位 ----------
  function hideAllRealTerms() {
    if (window.TermMgr && typeof TermMgr.show === "function") TermMgr.show(null);
    if (welcomeEl) welcomeEl.hidden = true;
  }

  function current() { return active && tabs[active]; }
  function isOpen(s) { return tabs[s.key] === s; }
  function apiUrl(s, method) {
    return "/api/termsnap/" + method + "?host=" + encodeURIComponent(s.host)
      + "&name=" + encodeURIComponent(s.name);
  }

  function ensureHeadbar() {
    if (headbar) return headbar;
    headbar = document.createElement("div");
    headbar.className = "snap-headbar";
    headbar.hidden = true;
    headbar.innerHTML = '<div class="snap-search-row">'
      + '<input autocomplete="off" type="search" id="snap-q" aria-label="在整段记录中查找" placeholder="查找文本…  Enter 下一处" maxlength="4096">'
      + '<button type="button" class="btn btn-sm" id="snap-case" aria-pressed="false" title="区分大小写">Aa</button>'
      + '<button type="button" class="btn btn-sm" id="snap-regex" aria-pressed="false" title="正则表达式">.*</button>'
      + '<button type="button" class="btn btn-sm" id="snap-prev" title="Shift+Enter / Shift+F3">上一处</button>'
      + '<button type="button" class="btn btn-sm" id="snap-next" title="Enter / F3">下一处</button>'
      + '<span id="snap-count" role="status" aria-live="polite"></span></div>'
      + '<div class="snap-page-row">'
      + '<button type="button" class="btn btn-sm" id="snap-page-prev">上一页</button>'
      + '<span class="snap-dim" id="snap-pages"></span>'
      + '<button type="button" class="btn btn-sm" id="snap-page-next">下一页</button>'
      + '<button type="button" class="btn btn-sm" id="snap-refresh">刷新记录</button>'
      + '<label class="snap-wrap-label"><input id="snap-wrap" type="checkbox" checked>自动换行</label>'
      + '<label class="snap-wrap-label" title="默认每条命令仅展示末尾 100 行，搜索和导出使用全文"><input id="snap-full" type="checkbox">显示完整输出</label>'
      + '<details class="snap-export-actions"><summary class="btn btn-sm">导出与分享 ▾</summary><div>'
      + '<button type="button" class="btn btn-sm" id="snap-export">导出 TXT</button>'
      + '<button type="button" class="btn btn-sm" id="snap-npp" title="在 Notepad++ 中打开当前记录（仅本次）">Notepad++</button>'
      + '<button type="button" class="btn btn-sm" id="snap-archive">上传 NAS</button></div></details>'
      + '<span class="snap-dim" id="snap-status" role="status"></span></div>';
    document.querySelector("#terminal-pane > .pane-head").after(headbar);
    const actions = headbar.querySelector('.snap-page-row');
    const menu = actions.querySelector('.snap-export-actions');
    document.addEventListener('click', e => { if (!menu.querySelector('summary').contains(e.target)) menu.open=false; });
    menu.addEventListener('keydown', e => {
      if (e.key === 'Escape') { menu.open=false; menu.querySelector('summary').focus(); }
    });
    const badge = document.createElement('span'); badge.className='snap-readonly'; badge.textContent='只读回放';
    const pageBar = document.createElement('div');pageBar.className='snap-bottom';
    for (const id of ['snap-page-prev','snap-pages','snap-page-next','snap-status']) pageBar.append(headbar.querySelector('#'+id));
    host.after(pageBar);
    actions.prepend(badge); headbar.prepend(actions);
    const query = headbar.querySelector("#snap-q");
    query.addEventListener("input", e => {
      const s = current();
      if (!s) return;
      s.q = query.value;
      invalidateSearch(s);
      if (!e.isComposing) scheduleSearch(s);
    });
    query.addEventListener("compositionend", () => { const s = current(); if (s) scheduleSearch(s); });
    query.addEventListener("keydown", e => {
      if (e.key !== "Enter" || e.isComposing) return;
      e.preventDefault(); e.stopPropagation();
      findNext(e.shiftKey ? -1 : 1);
    });
    for (const [id, prop] of [["snap-case", "caseSensitive"], ["snap-regex", "useRegex"]]) {
      headbar.querySelector("#" + id).addEventListener("click", () => {
        const s = current(); if (!s) return;
        s[prop] = !s[prop]; invalidateSearch(s); runSearch(s);
      });
    }
    headbar.querySelector("#snap-prev").onclick = () => findNext(-1);
    headbar.querySelector("#snap-next").onclick = () => findNext(1);
    document.getElementById("snap-page-prev").onclick = () => turnPage(current(), -1);
    document.getElementById("snap-page-next").onclick = () => turnPage(current(), 1);
    headbar.querySelector("#snap-refresh").onclick = async () => {
      const s = current(); if (!s) return;
      if (await renderPage(s, s.page) && s.q) runSearch(s);
    };
    headbar.querySelector("#snap-wrap").onchange = e => {
      const s = current(); if (!s) return;
      s.wrap = e.target.checked; s.div.classList.toggle("snap-nowrap", !s.wrap);
    };
    headbar.querySelector("#snap-full").onchange = e => {
      const s = current(); if (!s) return;
      s.fullOutput = e.target.checked;
      renderPage(s, 0, true);
    };
    headbar.querySelector("#snap-export").onclick = exportTxt;
    headbar.querySelector("#snap-archive").onclick = () => {
      const s = current();
      if (s && window.RecordArchive && window.confirm(`将「${s.label}」的这段会话记录上传至已配置的归档 NAS？`) && current()===s) RecordArchive.upload(s.host, s.name);
    };
    headbar.querySelector("#snap-npp").onclick = async () => {
      const s = current(); if (!s) return;
      await nppOpen(s, s.matches[s.matchIdx]?.line || s.lineNumbers?.[0] || s.page * PAGE + 1);
    };
    return headbar;
  }

  function syncHead(s) {
    if (!isOpen(s) || current() !== s || !headbar) return;
    const q = headbar.querySelector("#snap-q");
    if (q.value !== s.q) q.value = s.q;
    for (const [id, value] of [["snap-case", s.caseSensitive], ["snap-regex", s.useRegex]]) {
      const b = headbar.querySelector("#" + id);
      b.classList.toggle("on", value); b.setAttribute("aria-pressed", String(value));
    }
    headbar.querySelector("#snap-wrap").checked = s.wrap;
    headbar.querySelector("#snap-full").checked = !!s.fullOutput;
    headbar.querySelector("#snap-full").disabled = !!s.q || s.loading;
    const m = s.matches[s.matchIdx];
    headbar.querySelector("#snap-count").textContent = s.searching ? "正在查找…"
      : s.searchError || (m ? `${s.matchIdx + 1} / ${s.matchTotal.toLocaleString()} 处 · 第 ${m.line} 行`
        + (s.limited ? `（可跳转前 ${s.matches.length.toLocaleString()} 处）` : "")
        : s.searched && s.q ? "无匹配" : "");
    for (const id of ["snap-prev", "snap-next"]) headbar.querySelector("#" + id).disabled = !s.matches.length || s.searching;
    const totalPages = Math.max(1, Math.ceil(s.totalLines / PAGE));
    document.getElementById("snap-pages").textContent = `${s.page + 1} / ${totalPages} 页 · ${s.totalLines.toLocaleString()} 行`;
    if (s.sourceTotal > s.totalLines) document.getElementById("snap-pages").textContent += `（全文 ${s.sourceTotal.toLocaleString()} 行）`;
    document.getElementById("snap-page-prev").disabled = s.loading || s.page === 0;
    document.getElementById("snap-page-next").disabled = s.loading || s.page + 1 >= totalPages;
    headbar.querySelector("#snap-refresh").disabled = s.loading;
    document.getElementById("snap-status").textContent = s.status || "只读 · 选中文字 Ctrl+C 复制";
  }

  function invalidateSearch(s) {
    clearTimeout(s.searchTimer);
    s.searchController?.abort();
    s.searchSeq++; s.navSeq++;
    s.matches = []; s.matchIdx = -1; s.matchTotal = 0;
    s.searching = false; s.searched = false; s.searchError = "";
    s.pendingMatch = false;
    drawPage(s); syncHead(s);
    if (s.loaded && s.compact !== (!s.fullOutput && !s.q)) renderPage(s, 0);
  }
  function scheduleSearch(s) { s.searchTimer = setTimeout(() => runSearch(s), 250); }

  async function runSearch(s) {
    if (!s || !isOpen(s)) return;
    invalidateSearch(s);
    if (!s.q) return;
    const seq = s.searchSeq;
    s.searching = true; syncHead(s);
    const controller = s.searchController = new AbortController();
    try {
      const r = await fetch(apiUrl(s, "search") + "&q=" + encodeURIComponent(s.q)
        + (s.useRegex ? "&regex=1" : "") + (s.caseSensitive ? "&case=1" : ""), { signal: controller.signal });
      const j = await r.json();
      if (!isOpen(s) || seq !== s.searchSeq) return;
      if (!j.ok) throw new Error(j.message || "搜索失败");
      s.matches = j.data.matches || [];
      s.matchTotal = j.data.match_total || 0;
      s.totalLines = j.data.total_lines;
      s.limited = !!j.data.limited;
      s.searched = true; s.searching = false;
      if (s.matches.length) {
        if (current() === s) await gotoMatch(s, 0);
        else { s.matchIdx = 0; s.pendingMatch = true; }
      } else drawPage(s);
    } catch (e) {
      if (!isOpen(s) || seq !== s.searchSeq || e.name === "AbortError") return;
      s.searchError = e.message; s.searched = true;
    } finally {
      if (isOpen(s) && seq === s.searchSeq) { s.searching = false; syncHead(s); }
    }
  }

  function findNext(delta) {
    const s = current(); if (!s) return;
    if (!s.searched && !s.searching) { runSearch(s); return; }
    if (!s.searching) gotoMatch(s, s.matchIdx + delta);
  }
  async function gotoMatch(s, index) {
    if (!isOpen(s) || !s.matches.length) return;
    const nav = ++s.navSeq;
    s.matchIdx = (index % s.matches.length + s.matches.length) % s.matches.length;
    const m = s.matches[s.matchIdx];
    const page = Math.floor((m.line - 1) / PAGE);
    syncHead(s);
    if (!s.loaded || s.page !== page || s.loading || s.compact) {
      if (!await renderPage(s, page)) return;
    } else drawPage(s);
    if (nav !== s.navSeq) return;
    if (current() !== s) { s.pendingMatch = true; return; }
    const mark = s.div.querySelector("mark.snap-match-current");
    if (mark) mark.scrollIntoView({ block: "center", inline: "center" });
  }

  // 不使用 innerHTML 放入日志：记录中的 HTML/脚本只是可选择的文本。
  function drawPage(s) {
    if (!s.loaded) return;
    const byLine = new Map();
    s.matches.forEach((m, index) => {
      if (!byLine.has(m.line)) byLine.set(m.line, []);
      byLine.get(m.line).push({ ...m, index });
    });
    const top = s.div.scrollTop, left = s.div.scrollLeft;
    const fragment = document.createDocumentFragment();
    s.lines.forEach((text, i) => {
      const fold = s.folds?.[i];
      if (fold) {
        const button = document.createElement("button");
        button.type = "button"; button.className = "btn btn-sm snap-output-fold";
        button.textContent = `已折叠 ${fold.count.toLocaleString()} 行 · 保留末尾 100 行 · 展开全文`;
        button.onclick = () => {
          s.fullOutput = true;
          renderPage(s, Math.floor((fold.first - 1) / PAGE));
        };
        fragment.append(button); return;
      }
      const lineNumber = s.lineNumbers?.[i] ?? s.start + i + 1;
      const row = document.createElement("div");
      row.className = "snap-text-line";
      if (/^\[SSH (连接中断|重新连接|会话已关闭) · /.test(text)) row.classList.add("snap-connection-event");
      row.dataset.line = String(lineNumber);
      const content = document.createElement("span");
      content.className = "snap-line-content";
      let pos = 0;
      for (const m of byLine.get(lineNumber) || []) {
        content.append(document.createTextNode(text.slice(pos, m.start)));
        const mark = document.createElement("mark");
        mark.className = m.index === s.matchIdx ? "snap-match-current" : "snap-match";
        if (m.start === m.end) mark.classList.add("snap-zero-match");
        mark.dataset.matchIndex = m.index;
        mark.textContent = text.slice(m.start, m.end);
        if (m.index === s.matchIdx) mark.setAttribute("aria-current", "true");
        content.append(mark); pos = m.end;
      }
      content.append(document.createTextNode(text.slice(pos)));
      row.append(content); fragment.append(row);
    });
    s.div.replaceChildren(fragment);
    s.div.scrollTop = top; s.div.scrollLeft = left;
  }

  async function renderPage(s, page, tail = false) {
    s.pageController?.abort();
    const controller = s.pageController = new AbortController();
    const seq = ++s.renderSeq;
    const compact = !s.fullOutput && !s.q;
    s.loading = true; s.status = "读取中…"; syncHead(s);
    try {
      const r = await fetch(apiUrl(s, "lines") + `&format=text&start=${page * PAGE}&count=${PAGE}`
        + (tail ? "&tail=1" : "") + (compact ? "&compact=1" : ""), { signal: controller.signal });
      const j = await r.json();
      if (!isOpen(s) || seq !== s.renderSeq) return false;
      if (!j.ok) throw new Error(j.message || "读取失败");
      s.totalLines = j.data.total_lines;
      s.sourceTotal = j.data.source_total_lines || s.totalLines;
      s.lineNumbers = j.data.line_numbers; s.folds = j.data.folds; s.compact = compact;
      s.start = j.data.start; s.page = Math.floor(s.start / PAGE);
      s.lines = j.data.lines; s.loaded = true; s.status = "";
      drawPage(s);
      s.div.scrollTop = tail ? s.div.scrollHeight : 0;
      return true;
    } catch (e) {
      if (isOpen(s) && seq === s.renderSeq && e.name !== "AbortError") s.status = "读取失败：" + e.message;
      return false;
    } finally {
      if (isOpen(s) && seq === s.renderSeq) { s.loading = false; syncHead(s); }
    }
  }
  function turnPage(s, delta) {
    if (!s || s.loading) return;
    const page = s.page + delta;
    if (page < 0 || page >= Math.ceil(s.totalLines / PAGE)) return;
    s.navSeq++; renderPage(s, page);
  }

  async function nppOpen(s, line) {
    try {
      const r = await fetch("/api/termsnap/npp-open", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ host: s.host, name: s.name, line, label: s.label }),
      });
      const j = await r.json();
      if (!j.ok) throw new Error(j.message || "打开失败");
    } catch (e) {
      if (window.Status) Status.toast("Notepad++", e.message, "err");
    }
  }

  document.addEventListener("keydown", e => {
    const s = current(); if (!s || e.isComposing) return;
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "f") {
      e.preventDefault(); e.stopPropagation();
      const q = headbar.querySelector("#snap-q"); q.focus(); q.select();
    } else if (e.key === "F3") {
      e.preventDefault(); e.stopPropagation(); findNext(e.shiftKey ? -1 : 1);
    }
  }, true);

  function activate(key) {
    const s = tabs[key]; if (!s) return;
    active = key;
    hideAllRealTerms();
    Object.entries(tabs).forEach(([k, t]) => { t.div.style.display = k === key ? "block" : "none"; });
    tabsEl.querySelectorAll(".tab").forEach(el => el.classList.toggle("active", el.dataset.snapKey === key));
    if (titleEl) titleEl.textContent = recordTitle(s);
    document.body.classList.add("snap-active");
    ensureHeadbar().hidden = false;
    syncHead(s);
    // 焦点离开隐藏的 SSH textarea，阅读记录时的键盘输入不会进入实况连接。
    s.div.focus({ preventScroll: true });
    if (s.pendingMatch) { s.pendingMatch = false; gotoMatch(s, s.matchIdx); }
    else if (!s.loaded && !s.loading) renderPage(s, 0, true);
    if (window.renderSessionsUI) renderSessionsUI();
  }

  function deactivate() {
    Object.values(tabs).forEach(s => { s.div.style.display = "none"; });
    active = null;
    document.body.classList.remove("snap-active");
    if (headbar) headbar.hidden = true;
    if (window.renderSessionsUI) renderSessionsUI();
    if (welcomeEl) welcomeEl.hidden = false;
    if (tabsEl) tabsEl.querySelectorAll(".tab[data-snap-key]").forEach(el => el.classList.remove("active"));
  }
  function onSessionSelected(sid) {
    if (sid && sid.startsWith(SESSION_KEY_PREFIX)) return;
    lastSession = sid; deactivate();
  }

  // ---------- 导出：Windows 另存为 + 后端写文件 + 完成提示 ----------
  async function exportTxt() {
    if (!active) return;
    const [hd, nm] = parseKey(active);
    let defaultName = nm.replace(".snap", "") + ".txt";
    try {
      const r = await fetch('/api/termsnap/archive/identity?host=' + encodeURIComponent(hd) + '&name=' + encodeURIComponent(nm));
      const j = await r.json();
      if (j.ok && j.data?.export_name) defaultName = j.data.export_name;
    } catch (_) { /* Keep the recording's unique timestamp suffix without inventing a label. */ }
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
      div.className = "snap-replay";
      div.style.display = "none";
      div.tabIndex = 0;
      div.setAttribute("role", "region");
      div.setAttribute("aria-label", "会话记录，只读文本");
      host.appendChild(div);
      div.addEventListener("keydown", e => {
        if (!(e.ctrlKey && e.key.toLowerCase() === "c")) return;
        const selection = window.getSelection();
        if (!selection || !div.contains(selection.anchorNode) || !div.contains(selection.focusNode)) return;
        const text = selection.toString();
        if (!text) return;
        e.preventDefault(); e.stopPropagation();
        fetch("/api/clipboard/write", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ text }) })
          .then(r => r.json()).then(j => { if (!j.ok) throw new Error(j.message || "复制失败"); })
          .catch(error => { if (window.Status) Status.toast("复制失败", error.message, "err"); });
      });
      tabs[key] = { key, div, host: hostDir, name, label: recordLabel(hostDir, name),
        loaded: false, loading: false, page: 0, start: 0, totalLines: 0, lines: [], renderSeq: 0,
        q: "", useRegex: false, caseSensitive: false, matches: [], matchIdx: -1, matchTotal: 0,
        searchSeq: 0, navSeq: 0, searched: false, searching: false, searchError: "", wrap: true };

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
    clearTimeout(s.searchTimer);
    s.searchController?.abort();
    s.pageController?.abort();
    s.div.remove();
    delete tabs[key];
    const btn = tabsEl.querySelector('[data-snap-key="' + key + '"]');
    if (btn) btn.remove();
    if (window.renderSessionsUI) renderSessionsUI(); // v2.22.1: 会话区移除快照卡片
  }

  function refreshList() { return loadList(); }
  // 两个徽标同时可见：启动读取，侧栏显示时刷新；隐藏侧栏不轮询。
  updateRecordCount();
  renderList();
  loadList();
  setInterval(() => {
    if (!listPending && sideTabSnap.offsetParent !== null) loadList();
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
      label: s.label,
      time: fmtStart(s.name.replace(".snap", "")),
      active: key === active,
    }));
  }
})();
window.SnapMgr = SnapMgr;

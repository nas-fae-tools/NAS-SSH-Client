/* 主逻辑：连接管理、会话渲染、状态联动 */
(() => {
  const sessions = {}; // sid -> {sid,name,host,port,username,status,last_error}
  const order = [];    // sid 顺序数组，驱动左侧列表与顶部标签页的排列，支持拖拽重排
  const LS_SESSION_ORDER = "ugreen-nas-ssh-session-order";
  const LS_KEY = "ugreen-nas-ssh-saved-conns";
  let savedConns = []; // 改为从后端持久化文件加载

  // ---------- 界面百分比设置 ----------
  const FONT_BASE = 12;
  const DEFAULTS_PCT = { sidebar: 22, sftp: 32, font: 108 };
  const UI_RANGES = { sidebar: [10, 45], sftp: [15, 60], font: [50, 300] };
  let uiPctTemp = { ...DEFAULTS_PCT };

  // 从后端注入的 <html data-settings> 读取持久化 UI 状态（避免 WebView2 localStorage 不可靠）
  function readAppSettings() {
    try {
      const raw = document.documentElement.dataset.settings;
      if (raw) {
        // 后端已对 & " 做 HTML 转义，这里先反转义再 JSON.parse，避免属性损坏
        const decoded = raw.replace(/&quot;/g, '"').replace(/&amp;/g, "&");
        const obj = JSON.parse(decoded);
        return obj && typeof obj === "object" ? obj : {};
      }
    } catch (e) {
      console.warn("[readAppSettings] 解析失败，使用默认设置：", e);
    }
    return {};
  }

  // 增量持久化 UI 状态到后端 settings.json（前端每次调整布局都调用）
  function saveUiState(patch) {
    try {
      if (window.pywebview?.api?.save_ui_state) {
        window.pywebview.api.save_ui_state(patch);
      }
    } catch (e) {}
  }

  function readUiSettings() {
    const s = readAppSettings();
    const up = s.ui_pct;
    if (up && typeof up.sidebar === "number" && typeof up.sftp === "number" && typeof up.font === "number") {
      return { sidebar: up.sidebar, sftp: up.sftp, font: up.font };
    }
    return { ...DEFAULTS_PCT };
  }

  function pctToPixels(opts) {
    const winW = window.innerWidth || 1180;
    const sidebarPx = Math.max(180, Math.min(Math.round(winW * 0.45), Math.round(winW * opts.sidebar / 100)));
    const sftpPx = Math.max(220, Math.min(Math.round(winW * 0.6), Math.round(winW * opts.sftp / 100)));
    const fontPx = Math.max(8, Math.min(32, Math.round(FONT_BASE * opts.font / 100)));
    return { sidebar: sidebarPx, sftp: sftpPx, font: fontPx };
  }

  function writeUiPctFromPixels(sidebarPx, sftpPx) {
    try {
      const winW = window.innerWidth || 1180;
      const cur = readUiSettings();
      const next = {
        sidebar: Math.max(UI_RANGES.sidebar[0], Math.min(UI_RANGES.sidebar[1], Math.round(sidebarPx / winW * 100))),
        sftp: Math.max(UI_RANGES.sftp[0], Math.min(UI_RANGES.sftp[1], Math.round(sftpPx / winW * 100))),
        font: cur.font,
      };
      saveUiState({ ui_pct: next });
    } catch (e) {}
  }

  function applyUiSettings(opts) {
    opts = opts || readUiSettings();
    const px = pctToPixels(opts);
    const sidebar = document.querySelector(".sidebar");
    const sftpPane = document.getElementById("sftp-pane");
    if (sidebar) sidebar.style.width = px.sidebar + "px";
    if (sftpPane) sftpPane.style.width = px.sftp + "px";
    try { TermMgr.setFontSize(px.font); } catch (e) {}
  }

  // ---------- 工具 ----------
  function parseConn(text) {
    text = (text || "").trim();
    if (!text) throw new Error("连接串为空");
    let start = text.indexOf("{");
    let end = text.lastIndexOf("}");
    if (start !== -1 && end > start) {
      const obj = JSON.parse(text.slice(start, end + 1));
      const host = obj.ip || obj.host || obj.hostname;
      const port = obj.port || obj.ports;
      if (!host) throw new Error("JSON 缺少 ip / host");
      if (port == null) throw new Error("JSON 缺少 port");
      return { host: String(host).trim(), port: parseInt(port, 10) };
    }
    const m = text.match(/^\s*([^:\s]+)\s*:?\s*(\d{1,5})\s*$/);
    if (m) return { host: m[1].trim(), port: parseInt(m[2], 10) };
    throw new Error("无法识别，请用 {\"ip\":\"...\",\"port\":...} 或 host:port");
  }

  function dotClass(status) {
    return status === "connected" ? "dot-green"
      : status === "error" ? "dot-red"
      : status === "connecting" ? "dot-amber"
      : "dot-gray";
  }

  // 终端状态实时同步到左侧会话列表 / 标签页
  window.addEventListener("termstatus", (ev) => {
    const { sid, status } = ev.detail || {};
    if (!sid || !sessions[sid]) return;
    sessions[sid].status = status;
    render();
  });

  // 后端在连接成功 / sudo 提权完成后主动推送的设备信息，立即渲染到面板
  window.addEventListener("devicedata", (ev) => {
    const { sid, data } = ev.detail || {};
    if (!sid) return;
    try { DeviceInfo.renderData(sid, data); } catch (e) {}
  });
  function statusText(s) {
    return { connected: "已连接", error: "连接失败", connecting: "连接中…", init: "初始化", closed: "已停止", stopped: "已停止" }[s] || s;
  }

  // ---------- 弹窗 ----------
  const modal = document.getElementById("conn-modal");
  let editingSavedKey = null; // 非空表示正在编辑某条已保存连接
  const saveWrap = document.getElementById("f-save-wrap");
  function clearConnForm() {
    const set = (id, v) => { const el = document.getElementById(id); if (el) el.value = v; };
    set("f-name", "");
    set("f-conn", "");
    set("f-host", "");
    set("f-port", "22");
    set("f-user", "");
    set("f-pass", "");
    set("f-key", "");
    set("f-keypass", "");
    const parseR = document.getElementById("f-parse-result");
    if (parseR) { parseR.textContent = ""; parseR.className = "parse-result"; }
    const sud = document.getElementById("f-auto-sudo");
    if (sud) sud.checked = true;
    const sv = document.getElementById("f-save");
    if (sv) sv.checked = false;
  }
  function openModal() {
    modal.classList.add("show");
    editingSavedKey = null;
    clearConnForm();
    if (saveWrap) saveWrap.style.display = "";
    document.getElementById("f-name").focus();
  }
  function closeModal() { modal.classList.remove("show"); editingSavedKey = null; if (saveWrap) saveWrap.style.display = ""; }

  document.getElementById("btn-new").addEventListener("click", openModal);
  document.getElementById("conn-close").addEventListener("click", closeModal);
  document.getElementById("conn-cancel").addEventListener("click", closeModal);

  // 连接弹窗内按 Enter 直接触发连接
  modal.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.ctrlKey && !e.altKey) {
      const btn = document.getElementById("conn-submit");
      if (btn && !btn.disabled) btn.click();
    }
  });

  // 右侧分栏切换：文件传输 / 设备信息 / 工具
  (function initPaneTabs() {
    const tabs = document.querySelectorAll(".pane-tab");
    tabs.forEach((t) => {
      t.addEventListener("click", () => {
        const target = t.dataset.tab;
        tabs.forEach((x) => x.classList.toggle("active", x === t));
        document.getElementById("body-sftp").hidden = target !== "sftp";
        document.getElementById("body-device").hidden = target !== "device";
        document.getElementById("body-tool").hidden = target !== "tool";
        if (target === "device") {
          try { DeviceInfo.onVisible(); } catch (e) {}
        } else if (target === "tool") {
          try { DeviceInfo.stopAutoRefresh(); } catch (e) {}
          try { TermMgr.refitAll(); } catch (e) {}
        } else {
          try { DeviceInfo.stopAutoRefresh(); } catch (e) {}
          try { TermMgr.refitAll(); } catch (e) {}
        }
      });
    });

    const detectBtn = document.getElementById("tool-detect");
    if (detectBtn) detectBtn.addEventListener("click", () => { try { Tool.detect(); } catch (e) {} });
  })();

  // 面板拖拽拉伸 + 记忆宽度（以窗口百分比保存，缩放后自动适配）
  (function initResizers() {
    const resizer = document.getElementById("pane-resizer");
    const sftpPane = document.getElementById("sftp-pane");
    const sidebarResizer = document.getElementById("sidebar-resizer");
    const sidebar = document.querySelector(".sidebar");
    applyUiSettings();

    let rStartX = 0, rStartW = 0, rDragging = false;
    resizer.addEventListener("mousedown", (e) => {
      rDragging = true;
      rStartX = e.clientX;
      rStartW = sftpPane.offsetWidth;
      resizer.classList.add("dragging");
      document.body.style.userSelect = "none";
      e.preventDefault();
    });

    let lStartX = 0, lStartW = 0, lDragging = false;
    sidebarResizer.addEventListener("mousedown", (e) => {
      lDragging = true;
      lStartX = e.clientX;
      lStartW = sidebar.offsetWidth;
      sidebarResizer.classList.add("dragging");
      document.body.style.userSelect = "none";
      e.preventDefault();
    });

    window.addEventListener("mousemove", (e) => {
      if (rDragging) {
        const delta = rStartX - e.clientX; // 向左拖动为负，sftp 变窄
        let w = rStartW + delta;
        if (w < 220) w = 220;
        if (w > window.innerWidth * 0.6) w = window.innerWidth * 0.6;
        sftpPane.style.width = w + "px";
        try { TermMgr.refitAll(); } catch (e) {}
      }
      if (lDragging) {
        const delta = e.clientX - lStartX; // 向右拖动为正，sidebar 变宽
        let w = lStartW + delta;
        if (w < 180) w = 180;
        if (w > window.innerWidth * 0.45) w = window.innerWidth * 0.45;
        sidebar.style.width = w + "px";
        try { TermMgr.refitAll(); } catch (e) {}
      }
    });
    window.addEventListener("mouseup", () => {
      if (rDragging) {
        rDragging = false;
        resizer.classList.remove("dragging");
        try { writeUiPctFromPixels(sidebar.offsetWidth, sftpPane.offsetWidth); } catch (e) {}
      }
      if (lDragging) {
        lDragging = false;
        sidebarResizer.classList.remove("dragging");
        try { writeUiPctFromPixels(sidebar.offsetWidth, sftpPane.offsetWidth); } catch (e) {}
      }
      if (rDragging || lDragging) {
        document.body.style.userSelect = "";
        rDragging = lDragging = false;
      }
    });
    window.addEventListener("resize", () => { try { applyUiSettings(); TermMgr.refitAll(); } catch (e) {} });
  })();

  document.getElementById("f-parse").addEventListener("click", () => {
    const r = document.getElementById("f-parse-result");
    try {
      const { host, port } = parseConn(document.getElementById("f-conn").value);
      document.getElementById("f-host").value = host;
      document.getElementById("f-port").value = port;
      r.className = "parse-result";
      r.textContent = `✓ 已提取：${host}:${port}`;
    } catch (e) {
      r.className = "parse-result err";
      r.textContent = "✗ " + e.message;
    }
  });

  document.getElementById("f-probe").addEventListener("click", async () => {
    const r = document.getElementById("f-parse-result");
    const host = document.getElementById("f-host").value.trim();
    const port = parseInt(document.getElementById("f-port").value, 10);
    if (!host || !port) { r.className = "parse-result err"; r.textContent = "请先填写主机与端口"; return; }
    r.className = "parse-result"; r.textContent = "测试中…";
    try {
      const resp = await fetch("/api/probe", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ host, port }),
      });
      const j = await resp.json();
      const d = j.data || {};
      if (j.ok && d.reachable) {
        r.className = "parse-result"; r.textContent = `✓ 目标可达 (${host}:${port})`;
      } else {
        r.className = "parse-result err";
        r.textContent = "✗ 不可达：" + (d.reason || "未知原因");
      }
    } catch (e) {
      r.className = "parse-result err"; r.textContent = "✗ 测试失败：" + e.message;
    }
  });

  document.getElementById("conn-submit").addEventListener("click", async () => {
    const payload = {
      name: document.getElementById("f-name").value.trim(),
      connStr: document.getElementById("f-conn").value.trim(),
      host: document.getElementById("f-host").value.trim(),
      port: document.getElementById("f-port").value.trim(),
      username: document.getElementById("f-user").value.trim(),
      password: document.getElementById("f-pass").value,
      privateKey: document.getElementById("f-key").value.trim() || null,
      passphrase: document.getElementById("f-keypass").value.trim() || null,
      autoSudo: document.getElementById("f-auto-sudo").checked,
    };
    if (!payload.username) { Status.toast("校验", "请填写用户名", "err"); return; }
    const saveChecked = document.getElementById("f-save").checked;
    const btn = document.getElementById("conn-submit");
    btn.disabled = true; btn.textContent = "连接中…";
    try {
      const resp = await fetch("/api/sessions", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
      });
      const j = await resp.json();
      if (!j.ok) throw new Error(j.message);
      addSession(j.data);
      // 先记住正在编辑的保存连接 key，因为 closeModal() 会把它清空
      const editingKey = editingSavedKey;
      closeModal();
      selectSession(j.data.sid);
      Status.toast("已连接", `${j.data.name} (${j.data.host}:${j.data.port})`, "ok");
      // 若正在编辑已保存连接，直接更新该条记录，不再弹窗询问
      if (editingKey) {
        const idx = savedConns.findIndex((x) => `${x.host}:${x.port}:${x.username}` === editingKey);
        if (idx >= 0) {
          const updated = {
            name: payload.name || `${payload.username}@${payload.host}`,
            host: payload.host,
            port: parseInt(payload.port, 10),
            username: payload.username,
            password: payload.password,
            privateKey: payload.privateKey,
            passphrase: payload.passphrase,
            autoSudo: payload.autoSudo,
          };
          savedConns[idx] = updated;
          await saveOneConn(updated, editingKey);
          Status.toast("已更新", "保存的连接信息已同步修改", "ok");
        }
      } else if (saveChecked) {
        promptSave({
          name: payload.name || `${payload.username}@${payload.host}`,
          host: payload.host,
          port: parseInt(payload.port, 10),
          username: payload.username,
          password: payload.password,
          privateKey: payload.privateKey,
          passphrase: payload.passphrase,
          autoSudo: payload.autoSudo,
        });
      }
    } catch (e) {
      Status.toast("连接失败", e.message, "err");
    } finally {
      btn.disabled = false; btn.textContent = "连接";
    }
  });

  // ---------- 渲染 ----------
  function addSession(s) {
    sessions[s.sid] = s;
    if (!order.includes(s.sid)) order.push(s.sid);
    render();
  }

  function loadOrder() {
    try {
      const raw = localStorage.getItem(LS_SESSION_ORDER);
      if (raw) {
        const arr = JSON.parse(raw);
        if (Array.isArray(arr)) {
          order.length = 0;
          arr.forEach((sid) => { if (typeof sid === "string") order.push(sid); });
        }
      }
    } catch (e) {}
  }
  function persistOrder() {
    try { localStorage.setItem(LS_SESSION_ORDER, JSON.stringify(order)); } catch (e) {}
  }
  // 把有效（仍存在）的 sid 按 order 顺序取出，order 中不存在的新会话补到末尾
  function orderedIds() {
    const ids = order.filter((sid) => sessions[sid]);
    Object.keys(sessions).forEach((sid) => { if (!ids.includes(sid)) ids.push(sid); });
    return ids;
  }

  function render() {
    const ids = orderedIds();
    const list = document.getElementById("session-list");
    if (!ids.length) {
      list.innerHTML = '<li class="empty" id="session-empty">还没有连接，点击左上角「＋ 新建连接」。</li>';
    } else {
      list.innerHTML = "";
      ids.forEach((sid) => {
        const s = sessions[sid];
        const li = document.createElement("li");
        li.className = "session-item" + (sid === current ? " active" : "");
        li.dataset.sid = sid;
        li.draggable = true;
        const showStop = s.status === "connected" || s.status === "connecting";
        const showReconn = s.status === "closed" || s.status === "error" || s.status === "stopped";
        li.innerHTML =
          `<span class="drag-grip" title="拖拽排序">⋮⋮</span>` +
          `<span class="dot ${dotClass(s.status)}"></span>` +
          `<div class="meta"><div class="name"></div><div class="sub"></div></div>` +
          (showStop ? `<span class="stop" title="停止连接">⏹</span>` : "") +
          (showReconn ? `<span class="reconn" title="重新连接">↻</span>` : "") +
          `<span class="close" title="删除记录">×</span>`;
        li.querySelector(".name").textContent = s.name;
        li.querySelector(".sub").textContent = `${s.username}@${s.host}:${s.port} · ${statusText(s.status)}`;
        li.addEventListener("click", (e) => {
          if (e.target.classList.contains("close") || e.target.classList.contains("stop") || e.target.classList.contains("reconn")) return;
          selectSession(sid);
        });
        if (showStop) {
          li.querySelector(".stop").addEventListener("click", (e) => {
            e.stopPropagation(); stopSession(sid);
          });
        }
        if (showReconn) {
          li.querySelector(".reconn").addEventListener("click", (e) => {
            e.stopPropagation(); reconnectSession(sid);
          });
        }
        li.querySelector(".close").addEventListener("click", (e) => {
          e.stopPropagation(); removeSession(sid);
        });
        bindDrag(li, sid);
        list.appendChild(li);
      });
    }
    // tabs（与左侧列表同一顺序，拖拽重排后顶部窗口同步变化）
    const tabs = document.getElementById("tabs");
    tabs.innerHTML = "";
    ids.forEach((sid) => {
      const s = sessions[sid];
      const t = document.createElement("div");
      t.className = "tab" + (sid === current ? " active" : "");
      t.dataset.sid = sid;
      t.innerHTML = `<span class="tdot ${dotClass(s.status)}"></span>${escapeHtml(s.name)}`;
      t.addEventListener("click", () => selectSession(sid));
      tabs.appendChild(t);
    });
    // 状态栏
    const total = ids.length;
    const connected = ids.filter((k) => sessions[k].status === "connected").length;
    Status.setSessions(total, connected);
  }

  // ---------- 拖拽重排 ----------
  let dragSid = null;
  function bindDrag(li, sid) {
    li.addEventListener("dragstart", (e) => {
      dragSid = sid;
      li.classList.add("dragging");
      try { e.dataTransfer.effectAllowed = "move"; e.dataTransfer.setData("text/plain", sid); } catch (err) {}
    });
    li.addEventListener("dragend", () => {
      dragSid = null;
      li.classList.remove("dragging");
      document.querySelectorAll(".session-item.drag-over").forEach((x) => x.classList.remove("drag-over"));
    });
    li.addEventListener("dragover", (e) => {
      if (!dragSid || dragSid === sid) return;
      e.preventDefault();
      try { e.dataTransfer.dropEffect = "move"; } catch (err) {}
      li.classList.add("drag-over");
    });
    li.addEventListener("dragleave", () => {
      li.classList.remove("drag-over");
    });
    li.addEventListener("drop", (e) => {
      e.preventDefault();
      li.classList.remove("drag-over");
      if (!dragSid || dragSid === sid) return;
      const ids = orderedIds();
      const from = ids.indexOf(dragSid);
      const to = ids.indexOf(sid);
      if (from < 0 || to < 0) return;
      // 从当前顺序数组移动元素，再同步回 order
      ids.splice(to, 0, ids.splice(from, 1)[0]);
      order.length = 0;
      ids.forEach((x) => order.push(x));
      persistOrder();
      render();
    });
  }

  let current = null;
  function selectSession(sid) {
    current = sid;
    window.__currentSid = sid;
    render();
    const s = sessions[sid];
    document.getElementById("term-title").textContent = `终端 — ${s.name} (${s.username}@${s.host}:${s.port})`;
    TermMgr.attach(sid);
    TermMgr.show(sid);
    SFTP.open(sid);
    try { DeviceInfo.setSid(sid); } catch (e) {}
    try { Tool.show(sid); } catch (e) {}  // 切换会话时恢复该会话独立的工具面板（保留各自进度）
  }

  async function stopSession(sid) {
    try {
      const resp = await fetch("/api/sessions/" + encodeURIComponent(sid) + "/stop", { method: "POST" });
      const j = await resp.json();
      if (!j.ok) throw new Error(j.message);
      sessions[sid].status = "closed";
      TermMgr.stop(sid);
      try { Tool.drop(sid); } catch (e) {}  // 停止后清理该会话独立的工具状态
      render();
      Status.toast("已停止", `${sessions[sid].name} 连接已停止`, "ok");
    } catch (e) {
      Status.toast("停止失败", e.message, "err");
    }
  }

  async function reconnectSession(sid) {
    const s = sessions[sid];
    if (!s) return;
    try {
      sessions[sid].status = "connecting";
      render();
      const resp = await fetch("/api/sessions/" + encodeURIComponent(sid) + "/reconnect", { method: "POST" });
      const j = await resp.json();
      if (!j.ok) throw new Error(j.message);
      sessions[sid].status = j.data.status;
      TermMgr.reconnect(sid);
      SFTP.open(sid);
      render();
      Status.toast("已重连", `${j.data.name} (${j.data.host}:${j.data.port})`, "ok");
    } catch (e) {
      sessions[sid].status = "error";
      sessions[sid].last_error = e.message;
      render();
      Status.toast("重连失败", e.message, "err");
    }
  }

  async function removeSession(sid) {
    try {
      await fetch("/api/sessions/" + encodeURIComponent(sid), { method: "DELETE" });
    } catch (e) {}
    delete sessions[sid];
    const oi = order.indexOf(sid);
    if (oi >= 0) order.splice(oi, 1);
    persistOrder();
    TermMgr.dispose(sid);
    try { Tool.drop(sid); } catch (e) {}  // 删除会话后清理独立的工具状态
    if (current === sid) current = Object.keys(sessions)[0] || null;
    if (current) selectSession(current); else { render(); document.getElementById("term-title").textContent = "终端"; SFTP.setSid(null); }
  }

  function escapeHtml(s) {
    return (s || "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  }

  // ---------- 已保存连接（持久化到本地文件，退出后仍在）----------
  async function loadSaved() {
    try {
      const r = await fetch("/api/saved");
      const j = await r.json();
      if (j.ok && Array.isArray(j.data)) return j.data;
    } catch (e) {}
    return [];
  }
  async function saveSaved() {
    try {
      await fetch("/api/saved", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ conn: savedConns[savedConns.length - 1] }),
      });
    } catch (e) {}
    renderSaved();
  }
  async function saveOneConn(conn, oldKey) {
    // 精确保存/更新某一条连接；若 oldKey 存在，先按旧 key 删除再保存（用于编辑时改 IP/端口/账号）
    try {
      const payload = { conn };
      if (oldKey) payload.oldKey = oldKey;
      const r = await fetch("/api/saved", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      const j = await r.json();
      if (!j.ok) throw new Error(j.message);
    } catch (e) {
      Status.toast("保存失败", e.message, "err");
    }
    renderSaved();
  }
  // 全量同步（删除时调用）
  async function syncSavedAll() {
    // 后端是按整份保存的，逐条删除后需要把剩余列表整体写回；
    // 这里直接调用一个 PUT 式逻辑：用 save 接口不方便，改为分别处理。
    // 简化：删除由后端单次 delete 完成，无需整体回写。
    renderSaved();
  }
  function renderSaved() {
    const list = document.getElementById("saved-list");
    if (!list) return;
    if (!savedConns.length) {
      list.innerHTML = '<li class="empty">暂无保存连接。</li>';
      return;
    }
    list.innerHTML = "";
    savedConns.forEach((c, idx) => {
      const li = document.createElement("li");
      li.className = "saved-item";
      li.draggable = true;
      li.dataset.idx = String(idx);
      li.innerHTML =
        `<span class="drag-grip" title="拖拽排序">⋮⋮</span>` +
        `<div class="meta"><div class="name"></div><div class="sub"></div></div>` +
        `<div class="actions">` +
        `<span class="rename" title="重命名">✏</span>` +
        `<span class="edit" title="编辑连接信息">⚙</span>` +
        `<span class="del" title="删除保存">×</span>` +
        `</div>`;
      li.querySelector(".name").textContent = c.name || `${c.username}@${c.host}`;
      li.querySelector(".sub").textContent = `${c.username}@${c.host}:${c.port}`;
      li.addEventListener("click", (e) => {
        if (e.target.classList.contains("del") || e.target.classList.contains("rename") || e.target.classList.contains("edit")) return;
        connectFromSaved(c);
      });
      li.querySelector(".del").addEventListener("click", async (e) => {
        e.stopPropagation();
        const curIdx = savedConns.indexOf(c);
        if (curIdx >= 0) savedConns.splice(curIdx, 1);
        try {
          await fetch("/api/saved", {
            method: "DELETE", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ host: c.host, port: c.port, username: c.username }),
          });
        } catch (e2) {}
        renderSaved();
      });
      li.querySelector(".rename").addEventListener("click", (e) => {
        e.stopPropagation();
        openRenameModal(c);
      });
      li.querySelector(".edit").addEventListener("click", (e) => {
        e.stopPropagation();
        editSaved(c);
      });
      bindSavedDrag(li, c);
      list.appendChild(li);
    });
  }

  // 已保存连接列表拖拽重排（拖完序后整列回写后端，刷新后顺序保留）
  let savedDragConn = null;
  function bindSavedDrag(li, conn) {
    li.addEventListener("dragstart", (e) => {
      savedDragConn = conn;
      li.classList.add("dragging");
      try { e.dataTransfer.effectAllowed = "move"; e.dataTransfer.setData("text/plain", String(savedConns.indexOf(conn))); } catch (err) {}
    });
    li.addEventListener("dragend", () => {
      savedDragConn = null;
      li.classList.remove("dragging");
      document.querySelectorAll(".saved-item.drag-over").forEach((x) => x.classList.remove("drag-over"));
    });
    li.addEventListener("dragover", (e) => {
      if (!savedDragConn || savedDragConn === conn) return;
      e.preventDefault();
      try { e.dataTransfer.dropEffect = "move"; } catch (err) {}
      li.classList.add("drag-over");
    });
    li.addEventListener("dragleave", () => {
      li.classList.remove("drag-over");
    });
    li.addEventListener("drop", (e) => {
      e.preventDefault();
      li.classList.remove("drag-over");
      if (!savedDragConn || savedDragConn === conn) return;
      const from = savedConns.indexOf(savedDragConn);
      const to = savedConns.indexOf(conn);
      if (from < 0 || to < 0) return;
      savedConns.splice(to, 0, savedConns.splice(from, 1)[0]);
      renderSaved();
      // 整列回写，确保刷新/重开后顺序仍在
      try {
        fetch("/api/saved", {
          method: "PUT", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ conns: savedConns }),
        }).catch(() => {});
      } catch (e2) {}
    });
  }
  async function connectFromSaved(c) {
    const payload = {
      name: c.name || `${c.username}@${c.host}`,
      connStr: "",
      host: c.host,
      port: c.port,
      username: c.username,
      password: c.password || "",
      privateKey: c.privateKey || null,
      passphrase: c.passphrase || null,
      autoSudo: c.autoSudo,
    };
    try {
      const resp = await fetch("/api/sessions", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
      });
      const j = await resp.json();
      if (!j.ok) throw new Error(j.message);
      addSession(j.data);
      selectSession(j.data.sid);
      Status.toast("已连接", `${j.data.name} (${j.data.host}:${j.data.port})`, "ok");
    } catch (e) {
      // 连接失败：把保存的配置回填到新建连接弹窗，方便用户修改 IP/端口/账号密码后重连
      Status.toast("连接失败", "已为你载入原配置，可修改后重连：" + e.message, "err");
      editSaved(c, "连接失败：" + e.message + "（IP/端口/账号密码可能已变更）");
    }
  }
  function editSaved(c, hint) {
    editingSavedKey = `${c.host}:${c.port}:${c.username}`;
    document.getElementById("f-name").value = c.name || `${c.username}@${c.host}`;
    document.getElementById("f-conn").value = "";
    document.getElementById("f-host").value = c.host || "";
    document.getElementById("f-port").value = c.port != null ? c.port : 22;
    document.getElementById("f-user").value = c.username || "";
    document.getElementById("f-pass").value = c.password || "";
    document.getElementById("f-key").value = c.privateKey || "";
    document.getElementById("f-keypass").value = c.passphrase || "";
    document.getElementById("f-auto-sudo").checked = !!c.autoSudo;
    document.getElementById("f-save").checked = false;
    if (saveWrap) saveWrap.style.display = "none"; // 编辑模式下不显示「保存此连接信息」
    modal.classList.add("show");
    document.getElementById("f-name").focus();
    if (hint) Status.toast("请检查并修改", hint, "warn");
  }
  let pendingSaveConn = null;
  const saveModal = document.getElementById("save-modal");
  function openSaveModal() { saveModal.classList.add("show"); }
  function closeSaveModal() { saveModal.classList.remove("show"); pendingSaveConn = null; }
  document.getElementById("save-close").addEventListener("click", closeSaveModal);
  document.getElementById("save-cancel").addEventListener("click", closeSaveModal);
  document.getElementById("save-confirm").addEventListener("click", async () => {
    if (!pendingSaveConn) return;
    const conn = pendingSaveConn;
    const key = `${conn.host}:${conn.port}:${conn.username}`;
    const idx = savedConns.findIndex((x) => `${x.host}:${x.port}:${x.username}` === key);
    if (idx >= 0) savedConns[idx] = conn;
    else savedConns.push(conn);
    await saveSaved();
    Status.toast("已保存", `${conn.name || conn.username + "@" + conn.host} 的连接信息已保存到本机`, "ok");
    closeSaveModal();
  });
  function promptSave(conn) {
    pendingSaveConn = conn;
    document.getElementById("save-name").textContent = conn.name || `${conn.username}@${conn.host}`;
    openSaveModal();
  }

  // 重命名弹窗
  let pendingRenameConn = null;
  const renameModal = document.getElementById("rename-modal");
  const renameInput = document.getElementById("rename-input");
  function openRenameModal(c) {
    pendingRenameConn = c;
    renameInput.value = c.name || `${c.username}@${c.host}`;
    renameModal.classList.add("show");
    setTimeout(() => renameInput.focus(), 50);
  }
  function closeRenameModal() { renameModal.classList.remove("show"); pendingRenameConn = null; }
  async function doRename() {
    if (!pendingRenameConn) return;
    const c = pendingRenameConn;
    const newName = renameInput.value.trim();
    const cur = c.name || `${c.username}@${c.host}`;
    if (!newName || newName === cur) { closeRenameModal(); return; }
    try {
      const r = await fetch("/api/saved/rename", {
        method: "PUT", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ host: c.host, port: c.port, username: c.username, name: newName }),
      });
      const j = await r.json();
      if (!j.ok) throw new Error(j.message);
      c.name = newName;
      renderSaved();
      Status.toast("已重命名", `连接名称已更新为「${newName}」`, "ok");
    } catch (e2) {
      Status.toast("重命名失败", e2.message, "err");
    }
    closeRenameModal();
  }
  document.getElementById("rename-close").addEventListener("click", closeRenameModal);
  document.getElementById("rename-cancel").addEventListener("click", closeRenameModal);
  document.getElementById("rename-confirm").addEventListener("click", doRename);
  renameInput.addEventListener("keydown", (e) => { if (e.key === "Enter") doRename(); });

  // ---------- 终端滚动缓冲（scrollback）滑动条 ----------
  function readScrollback() {
    const s = readAppSettings();
    let v = (typeof s.scrollback === "number") ? s.scrollback : 5000;
    if (v < 500 || v > 20000) v = 5000;
    return v;
  }
  function initScrollback() {
    const range = document.getElementById("scrollback-range");
    const valEl = document.getElementById("scrollback-value");
    const cur = readScrollback();
    try { TermMgr._scrollback = cur; } catch (e) {}
    if (range) {
      range.value = String(cur);
      range.addEventListener("input", () => {
        const v = parseInt(range.value, 10);
        if (valEl) valEl.textContent = v + " 行";
        try { TermMgr.setScrollback(v); } catch (e) {}
        saveUiState({ scrollback: v });
      });
    }
    if (valEl) valEl.textContent = cur + " 行";
  }

  function initSidebarResizer() {
    const sidebar = document.getElementById("sidebar");
    const savedList = document.getElementById("saved-list");
    const resizer = document.getElementById("saved-list-resizer");
    if (!sidebar || !savedList || !resizer) return;

    // 恢复上次保存的比例（已保存连接区域占左侧栏高度百分比）
    try {
      const s = readAppSettings();
      if (typeof s.saved_ratio === "number") {
        savedList.style.flexBasis = s.saved_ratio + "%";
      }
    } catch (e) {}

    let isDragging = false;
    resizer.addEventListener("mousedown", (e) => {
      isDragging = true;
      resizer.classList.add("dragging");
      document.body.style.cursor = "row-resize";
      e.preventDefault();
    });

    document.addEventListener("mousemove", (e) => {
      if (!isDragging) return;
      const rect = sidebar.getBoundingClientRect();
      // 计算鼠标在 sidebar 内的相对位置百分比，限制在 15%~60% 之间
      const ratio = ((e.clientY - rect.top) / rect.height) * 100;
      const clamped = Math.max(15, Math.min(60, ratio));
      savedList.style.flexBasis = clamped + "%";
    });

    document.addEventListener("mouseup", () => {
      if (!isDragging) return;
      isDragging = false;
      resizer.classList.remove("dragging");
      document.body.style.cursor = "";
      try {
        const cur = parseFloat(savedList.style.flexBasis);
        if (!isNaN(cur)) saveUiState({ saved_ratio: cur });
      } catch (e) {}
    });
  }

  // ---------- 深色模式切换 ----------
  // 主题由 Python 端从 theme.json 注入到 <html data-theme>，
  // 前端以此为唯一真值，不再依赖 WebView2 localStorage（不稳定）。
  function applyTheme(theme) {
    if (theme === "dark") document.documentElement.dataset.theme = "dark";
    else delete document.documentElement.dataset.theme;
    const btn = document.getElementById("btn-theme");
    if (btn) {
      btn.innerHTML = theme === "dark" ? "☀️ 浅色" : "🌙 深色";
    }
    try { TermMgr.setTheme(); } catch (e) {}
    // 持久化到后端 theme.json（重启由 index 路由注入）
    try {
      if (window.pywebview?.api?.set_theme) {
        window.pywebview.api.set_theme(theme === "dark");
      }
    } catch (e) {}
  }
  function initTheme() {
    // 以 HTML 上已注入的 data-theme 为准
    const cur = document.documentElement.dataset.theme === "dark" ? "dark" : "light";
    applyTheme(cur);
    const btn = document.getElementById("btn-theme");
    if (btn) btn.addEventListener("click", () => {
      const now = document.documentElement.dataset.theme === "dark" ? "dark" : "light";
      applyTheme(now === "dark" ? "light" : "dark");
    });
  }

  // ---------- 自定义标题栏按钮（frameless 窗口） ----------
  function initTitlebar() {
    const min = document.getElementById("tb-min");
    const max = document.getElementById("tb-max");
    const close = document.getElementById("tb-close");
    const bind = (el, fn) => { if (el) el.addEventListener("click", fn); };
    bind(min, () => { try { window.pywebview.api.window_minimize(); } catch (e) {} });
    bind(max, () => { try { window.pywebview.api.window_toggle_maximize(); } catch (e) {} });
    bind(close, () => { try { window.pywebview.api.window_close(); } catch (e) {} });

    // 双击标题栏（拖拽区或整个标题栏）= 普通工作区最大化 / 还原切换，与系统标题栏行为一致
    const titlebarEl = document.getElementById("titlebar");
    const doToggleMax = (e) => {
      // 点在按钮上不触发（按钮自身有 click）
      if (e && e.target && e.target.closest && e.target.closest(".titlebar-actions")) return;
      e && e.preventDefault();
      try { window.pywebview.api.window_toggle_maximize(); } catch (err) {}
    };
    const titleDrag = document.getElementById("titlebar-drag");
    if (titleDrag) titleDrag.addEventListener("dblclick", doToggleMax);
    if (titlebarEl) {
      // 标题栏空白处双击也触发（drag-region 不影响 dblclick）
      titlebarEl.addEventListener("dblclick", doToggleMax);
    }

    // 根据最大化状态切换按钮图标（▢ 方框 = 可最大化；🗗/⤢ 双框 = 可还原）
    function setMaxIcon(maximized) {
      if (!max) return;
      max.textContent = maximized ? "🗗" : "▢";
      max.title = maximized ? "还原" : "最大化";
    }
    window.__setMaxIcon = setMaxIcon;

    // 监听后端 maximize/restore 事件，保持图标与窗口实际状态同步
    try {
      if (window.pywebview && window.pywebview.api) {
        // 通过 pywebview 的事件桥接（若支持）同步；否则由 toggle 返回值驱动
      }
    } catch (e) {}
  }

  // ---------- frameless 窗口边缘拖拽缩放 ----------
  // 无边框窗口没有系统自带的边缘缩放。这里手写：鼠标靠近窗口四边/四角时显示对应缩放光标，
  // 拖拽时把「方向 + 绝对目标几何」交给后端，由 ctypes SetWindowPos 直接设完整外框。
  //
  // 关键设计（彻底消除闪 + 松手位置偏差）：
  //   1) 命中判定在内容区(innerWidth/innerHeight)做——鼠标本来就在 WebView2 内容区里，没问题。
  //   2) 拖拽基准改为「后端 GetWindowRect 真实外框(物理像素)」+「鼠标屏幕位移」直接算目标几何。
  //      全程在同一坐标系(物理像素)下，不混用 pywebview 逻辑像素与内容区像素，
  //      因此左/上/左上/左下/右上这些需要移动原点的方向也不会错位。
  //   3) 后端 SetWindowPos 吃物理像素，与 GetWindowRect 同坐标系，任意 DPI 缩放比下 0 偏差。
  function initWindowResizer() {
    const EDGE = 8;        // 边缘命中阈值(px)，角上 8x8 更容易命中
    const MIN_W = 900, MIN_H = 620;
    const CURSORS = {
      e: "ew-resize", w: "ew-resize",
      s: "ns-resize", n: "ns-resize",
      nw: "nwse-resize", ne: "nesw-resize",
      se: "nwse-resize", sw: "nesw-resize",
    };

    let dir = "";          // 当前命中方向: n/s/e/w/ne/nw/se/sw
    let resizing = false;
    // 鼠标起点（屏幕坐标，来自 e.screenX/screenY，与 GetWindowRect 同坐标系）
    let startScreenX = 0, startScreenY = 0;
    // 拖拽开始时的真实外框几何（来自后端 GetWindowRect，物理像素），作为绝对基准
    let startX = 0, startY = 0, startOW = 0, startOH = 0;
    let rafId = null;

    // 命中方向：四边 + 四角。cx/cy 为视口内坐标（内容区）。
    function hitDir(cx, cy) {
      const w = window.innerWidth, h = window.innerHeight;
      const inL = cx <= EDGE, inR = cx >= w - EDGE;
      const inT = cy <= EDGE, inB = cy >= h - EDGE;
      if (inL && inT) return "nw";
      if (inR && inT) return "ne";
      if (inL && inB) return "sw";
      if (inR && inB) return "se";
      if (inL) return "w";
      if (inR) return "e";
      if (inT) return "n";
      if (inB) return "s";
      return "";
    }

    // 根据方向 + 鼠标屏幕位移，算出「绝对目标几何(物理像素)」：固定边不动，拖拽边跟随鼠标。
    // 关键修复（上方/上角左右抖）：**所有方向顶部 Y 恒定(ny = startY)，只改高度/宽度**。
    // 原方案对 n/nw/ne 移动顶部原点（ny 随高度变），WinForms WebView2 在「顶部 Y 实时移动
    // + 高度减小」组合下重排抖动；改为顶部固定后，上方向与「下拉(顶部固定、高度增大)」完全
    // 对称，不再抖。视觉上"向上拖"=窗口从底部伸缩而非顶部跟随鼠标，是安全折中。
    function computeGeometry(dx, dy) {
      let nx = startX, ny = startY, nw = startOW, nh = startOH;
      if (dir.includes("e")) nw = startOW + dx;
      if (dir.includes("w")) nw = startOW - dx;
      if (dir.includes("s")) nh = startOH + dy;
      if (dir.includes("n")) nh = startOH - dy;
      // 钳制最小尺寸
      if (nw < MIN_W) nw = MIN_W;
      if (nh < MIN_H) nh = MIN_H;
      // 拖左(w/nw)：右边固定，X 原点随新宽移动；其余方向 X 不变（顶部始终固定，ny=startY）
      if (dir.includes("w")) nx = (startX + startOW) - nw;  // 右边固定
      return { x: nx, y: ny, w: nw, h: nh };
    }

    function sendResize(dx, dy) {
      rafId = null;
      const g = computeGeometry(dx, dy);
      try {
        if (window.pywebview && window.pywebview.api && window.pywebview.api.resize_from_edge)
          window.pywebview.api.resize_from_edge(dir, g.x, g.y, g.w, g.h);
      } catch (e2) {}
    }

    document.addEventListener("mousemove", (e) => {
      if (resizing) return;
      const d = hitDir(e.clientX, e.clientY);
      if (d) {
        document.body.style.cursor = CURSORS[d] || "default";
      } else if (document.body.style.cursor && document.body.style.cursor !== "default") {
        document.body.style.cursor = "";
      }
    });

    document.addEventListener("mousedown", async (e) => {
      const d = hitDir(e.clientX, e.clientY);
      if (!d) return;
      // 顶部正中标题拖拽区：仍允许移动窗口（不缩放）
      const onTitleDrag = e.target.closest && e.target.closest(".titlebar-drag");
      if (onTitleDrag && d === "n") return;
      e.preventDefault();
      resizing = true;
      dir = d;
      startScreenX = e.screenX; startScreenY = e.screenY;
      document.body.classList.add("resizing");
      // 以真实外框几何为绝对基准（物理像素，来自 GetWindowRect，与 screenX/Y 同坐标系）
      try {
        const g = await window.pywebview.api.get_window_geometry();
        startX = g.x || 0; startY = g.y || 0;
        startOW = g.w || window.innerWidth; startOH = g.h || window.innerHeight;
      } catch (e2) {
        startX = 0; startY = 0;
        startOW = window.innerWidth; startOH = window.innerHeight;
      }
      document.body.style.cursor = CURSORS[d] || "default";
    });

    document.addEventListener("mousemove", (e) => {
      if (!resizing) return;
      const dx = e.screenX - startScreenX;
      const dy = e.screenY - startScreenY;
      if (rafId === null) rafId = requestAnimationFrame(() => sendResize(dx, dy));
    });

    document.addEventListener("mouseup", (e) => {
      if (!resizing) return;
      resizing = false;
      if (rafId !== null) { cancelAnimationFrame(rafId); rafId = null; }
      document.body.classList.remove("resizing");
      const dx = e.screenX - startScreenX;
      const dy = e.screenY - startScreenY;
      const g = computeGeometry(dx, dy);
      try {
        if (window.pywebview && window.pywebview.api && window.pywebview.api.resize_from_edge)
          window.pywebview.api.resize_from_edge(dir, g.x, g.y, g.w, g.h);
      } catch (e2) {}
      dir = "";
      document.body.style.cursor = "";
      try {
        if (window.pywebview && window.pywebview.api && window.pywebview.api.save_window_size)
          window.pywebview.api.save_window_size();
      } catch (e2) {}
    });
  }

  // ---------- 界面设置（百分比按钮调节） ----------
  const settingsModal = document.getElementById("settings-modal");

  function renderPctDisplays() {
    document.getElementById("setting-sidebar-pct").textContent = uiPctTemp.sidebar + "%";
    document.getElementById("setting-sftp-pct").textContent = uiPctTemp.sftp + "%";
    document.getElementById("setting-font-pct").textContent = uiPctTemp.font + "%";
  }

  function openSettingsModal() {
    uiPctTemp = readUiSettings();
    renderPctDisplays();
    settingsModal.classList.add("show");
  }
  function closeSettingsModal() { settingsModal.classList.remove("show"); }
  document.getElementById("btn-settings").addEventListener("click", openSettingsModal);
  document.getElementById("settings-close").addEventListener("click", closeSettingsModal);
  document.getElementById("settings-cancel").addEventListener("click", closeSettingsModal);

  document.querySelectorAll(".pct-control").forEach((ctrl) => {
    ctrl.querySelectorAll(".step").forEach((btn) => {
      btn.addEventListener("click", () => {
        const target = ctrl.dataset.target;
        const step = parseInt(btn.dataset.step, 10);
        const [min, max] = UI_RANGES[target];
        let val = uiPctTemp[target] + step;
        val = Math.max(min, Math.min(max, val));
        uiPctTemp[target] = val;
        renderPctDisplays();
        applyUiSettings(uiPctTemp);
      });
    });
  });

  document.getElementById("settings-confirm").addEventListener("click", () => {
    saveUiState({ ui_pct: uiPctTemp });
    applyUiSettings(uiPctTemp);
    closeSettingsModal();
    Status.toast("设置已应用", "界面尺寸已更新", "ok");
  });
  document.getElementById("settings-reset").addEventListener("click", () => {
    uiPctTemp = { ...DEFAULTS_PCT };
    renderPctDisplays();
    saveUiState({ ui_pct: uiPctTemp });
    applyUiSettings(uiPctTemp);
    Status.toast("已恢复默认", "界面尺寸已重置", "ok");
  });

  // ---------- NAS 服务监控 ----------
  const servicesModal = document.getElementById("services-modal");
  function openServicesModal() {
    if (!current) {
      Status.toast("请先选择会话", "左侧选择已连接的 NAS 会话后再检测", "warn");
      return;
    }
    servicesModal.classList.add("show");
    document.getElementById("services-summary").textContent = "";
    document.getElementById("services-result").innerHTML =
      '<div class="srv-empty">点击「开始检测」扫描当前会话所连 NAS。</div>';
  }
  function closeServicesModal() { servicesModal.classList.remove("show"); }
  document.getElementById("btn-services").addEventListener("click", openServicesModal);
  document.getElementById("services-close").addEventListener("click", closeServicesModal);
  document.getElementById("services-cancel").addEventListener("click", closeServicesModal);
  document.getElementById("services-check").addEventListener("click", async () => {
    if (!current) {
      Status.toast("请先选择会话", "左侧选择已连接的 NAS 会话后再检测", "warn");
      return;
    }
    const box = document.getElementById("services-result");
    const summary = document.getElementById("services-summary");
    box.innerHTML = '<div class="srv-empty">检测中…（通过 sudo 执行 systemctl / docker 等）</div>';
    summary.textContent = "";
    try {
      const r = await fetch("/api/services?sid=" + encodeURIComponent(current));
      const j = await r.json();
      if (!j.ok) throw new Error(j.message);
      const d = j.data || {};
      const svc = d.services || [];
      const notes = d.notes || [];
      const app = svc.filter((s) => s.category === "app");
      const sys = svc.filter((s) => s.category === "system");
      const docker = svc.filter((s) => s.category === "docker" || s.type === "docker");
      const appFail = app.length;
      const sysFail = sys.length;
      const dockerFail = docker.length;
      summary.textContent = svc.length
        ? `应用服务 ${appFail} 个异常，系统服务 ${sysFail} 个异常${dockerFail ? "，Docker 容器 " + dockerFail + " 个异常" : ""}`
        : "✓ 未检测到失败或异常退出的服务";
      summary.className = "srv-summary" + (svc.length ? " bad" : " good");
      if (!svc.length) {
        box.innerHTML = '<div class="srv-empty good">✓ 一切正常，没有发现启动失败或异常退出的服务/容器。<br>（正常 stop 的服务不会出现在此列表）</div>';
      } else {
        let html = "";
        const display = [];
        const pushSection = (title, items, tag, tagClass) => {
          if (!items.length) return;
          html += `<div class="srv-section-title">${title}（${items.length}）</div>`;
          items.forEach((s) => {
            display.push(s);
            html += `<div class="srv-item"><span class="srv-tag srv-${tagClass}">${tag}</span>` +
              `<span class="srv-name"></span><span class="srv-detail"></span></div>`;
          });
        };
        pushSection("应用服务", app, "应用", "app");
        pushSection("系统服务", sys, "系统", "system");
        pushSection("Docker 容器", docker, "容器", "docker");
        box.innerHTML = html;
        const items = box.querySelectorAll(".srv-item");
        display.forEach((s, i) => {
          if (items[i]) {
            items[i].querySelector(".srv-name").textContent = s.name;
            items[i].querySelector(".srv-detail").textContent = s.detail || "";
          }
        });
      }
      if (notes.length) {
        const noteHtml = notes.map((n) => `<div class="srv-note"></div>`).join("");
        box.insertAdjacentHTML("beforeend", '<div class="srv-notes-title">提示</div>' + noteHtml);
        const notesEls = box.querySelectorAll(".srv-note");
        notes.forEach((n, i) => { if (notesEls[i]) notesEls[i].textContent = "· " + n; });
      }
    } catch (e) {
      box.innerHTML = '<div class="srv-empty bad">检测失败：' + escapeHtml(e.message) + '</div>';
      summary.textContent = "检测失败";
      summary.className = "srv-summary bad";
    }
  });

  // ---------- 本地服务健康检测 ----------
  async function checkHealth() {
    try {
      const r = await fetch("/api/health");
      const j = await r.json();
      if (j.ok) Status.setLocal("ok", "本地服务：运行中");
      else Status.setLocal("fail", "本地服务：异常");
    } catch (e) {
      Status.setLocal("fail", "本地服务：已停止");
      Status.toast("服务异常", "无法连接本地服务，请重启程序", "err");
    }
  }

  async function init() {
    await checkHealth();
    // 先载入保存的排序，再恢复服务端已有会话（程序未退出时刷新页面可保留）
    loadOrder();
    try {
      const r = await fetch("/api/sessions");
      const j = await r.json();
      if (j.ok && j.data) j.data.forEach((s) => {
        sessions[s.sid] = s;
        if (!order.includes(s.sid)) order.push(s.sid);
      });
      persistOrder();
      render();
    } catch (e) {}
    savedConns = await loadSaved();
    renderSaved();
    applyUiSettings();
    initTheme();
    initTitlebar();
    initWindowResizer();
    initScrollback();
    initSidebarResizer();
    setInterval(checkHealth, 15000);
  }

  init();
})();

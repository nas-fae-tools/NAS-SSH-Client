/* 终端管理：每个会话一个 xterm + WebSocket，切换标签时隐藏/显示。
   断线后自动重连（重开 shell），避免偶发断开后卡在「连接已断开」。 */
const TermMgr = (() => {
  const host = document.getElementById("term-host");
  const sessions = {}; // sid -> { div, term, fit, ws, closedByUser, refused, waitingKey, retries, needsSshReconnect, receivedData }
  const MAX_RETRIES = 5;
  let _scrollback = 5000; // 滚动缓冲行数，可由顶部栏滑动条动态调整

  function emitStatus(sid, status) {
    try {
      window.dispatchEvent(new CustomEvent("termstatus", { detail: { sid, status } }));
    } catch (e) {}
  }

  async function ensureSshThenConnect(s, sid) {
    // 底层 SSH 已断，需要先重建 SSH，再开 WS
    try {
      emitStatus(sid, "connecting");
      const r = await fetch("/api/sessions/" + encodeURIComponent(sid) + "/reconnect", { method: "POST" });
      const j = await r.json();
      if (!j.ok) throw new Error(j.message || "SSH 重连失败");
      s.needsSshReconnect = false;
      connectWs(s, sid);
    } catch (e) {
      s.term.write("\r\n\x1b[31m[SSH 重连失败] " + e.message + "\x1b[0m\r\n");
      // 继续走 WS 重试计数
      onWsClose(s, sid);
    }
  }

  function onWsClose(s, sid) {
    if (s.closedByUser || s.refused || s.waitingKey) return;
    // 断开时重置 receivedData，这样重连成功后再次收到 shell 输出时才能触发 connected 状态
    s.receivedData = false;
    s.retries += 1;
    if (s.retries > MAX_RETRIES) {
      s.waitingKey = true;
      emitStatus(sid, "error");
      s.term.write("\r\n\x1b[31m[连接已断开，自动重连次数已达上限（5 次）]\x1b[0m\r\n");
      s.term.write("\x1b[33m按任意键重新发起连接，或点击左侧「重新连接」按钮。\x1b[0m\r\n");
      return;
    }
    emitStatus(sid, "connecting");
    s.term.write("\r\n\x1b[33m[连接已断开] 正在重连…（" + s.retries + "/" + MAX_RETRIES + "）\x1b[0m\r\n");
    setTimeout(() => {
      if (!s.closedByUser && !s.refused && !s.waitingKey) {
        if (s.needsSshReconnect) ensureSshThenConnect(s, sid);
        else connectWs(s, sid);
      }
    }, 1500);
  }

  function connectWs(s, sid) {
    const ws = new WebSocket(`/ws/terminal?sid=${encodeURIComponent(sid)}`);
    ws.binaryType = "arraybuffer";
    s.ws = ws;

    ws.onopen = () => {
      // 注意：不要在这里重置 s.retries，否则每次 ws 握手成功都会回到 1
      fitAndResize(s);
      s.term.focus();
    };
    ws.onmessage = (ev) => {
      // v1.91：只处理「当前活跃」WS 的消息——reconnect() 换新 WS 后，旧 WS 的
      // 残留消息（ EOF/closed 等）不得再写入终端或触发状态机
      if (s.ws !== ws) { try { ws.close(); } catch (e) {} return; }
      if (typeof ev.data === "string") {
        try {
          const obj = JSON.parse(ev.data);
          if (obj.type === "error") {
            Status.toast("终端错误", obj.message, "err");
          } else if (obj.type === "shell_refused") {
            // 远端拒绝分配交互式 shell，继续重连无意义
            s.refused = true;
            emitStatus(sid, "error");
            s.term.write("\r\n\x1b[31m[终端不可用] " + (obj.reason || "远端 shell 被拒绝") + "\x1b[0m\r\n");
            s.term.write("\x1b[33m建议：尝试用 root 或具备交互式 shell 权限的账户登录；或检查 NAS 是否关闭了该用户的 SSH Shell 权限。\x1b[0m\r\n");
          } else if (obj.type === "session_gone") {
            // 底层 SSH 已断开，标记需要先重建 SSH，再关闭当前 WS 触发重试流程
            s.needsSshReconnect = true;
            s.term.write("\r\n\x1b[33m[连接已断开] " + (obj.reason || "SSH 连接已断开") + "，正在尝试重建…\x1b[0m\r\n");
            try { ws.close(); } catch (e) {}
          } else if (obj.type === "device_info") {
            // 后端在连接成功 / sudo 提权完成后主动推送的设备信息，立即渲染到面板
            window.dispatchEvent(new CustomEvent("devicedata", {
              detail: { sid, data: obj.data || {} },
            }));
          }
          // type === "closed" 由后端在 shell 退出/异常时下发，重连逻辑统一由 onclose 处理
        } catch (e) { /* ignore */ }
        return;
      }
      // 收到真实 shell 输出，说明连接真正可用，此时才重置重试计数
      if (!s.receivedData) {
        s.receivedData = true;
        s.retries = 0;
        s.needsSshReconnect = false;
        emitStatus(sid, "connected");
      }
      s.term.write(new Uint8Array(ev.data));
    };
    // v1.91：onclose 同样只认「当前活跃」WS——reconnect() 在 WS 存活时主动
    // close() 换新连接，旧 WS 的 close 事件若也走 onWsClose 会与新一轮 connectWs
    // 各开一条 WS，两条通道互相 ensure_shell 关对方的 shell → 无限重连循环
    //（v1.90「编辑连接信息」首次触发该场景，表现为保存后终端一直重连）。
    ws.onclose = () => {
      if (s.ws !== ws) return;
      onWsClose(s, sid);
    };
    ws.onerror = () => { /* 由 onclose 统一处理重连 */ };
  }

  function sendResize(s) {
    if (s.ws && s.ws.readyState === WebSocket.OPEN) {
      s.ws.send(JSON.stringify({ type: "resize", rows: s.term.rows, cols: s.term.cols }));
    }
  }

  function fitAndResize(s) {
    // xterm.js 字体/容器尺寸变更后，先 fit 再主动通知后端 resize
    if (!s) return;
    try {
      s.fit.fit();
    } catch (e) {}
    sendResize(s);
  }

  function attach(sid) {
    if (sessions[sid]) return sessions[sid];

    const div = document.createElement("div");
    div.style.height = "100%";
    div.style.width = "100%";
    div.style.display = "none";
    div.style.position = "relative";
    div.style.overflow = "hidden";
    host.appendChild(div);

    const term = new Terminal({
      cursorBlink: true,
      fontSize: 13,
      scrollback: TermMgr._scrollback,
      fontFamily: 'Consolas, "Courier New", monospace',
      theme: TermMgr.termTheme(),
    });
    const fit = new FitAddon.FitAddon();
    term.loadAddon(fit);
    term.open(div);

    const s = { div, term, fit, ws: null, closedByUser: false, refused: false, waitingKey: false, needsSshReconnect: false, receivedData: false, retries: 0 };
    sessions[sid] = s;

    // 复制函数：统一走后端 Windows API，避免 WebView2 剪贴板权限弹窗
    // 复制后不 clearSelection，避免 xterm 自动把焦点/滚动跳回输入行
    const doCopy = async () => {
      const text = term.getSelection();
      if (!text) return false;
      try {
        const r = await fetch("/api/clipboard/write", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ text }),
        });
        const j = await r.json();
        if (j.ok) return true;
      } catch (e) {}
      return false;
    };

    const hasSel = () => term.getSelection().length > 0;

    // 捕获阶段拦截 Ctrl+C：像 PowerShell 那样，有选区时只复制、不滚动、不发送 \x03。
    // 在 capture 阶段（早于 xterm 自身的 keydown 处理）拦截，可彻底避免 xterm 因用户
    // 输入而把视口滚动到光标（复制后焦点/定位不会被打乱）。
    term.element.addEventListener("keydown", (ev) => {
      if (ev.ctrlKey && !ev.shiftKey && (ev.key === 'c' || ev.key === 'C')) {
        if (hasSel()) {
          ev.preventDefault();
          ev.stopPropagation();
          // 不清除选区，保持用户当前滚动定位
          doCopy();
        }
        // 无选区时不拦截：\x03 交由 xterm 正常发送，保留「中断当前命令」行为
      }
    }, true);

    // 键盘 / 尺寸事件绑定到当前 s.ws（重连后自动指向新连接）
    term.onData((data) => {
      if (s.waitingKey) {
        //  *重试达到上限后，按任意键重新发起连接
        s.waitingKey = false;
        s.retries = 0;
        s.term.write("\r\n\x1b[33m[重新连接中…]\x1b[0m\r\n");
        connectWs(s, sid);
        return;
      }
      if (s.ws && s.ws.readyState === WebSocket.OPEN) s.ws.send(data);
    });
    term.onResize((size) => sendResize(s));

    // Ctrl + 滚轮缩放终端字体（不缩放整个页面）
    const FONT_SIZE_KEY = "ugreen-nas-ssh-term-font-size";
    const savedFont = localStorage.getItem(FONT_SIZE_KEY);
    if (savedFont) {
      const fs = parseInt(savedFont, 10);
      if (fs >= 8 && fs <= 32) term.options.fontSize = fs;
    }
    term.element.addEventListener("wheel", (e) => {
      if (!e.ctrlKey) return;
      e.preventDefault();
      let fs = term.options.fontSize || 13;
      if (e.deltaY < 0) fs += 1;
      else fs -= 1;
      if (fs < 8) fs = 8;
      if (fs > 32) fs = 32;
      term.options.fontSize = fs;
      // 字体尺寸是异步渲染的，立即 fit 可能拿到旧的字符宽度，导致 cols 错误
      requestAnimationFrame(() => {
        setTimeout(() => fitAndResize(s), 30);
      });
      try { localStorage.setItem(FONT_SIZE_KEY, String(fs)); } catch (e) {}
    }, { passive: false });

    // 复制/粘贴快捷键：Ctrl+Shift+C/V；Ctrl+C 在存在选区时复制
    bindClipboard(term, s, hasSel, doCopy);

    emitStatus(sid, "connecting");
    connectWs(s, sid);

    // 首次布局后适配
    setTimeout(() => fitAndResize(s), 50);

    return s;
  }

  function writeToTerm(s, text) {
    // 把文本作为键盘输入发到后端（不直接 term.write，避免本地回显错位）
    if (s.ws && s.ws.readyState === WebSocket.OPEN) {
      s.ws.send(text);
    }
  }

  function bindClipboard(term, s, hasSel, doCopy) {
    // 粘贴函数：统一走后端 Windows API，避免 WebView2 剪贴板权限弹窗
    const doPaste = async () => {
      try {
        const r = await fetch("/api/clipboard/read");
        const j = await r.json();
        if (j.ok && j.data && j.data.text) {
          writeToTerm(s, j.data.text);
          try { s.term.focus(); } catch (e) {}
          return true;
        }
      } catch (e) {}
      return false;
    };

    term.onKey(async (e) => {
      const ev = e.domEvent;
      // Ctrl+Shift+C => 复制
      if (ev.ctrlKey && ev.shiftKey && (ev.key === 'C' || ev.key === 'c')) {
        ev.preventDefault();
        await doCopy();
        return;
      }
      // Ctrl+Shift+V => 粘贴
      if (ev.ctrlKey && ev.shiftKey && (ev.key === 'V' || ev.key === 'v')) {
        ev.preventDefault();
        await doPaste();
        return;
      }
      // Ctrl+V => 粘贴（Windows 用户最自然的粘贴习惯）
      if (ev.ctrlKey && !ev.shiftKey && (ev.key === 'V' || ev.key === 'v')) {
        ev.preventDefault();
        await doPaste();
        return;
      }
      // Ctrl+C 的复制逻辑已移至 capture 阶段拦截（见上方 keydown 监听器），
      // 此处不再处理，避免与捕获阶段重复触发。
    });

    // 右键直接粘贴（不弹菜单）：右键 = 把系统剪贴板内容送入终端
    term.element.addEventListener("contextmenu", (ev) => {
      ev.preventDefault();
      // 先让 xterm 重新获得焦点，再粘贴，保证粘贴后回车等按键正常
      try { term.focus(); } catch (e) {}
      doPaste();
    });
  }

  function show(sid) {
    Object.keys(sessions).forEach((k) => {
      sessions[k].div.style.display = k === sid ? "block" : "none";
    });
    const s = sessions[sid];
    if (s) {
      fitAndResize(s);
      s.term.focus();
    }
  }

  function refitAll() {
    Object.keys(sessions).forEach((k) => {
      fitAndResize(sessions[k]);
    });
  }

  function stop(sid) {
    const s = sessions[sid];
    if (!s) return;
    s.closedByUser = true;          // 主动停止，不再自动重连
    s.waitingKey = false;
    s.needsSshReconnect = false;
    try { s.ws.close(); } catch (e) {}
  }

  function reconnect(sid) {
    const s = sessions[sid];
    if (!s) return;
    s.closedByUser = false;
    s.refused = false;
    s.waitingKey = false;
    s.needsSshReconnect = false;
    s.receivedData = false;
    s.retries = 0;
    try { s.ws.close(); } catch (e) {}
    emitStatus(sid, "connecting");
    connectWs(s, sid);
    fitAndResize(s);
    s.term.focus();
  }

  function dispose(sid) {
    const s = sessions[sid];
    if (!s) return;
    s.closedByUser = true;          // 主动关闭，不再重连
    try { s.ws.close(); } catch (e) {}
    try { s.term.dispose(); } catch (e) {}
    if (s.div.parentNode) s.div.parentNode.removeChild(s.div);
    delete sessions[sid];
  }

  function setFontSize(fs) {
    Object.keys(sessions).forEach((sid) => {
      try {
        const s = sessions[sid];
        s.term.options.fontSize = fs;
        requestAnimationFrame(() => {
          setTimeout(() => fitAndResize(s), 30);
        });
      } catch (e) {}
    });
  }

  function setScrollback(lines) {
    lines = parseInt(lines, 10);
    if (isNaN(lines) || lines < 0) return;
    _scrollback = lines;
    // xterm 支持动态修改 scrollback：扩容立即生效；缩容会裁掉超出范围的旧行
    Object.keys(sessions).forEach((sid) => {
      try { sessions[sid].term.options.scrollback = lines; } catch (e) {}
    });
  }

  // 终端配色跟随主题（v1.75：扩展多套皮肤，配色取自各主题官方调色板）
  const TERM_THEMES = {
    light: { background: "#0f1419", foreground: "#d6e1ef", cursor: "#1d4ed8", selectionBackground: "#b3d4ff" },
    dark:  { background: "#0a0d11", foreground: "#e6edf3", cursor: "#7dd3fc", selectionBackground: "#264f78" },
    // Catppuccin Mocha 官方 ANSI
    catppuccin: {
      background: "#1e1e2e", foreground: "#cdd6f4", cursor: "#f5e0dc", selectionBackground: "#45475a",
      black: "#45475a", red: "#f38ba8", green: "#a6e3a1", yellow: "#f9e2af",
      blue: "#89b4fa", magenta: "#cba6f7", cyan: "#94e2d5", white: "#bac2de",
      brightBlack: "#585b70", brightRed: "#f38ba8", brightGreen: "#a6e3a1", brightYellow: "#f9e2af",
      brightBlue: "#89b4fa", brightMagenta: "#cba6f7", brightCyan: "#94e2d5", brightWhite: "#a6adc8",
    },
    // Dracula 官方 ANSI
    dracula: {
      background: "#1e2029", foreground: "#f8f8f2", cursor: "#f8f8f2", selectionBackground: "#44475a",
      black: "#21222c", red: "#ff5555", green: "#50fa7b", yellow: "#f1fa8c",
      blue: "#bd93f9", magenta: "#ff79c6", cyan: "#8be9fd", white: "#f8f8f2",
      brightBlack: "#6272a4", brightRed: "#ff6e6e", brightGreen: "#69ff94", brightYellow: "#ffffa5",
      brightBlue: "#d6acff", brightMagenta: "#ff92df", brightCyan: "#a4ffff", brightWhite: "#ffffff",
    },
    // Nord 官方 ANSI（nordtheme/nord src/palette）
    nord: {
      background: "#2e3440", foreground: "#e5e9f0", cursor: "#d8dee9", selectionBackground: "#434c5e",
      black: "#3b4252", red: "#bf616a", green: "#a3be8c", yellow: "#ebcb8b",
      blue: "#81a1c1", magenta: "#b48ead", cyan: "#88c0d0", white: "#e5e9f0",
      brightBlack: "#4c566a", brightRed: "#bf616a", brightGreen: "#a3be8c", brightYellow: "#ebcb8b",
      brightBlue: "#81a1c1", brightMagenta: "#b48ead", brightCyan: "#8fbcbb", brightWhite: "#eceff4",
    },
    // Tokyo Night（folke/tokyonight.nvim）
    tokyonight: {
      background: "#1a1b26", foreground: "#c0caf5", cursor: "#c0caf5", selectionBackground: "#33467c",
      black: "#15161e", red: "#f7768e", green: "#9ece6a", yellow: "#e0af68",
      blue: "#7aa2f7", magenta: "#bb9af7", cyan: "#7dcfff", white: "#a9b1d6",
      brightBlack: "#414868", brightRed: "#f7768e", brightGreen: "#9ece6a", brightYellow: "#e0af68",
      brightBlue: "#7aa2f7", brightMagenta: "#bb9af7", brightCyan: "#7dcfff", brightWhite: "#c0caf5",
    },
    // v1.77 青绿深色（teal）：与界面同源的深青底 + 青绿强调
    teal: {
      background: "#0a1412", foreground: "#d7ece4", cursor: "#2dd4bf", selectionBackground: "#1d4038",
      black: "#1b382f", red: "#f87171", green: "#34d399", yellow: "#fbbf24",
      blue: "#38bdf8", magenta: "#a78bfa", cyan: "#2dd4bf", white: "#b8d8cd",
      brightBlack: "#4b6b61", brightRed: "#fca5a5", brightGreen: "#6ee7b7", brightYellow: "#fcd34d",
      brightBlue: "#7dd3fc", brightMagenta: "#c4b5fd", brightCyan: "#5eead4", brightWhite: "#e6f4ee",
    },
    // v1.76 浅绿定制（薄荷绿浅色）
    mint: {
      background: "#f4fdf7", foreground: "#234337", cursor: "#16a34a", selectionBackground: "#c9ecda",
      black: "#2c4a3b", red: "#d92638", green: "#10893e", yellow: "#b5730d",
      blue: "#1a6fd4", magenta: "#a626a4", cyan: "#0d7d8c", white: "#cfe8da",
      brightBlack: "#7fa891", brightRed: "#ef4d5e", brightGreen: "#23a559", brightYellow: "#d68f1f",
      brightBlue: "#3d8bfc", brightMagenta: "#c04fc0", brightCyan: "#2aa8b8", brightWhite: "#f2fbf5",
    },
    // v1.76 Everforest Light（sainnhe/everforest 官方调色板）
    everforest: {
      background: "#fdf6e3", foreground: "#5c6a72", cursor: "#8da101", selectionBackground: "#e0d8ba",
      black: "#5c6a72", red: "#f85552", green: "#8da101", yellow: "#dfa000",
      blue: "#3a94c5", magenta: "#df69ba", cyan: "#35a77c", white: "#a6b0a0",
      brightBlack: "#829181", brightRed: "#f66651", brightGreen: "#a0b529", brightYellow: "#eab700",
      brightBlue: "#50a6d6", brightMagenta: "#f07fc0", brightCyan: "#4cc2a6", brightWhite: "#e5e0c8",
    },
    // v1.76 Solarized Light（ethanschoonover/solarized 官方调色板）
    solarized: {
      background: "#fdf6e3", foreground: "#586e75", cursor: "#268bd2", selectionBackground: "#d8d0b4",
      black: "#073642", red: "#dc322f", green: "#859900", yellow: "#b58900",
      blue: "#268bd2", magenta: "#d33682", cyan: "#2aa198", white: "#eee8d5",
      brightBlack: "#839496", brightRed: "#cb4b16", brightGreen: "#93a100", brightYellow: "#d0a900",
      brightBlue: "#4aa3e0", brightMagenta: "#dc6ea6", brightCyan: "#3fb8ae", brightWhite: "#e3ddc6",
    },
  };
  function termTheme() {
    return TERM_THEMES[document.documentElement.dataset.theme] || TERM_THEMES.light;
  }

  // 切换主题时，更新所有已存在终端的配色
  function setTheme() {
    const t = termTheme();
    Object.keys(sessions).forEach((sid) => {
      try {
        const term = sessions[sid].term;
        term.options.theme = t;
        term.refresh(0, term.rows - 1);
      } catch (e) {}
    });
  }

  return { attach, show, refitAll, stop, reconnect, dispose, setFontSize, setScrollback, termTheme, setTheme };
})();

window.addEventListener("resize", () => TermMgr.refitAll());

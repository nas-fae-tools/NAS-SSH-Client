/* 设备信息面板：展示 NAS 的 SN / 型号 / CPU / 内存 / 存储 / uglink */
const DeviceInfo = (() => {
  let sid = null;
  let refreshTimer = null;
  const box = document.getElementById("device-info");
  const AUTO_REFRESH_INTERVAL = 10000; // 每 10 秒自动刷新

  function fmtSize(n) {
    if (!n || n < 0) return "-";
    if (n < 1024) return n + " B";
    if (n < 1024 * 1024) return (n / 1024).toFixed(1) + " KB";
    if (n < 1024 * 1024 * 1024) return (n / 1024 / 1024).toFixed(1) + " MB";
    return (n / 1024 / 1024 / 1024).toFixed(2) + " GB";
  }
  function pct(used, total) {
    if (!total) return 0;
    return Math.min(100, Math.round((used / total) * 100));
  }
  function barClass(p) {
    if (p >= 90) return "crit";
    if (p >= 75) return "warn";
    return "";
  }
  function escapeHtml(s) {
    if (s == null) return "";
    return String(s)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  // 把挂载路径转换成易读名称
  // /volume1 -> 存储空间1, /mnt/@usb -> USB, /mnt/@ext -> 外部扩展存储
  function displayName(mount) {
    const m = String(mount || "");
    const vol = m.match(/^\/volume(\d+)$/);
    if (vol) return `存储空间${vol[1]}`;
    if (m === "/mnt/@usb") return "USB 存储";
    if (m === "/mnt/@ext") return "外部扩展存储";
    return m;
  }

  function renderMounts(title, mounts) {
    if (!mounts || mounts.length === 0) return "";
    let html = `<div class="dev-sub-title">${escapeHtml(title)}</div>`;
    html += '<div class="dev-mount-list">';
    mounts.forEach((m) => {
      const mp = pct(m.used, m.total);
      const name = displayName(m.mount);
      html += `<div class="dev-mount">` +
        `<div class="mp">${escapeHtml(name)}</div>` +
        `<div class="ms">${fmtSize(m.used)} / ${fmtSize(m.total)} · ${mp}%</div>` +
        `<div class="dev-bar ${barClass(mp)}"><span style="width:${mp}%"></span></div>` +
        `</div>`;
    });
    html += '</div>';
    return html;
  }

  function render(d) {
    const cpuCores = d.cpu_cores ? `${d.cpu_cores} 核` : "";
    const cpuThreads = d.cpu_threads && d.cpu_threads !== d.cpu_cores ? `${d.cpu_threads} 线程` : "";
    const cpu = [d.cpu_model, [cpuCores, cpuThreads].filter(Boolean).join("/")].filter(Boolean).join(" ") || "-";
    const memP = pct(d.mem_used, d.mem_total);
    const uglink = d.uglink || "";
    const uglinkDisabled = d.uglink_disabled;

    // 关键修复：每个可填充字段用 data-key 唯一标识，避免按 card 索引错位
    let html = '<div class="dev-card">';
    html += '<div class="dev-row"><span class="k">SN</span><span class="v" data-key="sn"></span></div>';
    // uglink 移到 SN 下方第一栏
    if (uglink) {
      html += '<div class="dev-row"><span class="k">uglink</span><span class="v"><a class="dev-link" id="uglink-jump"></a></span></div>';
    } else if (uglinkDisabled) {
      html += '<div class="dev-row"><span class="k">uglink</span><span class="v" style="color:#ef4444" data-key="uglink-empty">请检查uglink功能是否开启</span></div>';
    } else {
      html += '<div class="dev-row"><span class="k">uglink</span><span class="v" data-key="uglink-empty">未获取到（日志中无 uglink 地址）</span></div>';
    }
    html += '<div class="dev-row"><span class="k">设备型号</span><span class="v" data-key="model"></span></div>';
    html += '<div class="dev-row"><span class="k">设备名称</span><span class="v" data-key="name"></span></div>';
    html += '<div class="dev-row"><span class="k">内核</span><span class="v" data-key="uname"></span></div>';
    html += '</div>';

    html += '<div class="dev-card">';
    html += '<div class="dev-row"><span class="k">CPU</span><span class="v" data-key="cpu"></span></div>';
    html += '</div>';

    html += '<div class="dev-card">';
    html += '<div class="dev-sub-title">内存</div>';
    html += `<div class="dev-row"><span class="k">已用/总量</span><span class="v">${fmtSize(d.mem_used)} / ${fmtSize(d.mem_total)}</span></div>`;
    html += `<div class="dev-bar ${barClass(memP)}"><span style="width:${memP}%"></span></div>`;
    html += `<div class="dev-usage-label">占用 ${memP}%</div>`;
    html += '</div>';

    // 存储空间（优先显示）
    html += '<div class="dev-card">';
    html += renderMounts("存储空间", d.disk_storage_mounts);
    html += '</div>';

    // 系统盘
    html += '<div class="dev-card">';
    html += renderMounts("系统盘", d.disk_system_mounts);
    html += '</div>';

    box.innerHTML = html;

    // 按 data-key 填充文本，彻底避免索引错位
    const set = (key, text) => {
      const el = box.querySelector(`[data-key="${key}"]`);
      if (el) el.textContent = text;
    };
    set('sn', d.sn || '-');
    set('model', d.model || '-');
    set('name', d.name || '-');
    set('uname', d.uname || '-');
    set('cpu', cpu);

    if (uglink) {
      const link = box.querySelector("#uglink-jump");
      if (link) {
        link.textContent = uglink;
        link.href = "#";
        link.addEventListener("click", (e) => {
          e.preventDefault();
          try { window.open(uglink, "_blank"); } catch (e2) {}
        });
      }
    }
  }

  async function refresh() {
    if (!sid) {
      box.innerHTML = '<div class="device-empty">请先在左侧选择一个已连接的会话。</div>';
      return;
    }
    try {
      const r = await fetch("/api/device/info?sid=" + encodeURIComponent(sid));
      const j = await r.json();
      if (!j.ok) throw new Error(j.message || "获取失败");
      render(j.data || {});
    } catch (e) {
      box.innerHTML = '<div class="device-empty">获取失败：' + escapeHtml(e.message) + '</div>';
    }
  }

  function startAutoRefresh() {
    stopAutoRefresh();
    refreshTimer = setInterval(refresh, AUTO_REFRESH_INTERVAL);
  }

  function stopAutoRefresh() {
    if (refreshTimer) {
      clearInterval(refreshTimer);
      refreshTimer = null;
    }
  }

  function setSid(s) {
    sid = s;
    if (!document.getElementById("body-device").hidden) {
      refresh();
      startAutoRefresh();
    }
  }

  // 切换标签时启停自动刷新
  function onVisible() {
    if (sid && !document.getElementById("body-device").hidden) {
      refresh();
      startAutoRefresh();
    } else {
      stopAutoRefresh();
    }
  }

  document.getElementById("device-refresh").addEventListener("click", refresh);

  // 页面可见性变化时暂停/恢复刷新，避免后台无意义请求
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) {
      stopAutoRefresh();
    } else {
      onVisible();
    }
  });

  // 供后端 WebSocket 推送的实时数据直接渲染（无需重新 fetch）
  function renderData(pushSid, data) {
    // 只渲染当前正在查看的会话，避免其他会话的推送覆盖面板
    if (!sid || pushSid !== sid) return;
    render(data || {});
  }

  return { refresh, setSid, onVisible, startAutoRefresh, stopAutoRefresh, renderData };
})();

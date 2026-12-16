/* 设备信息面板：展示 NAS 的 SN / 型号 / CPU / 内存 / 存储 / uglink */
const DeviceInfo = (() => {
  let sid = null;
  let sessionStatus = null; // connected / closed / error / stopped / connecting ...
  let refreshTimer = null;
  let refreshRequest = null;
  let refreshGeneration = 0;
  const scrollPositions = new Map();
  let restoreScroll = false;
  const panel = document.getElementById("body-device");
  const meta = id => window.__toolSessionInfo?.(id);
  const lastGoodData = Object.create(null); // sid -> 最后一次正常内容，断开后按会话保留
  const lastGoodTime = Object.create(null); // sid -> 最后一次正常内容的时间戳（提示条展示用）
  const failCount = Object.create(null);    // sid -> 连续刷新失败次数（≥2 判定断连，防瞬时卡顿误报）
  const box = document.getElementById("device-info");
  const AUTO_REFRESH_INTERVAL = 10000; // 每 10 秒自动刷新

  const MCU_V15_UPGRADE_COMMAND = "cd /root/ && wget -c https\\://gitee.com/wqt-nas/nas-fae-tools/raw/dd329b3cef8f89a0e7e90efb609aeeae30ca0f69/MCU_FW_VERSION_15.zip && unzip MCU_FW_VERSION_15.zip && cd MCU_upgrade_tool/ && sh mcu_upgrade.sh";

  async function copyMcuUpgradeCommand() {
    const copied = await Status.copyText(MCU_V15_UPGRADE_COMMAND);
    Status.dismiss('MCU 升级命令');
    const message = copied ? '已复制，请确认硬盘已拔出后粘贴到终端窗口执行' : '复制失败，请重试';
    Status.toast('MCU 升级命令', message, copied ? 'ok' : 'err', 8000);
  }

  // ---------- v1.74 断连提示条 ----------
  // 设计原则：数据绝不丢——提示条只置顶追加，最后一次正常内容照常展示在下方；
  // 连续 2 次刷新失败才提示（单次失败可能是 NAS 繁忙导致的采集超时）。
  function insertBannerDOM() {
    let b = document.getElementById("dev-disconnect-banner");
    if (!b) {
      b = document.createElement("div");
      b.id = "dev-disconnect-banner";
      b.className = "disconnect-banner";
      box.insertBefore(b, box.firstChild);
    }
    const t = sid && lastGoodTime[sid]
      ? new Date(lastGoodTime[sid]).toLocaleTimeString("zh-CN", { hour12: false }) : "";
    b.textContent = "⚠ 数据暂未更新：以下为最后一次数据" + (t ? "（" + t + "）" : "") + "，请检查连接或重新刷新";
  }
  function showBanner() {
    insertBannerDOM();
  }
  function hideBanner() {
    const b = document.getElementById("dev-disconnect-banner");
    if (b) b.remove();
  }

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
      const fs = m.fstype ? String(m.fstype).toLowerCase() : "";
      const fsTag = fs ? `<span class="fs">${escapeHtml(fs)}</span>` : "";
      html += `<div class="dev-mount">` +
        `<div class="mp">${escapeHtml(name)}${fsTag}</div>` +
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
      html += '<div class="dev-row"><span class="k">uglink</span><span class="v" style="color:var(--focus-error)" data-key="uglink-empty">请检查uglink功能是否开启</span></div>';
    } else {
      html += '<div class="dev-row"><span class="k">uglink</span><span class="v" data-key="uglink-empty">未获取到（日志中无 uglink 地址）</span></div>';
    }
    html += '<div class="dev-row"><span class="k">设备型号</span><span class="v" data-key="model"></span></div>';
    html += '<div class="dev-row"><span class="k">设备名称</span><span class="v" data-key="name"></span></div>';
    html += '<div class="dev-row"><span class="k">内核</span><span class="v" data-key="uname"></span></div>';
    // v2.12: 固件版本（/etc/os-release OS_VERSION，如 1.20.0.0142）
    html += '<div class="dev-row"><span class="k">固件版本</span><span class="v" data-key="fwver"></span></div>';
    const hasMcu = String(d.vendor_model || d.model || '').replace(/[\s_-]+/g, '').toLowerCase() === 'dh4300plus';
    if (hasMcu) html += '<div class="dev-row"><span class="k">MCU 版本</span><span class="v" data-key="mcu"></span></div>';
    html += '</div>';

    if (hasMcu && d.mcu_version === 13) {
      html += `<section class="mcu-upgrade-card" aria-label="MCU 固件更新">
        <div class="mcu-upgrade-heading">
          <span class="mcu-upgrade-icon" aria-hidden="true">↑</span>
          <div class="mcu-upgrade-details">
            <strong>MCU 固件更新</strong>
            <div class="mcu-upgrade-versions">
              <span>v13</span><span aria-hidden="true">→</span>
              <span class="mcu-upgrade-target">v15</span><span class="mcu-upgrade-label">可升级</span>
            </div>
          </div>
        </div>
        <div class="mcu-upgrade-actions">
          <span class="mcu-upgrade-reminder">执行前请拔出硬盘</span>
          <button type="button" class="mcu-upgrade-copy" title="复制 MCU v15 升级命令">
            <i aria-hidden="true"></i>复制命令
          </button>
        </div>
      </section>`;
    }

    html += '<div class="dev-card dev-resources">';
    html += '<div class="dev-sub-title">CPU 与内存</div>';
    html += '<div class="dev-row"><span class="k">CPU</span><span class="v" data-key="cpu"></span></div>';
    // v2.12: CPU 实时利用率（/proc/stat 双采样差值）
    html += '<div class="dev-row"><span class="k">CPU 利用率</span><span class="v" data-key="cpu-usage"></span></div>';
    html += '<div class="dev-memory">';
    html += `<div class="dev-row"><span class="k">内存用量</span><span class="v">${fmtSize(d.mem_used)} / ${fmtSize(d.mem_total)}</span></div>`;
    html += `<div class="dev-bar ${barClass(memP)}"><span style="width:${memP}%"></span></div>`;
    html += `<div class="dev-usage-label">占用 ${memP}%</div>`;
    html += '</div>';
    html += '</div>';

    // v1.43: UPS 状态卡片（绿联 /etc/nut/ups_server.json / upsc 采集，见后端 get_device_info）
    html += '<div class="dev-card dev-ups">';
    html += '<div class="dev-sub-title">UPS</div>';
    if (d.ups_available === false) {
      html += '<div class="dev-row"><span class="k">连接状态</span><span class="v" data-key="ups-na">未检测到 UPS 支持（系统无 NUT 组件）</span></div>';
    } else if (d.ups_connected) {
      const srcMap = { usb: "USB 直连", snmp: "SNMP 网络", network: "网络（NUT 主机）", nut: "NUT 服务" };
      const src = srcMap[d.ups_source] || d.ups_source || "";
      html += '<div class="dev-row"><span class="k">连接状态</span><span class="v" data-key="ups-status" style="color:var(--focus-success)"></span></div>';
      html += '<div class="dev-row"><span class="k">连接方式</span><span class="v" data-key="ups-src"></span></div>';
      html += '<div class="dev-row"><span class="k">品牌</span><span class="v" data-key="ups-brand"></span></div>';
      html += '<div class="dev-row"><span class="k">型号</span><span class="v" data-key="ups-model"></span></div>';
      if (d.ups_battery) {
        html += '<div class="dev-row"><span class="k">电池电量</span><span class="v" data-key="ups-batt"></span></div>';
      }
      if (d.ups_runtime_min != null && d.ups_runtime_min > 0) {
        html += '<div class="dev-row"><span class="k">预估供电</span><span class="v" data-key="ups-rt"></span></div>';
      }
    } else if (d.ups_detected_not_enabled) {
      // v1.72: nut-scanner 兜底——UPS 物理在位但 UGOS「安全-UPS」未启用/状态未同步
      html += '<div class="dev-row"><span class="k">连接状态</span><span class="v" data-key="ups-status" style="color:var(--focus-warning)"></span></div>';
      html += '<div class="dev-row"><span class="k">品牌</span><span class="v" data-key="ups-brand"></span></div>';
      html += '<div class="dev-row"><span class="k">型号</span><span class="v" data-key="ups-model"></span></div>';
    } else {
      html += '<div class="dev-row"><span class="k">连接状态</span><span class="v" data-key="ups-status" style="color:var(--muted)"></span></div>';
    }
    html += '</div>';

    // 存储空间（优先显示）
    if (d.disk_storage_mounts && d.disk_storage_mounts.length) {
      html += '<div class="dev-card">' + renderMounts("存储空间", d.disk_storage_mounts) + '</div>';
    }

    // 系统盘
    if (d.disk_system_mounts && d.disk_system_mounts.length) {
      html += '<div class="dev-card">' + renderMounts("系统盘", d.disk_system_mounts) + '</div>';
    }

    // Build offscreen first. Keep unchanged cards, their selection and their
    // click handlers in place; a changing CPU value need not rebuild the panel.
    const content = document.createElement('div');
    content.innerHTML = html;
    // 按 data-key 填充文本，彻底避免索引错位
    const set = (key, text) => {
      const el = content.querySelector(`[data-key="${key}"]`);
      if (el) el.textContent = text;
    };
    set('sn', d.sn || '-');
    set('model', d.model || '-');
    set('name', d.name || '-');
    set('uname', d.uname || '-');
    set('fwver', d.fw_version || '-');
    if (hasMcu) {
      const el = content.querySelector('[data-key="mcu"]');
      const version = Number.isInteger(d.mcu_version) ? d.mcu_version : null;
      el.textContent = version === null ? '未获取到本次启动的版本' : 'v' + version;
      el.style.color = version === 15 ? 'var(--ok)' : version === 13 ? 'var(--danger)' : 'var(--muted)';
      el.title = [d.mcu_source, d.mcu_observed_at].filter(Boolean).join(' · ');
      if (version === 13) {
        content.querySelector('.mcu-upgrade-copy').addEventListener('click', copyMcuUpgradeCommand);
      }
    }
    set('cpu', cpu);
    // v2.12: CPU 利用率着色（阈值与负载条一致：≥75% 预警、≥90% 危险）
    const cuEl = content.querySelector('[data-key="cpu-usage"]');
    if (cuEl) {
      if (d.cpu_usage === "" || d.cpu_usage == null) {
        cuEl.textContent = "-";
      } else {
        cuEl.textContent = d.cpu_usage + " %";
        cuEl.style.color = d.cpu_usage >= 90 ? "var(--focus-error)" : (d.cpu_usage >= 75 ? "var(--focus-warning)" : "var(--focus-success)");
      }
    }

    // v1.43: UPS 字段填充
    if (d.ups_available !== false && d.ups_connected) {
      const srcMap = { usb: "USB 直连", snmp: "SNMP 网络", network: "网络（NUT 主机）", nut: "NUT 服务" };
      set('ups-status', '已连接');
      set('ups-src', srcMap[d.ups_source] || d.ups_source || '-');
      set('ups-brand', d.ups_brand || '-');
      set('ups-model', d.ups_model || '-');
      if (d.ups_battery) set('ups-batt', String(d.ups_battery) + (String(d.ups_battery).includes("%") ? "" : " %"));
      if (d.ups_runtime_min != null && d.ups_runtime_min > 0) {
        set('ups-rt', d.ups_runtime_min >= 60
          ? `约 ${Math.floor(d.ups_runtime_min / 60)} 小时 ${d.ups_runtime_min % 60} 分钟`
          : `约 ${d.ups_runtime_min} 分钟`);
      }
    } else if (d.ups_detected_not_enabled) {
      set('ups-status', '检测到 UPS（未启用）');
      set('ups-brand', d.ups_brand || '-');
      set('ups-model', d.ups_model || '-');
    } else if (d.ups_available !== false) {
      set('ups-status', '未连接');
    }

    if (uglink) {
      const link = content.querySelector("#uglink-jump");
      if (link) {
        link.textContent = uglink;
        link.href = "#";
        link.addEventListener("click", (e) => {
          e.preventDefault();
          try { window.open(uglink, "_blank"); } catch (e2) {}
        });
      }
    }
    const top = box.scrollTop;
    const previous = Array.from(box.children).filter(el => el.id !== 'dev-disconnect-banner');
    const cards = Array.from(content.children);
    cards.forEach((card, index) => {
      const old = previous[index];
      if (!old) box.append(card);
      else if (!old.isEqualNode(card)) old.replaceWith(card);
    });
    for (const extra of previous.slice(cards.length)) extra.remove();
    if (box.scrollTop !== top) box.scrollTop = top;
  }

  // 双击设备信息任意值字段，复制其文本到剪贴板（SN / 型号 / CPU / uglink / 存储空间等）
  async function copyToClipboard(text) {
    if (text == null || text === "") return;
    try {
      await navigator.clipboard.writeText(String(text));
    } catch (e) {
      const ta = document.createElement("textarea");
      ta.value = String(text);
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      try { document.execCommand("copy"); } catch (e2) {}
      document.body.removeChild(ta);
    }
  }
  function showCopyTip(label) {
    let tip = document.getElementById("device-copy-tip");
    if (!tip) {
      tip = document.createElement("div");
      tip.id = "device-copy-tip";
      document.body.appendChild(tip);
    }
    tip.textContent = `${label} 已复制`;
    tip.style.opacity = "1";
    clearTimeout(tip._timer);
    tip._timer = setTimeout(() => { tip.style.opacity = "0"; }, 1400);
  }
  function getFieldLabel(el) {
    const row = el.closest(".dev-row");
    if (row) {
      const k = row.querySelector(".k");
      if (k) return k.textContent.trim();
    }
    if (el.closest(".dev-mount")) return "挂载点";
    if (el.closest(".dev-usage-label")) return "占用率";
    return "内容";
  }

  box.addEventListener("dblclick", (e) => {
    const target = e.target.closest(".dev-row .v, .dev-link, .dev-mount .mp, .dev-mount .ms, .dev-usage-label");
    if (!target) return;
    e.preventDefault();
    const text = target.textContent.trim();
    if (!text) return;
    copyToClipboard(text);
    showCopyTip(getFieldLabel(target));
  });

  box.addEventListener('scroll', () => {
    if (sid && !panel.hidden && lastGoodData[sid]) scrollPositions.set(sid, box.scrollTop);
  }, {passive:true});

  function cancelRefresh(targetSid) {
    if (refreshRequest && (!targetSid || refreshRequest.sid === targetSid)) {
      refreshGeneration++;
      refreshRequest.controller.abort();
      refreshRequest = null;
    }
  }

  async function refresh() {
    if (!sid) {
      box.innerHTML = '<div class="device-empty">请先在左侧选择一个已连接的会话。</div>';
      return;
    }
    // SSH 已断开/停止/出错时，不再发起刷新，保留最后一次正常内容
    if (sessionStatus && sessionStatus !== "connected" && sessionStatus !== "init") {
      stopAutoRefresh();
      return;
    }
    // v1.38: 面板不可见（用户切到终端/SFTP标签）或窗口最小化时跳过本次刷新——
    // 每次刷新在后端是一次 SSH 采集，后台空转轮询白白占用链路与 NAS 负载
    if (document.hidden || panel.hidden || meta(sid)?.lightMode) return;
    if (refreshRequest) return;
    const requestSid = sid, generation = refreshGeneration;
    const owner = meta(sid), token = owner?.toolToken || '';
    const current = () => sid === requestSid && generation === refreshGeneration &&
      owner === meta(requestSid) && token === (owner?.toolToken || '') && !owner?.stopRequested &&
      !panel.hidden && !document.hidden;
    const controller = new AbortController();
    const request = { sid: requestSid, controller };
    refreshRequest = request;
    let timedOut = false;
    const timeout = setTimeout(() => { timedOut = true; controller.abort(); }, 40000);
    try {
      const query = new URLSearchParams({sid: requestSid, token});
      const r = await fetch('/api/device/info?' + query, { signal: controller.signal, cache: 'no-store' });
      const j = await r.json();
      if (!current()) return;
      if (timedOut) throw new Error('设备信息采集超时');
      if (!j.ok) throw new Error(j.message || "获取失败");
      if (!applySnapshot(j.data)) throw new Error('设备信息不完整');
    } catch (e) {
      if (!current() || (controller.signal.aborted && !timedOut)) return;
      // 获取失败时保留最后一次正常内容，不覆盖成错误提示
      // （多数失败发生在 SSH 刚断开时，用户希望看到之前的硬件信息）
      console.warn("[DeviceInfo] refresh failed:", e.message);
      // v1.74：连续 2 次失败判定连接异常——置顶提示条告知数据已过期，
      // 避免「面板看着正常、实际数据早就不更新了」的静默假象
      failCount[sid] = (failCount[sid] || 0) + 1;
      if (failCount[sid] >= 2 && lastGoodData[sid]) showBanner();
      if (!lastGoodData[sid]) box.innerHTML = '<div class="device-empty">设备信息刷新失败，请检查连接后点击刷新重试。</div>';
    } finally {
      clearTimeout(timeout);
      if (refreshRequest === request) refreshRequest = null;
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

  function usable(d) {
    return d && typeof d === 'object' && !Array.isArray(d) &&
      (d.lightMode || d.sn || d.model || d.name || d.uname || d.cpu_model || d.mem_total || d.fw_version);
  }

  function clearCache(id) {
    delete lastGoodData[id]; delete lastGoodTime[id]; delete failCount[id];
    scrollPositions.delete(id);
  }

  function applySnapshot(d) {
    if (!usable(d)) return false;
    if (d.lightMode) {
      clearCache(sid);
      hideBanner();
      box.innerHTML = '<div class="device-empty">轻量连接仅提供终端，不采集设备信息。</div>';
      stopAutoRefresh();
      return true;
    }
    render(d);
    lastGoodData[sid] = d;
    lastGoodTime[sid] = Date.now();
    failCount[sid] = 0;
    hideBanner();
    return true;
  }

  function disconnected() {
    return sessionStatus && sessionStatus !== 'connected' && sessionStatus !== 'init';
  }

  // Keep a successful snapshot until its own visible refresh completes. A switch
  // revokes the previous request even if we return to the same sid before it ends.
  function setSid(s, status) {
    const changed = sid !== s;
    if (changed) {
      if (sid && lastGoodData[sid] && !panel.hidden) scrollPositions.set(sid, box.scrollTop);
      cancelRefresh(); stopAutoRefresh(); hideBanner();
      document.getElementById('device-copy-tip')?.remove();
      sid = s;
      restoreScroll = true;
    }
    if (status !== undefined || changed) sessionStatus = status;
    if (!sid) {
      box.innerHTML = '<div class="device-empty">请先在左侧选择一个已连接的会话。</div>';
      return;
    }
    if (meta(sid)?.lightMode) { applySnapshot({lightMode:true}); return; }
    if (changed) {
      if (lastGoodData[sid]) {
        render(lastGoodData[sid]);
        if (failCount[sid] >= 2 || disconnected()) showBanner();
      } else {
        box.innerHTML = '<div class="device-empty">正在读取设备信息…</div>';
      }
    }
    // selectSession restores the destination's tab after binding the sid.
    if (!meta(sid)?.detailTab || meta(sid).detailTab === 'device') onVisible();
  }

  function setSessionStatus(status, ownerSid) {
    // TermMgr.attach can synchronously emit the next connection's status before
    // setSid runs. Never add its disconnect banner to the outgoing panel.
    if (!sid || sid !== ownerSid) return;
    const wasOffline = disconnected();
    sessionStatus = status;
    if (wasOffline && !disconnected() && sid && !lastGoodData[sid]) {
      box.innerHTML = '<div class="device-empty">正在读取设备信息…</div>';
    }
    onVisible();
  }

  function onVisible() {
    if (!sid || panel.hidden || document.hidden || meta(sid)?.lightMode) {
      cancelRefresh(); stopAutoRefresh(); return;
    }
    if (restoreScroll) {
      box.scrollTop = scrollPositions.get(sid) || 0;
      restoreScroll = false;
    }
    if (disconnected()) {
      cancelRefresh(); stopAutoRefresh();
      if (lastGoodData[sid]) showBanner();
      else if (sessionStatus === 'connecting') box.innerHTML = '<div class="device-empty">正在读取设备信息…</div>';
      else box.innerHTML = '<div class="device-empty">当前会话未连接，重新连接后可刷新设备信息。</div>';
      return;
    }
    refresh();
    if (!refreshTimer) startAutoRefresh();
  }

  document.getElementById("device-refresh").addEventListener("click", refresh);

  // 页面可见性变化时暂停/恢复刷新，避免后台无意义请求
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) {
      cancelRefresh();
      stopAutoRefresh();
    } else {
      onVisible();
    }
  });

  // 供后端 WebSocket 推送的实时数据直接渲染（无需重新 fetch）
  function renderData(pushSid, data, token = '') {
    if (!sid || pushSid !== sid || disconnected() || panel.hidden || document.hidden ||
        token !== (meta(sid)?.toolToken || '') || meta(sid)?.lightMode || !usable(data)) return;
    cancelRefresh(); // A pending older HTTP response cannot overwrite a fresh push.
    applySnapshot(data);
  }

  function drop(s) {
    clearCache(s);
    if (sid === s) {
      cancelRefresh(); stopAutoRefresh(); hideBanner();
      sid = null;
      box.innerHTML = '<div class="device-empty">暂无设备信息</div>';
    }
  }
  return { drop, refresh, cancelRefresh, setSid, setSessionStatus, onVisible, startAutoRefresh, stopAutoRefresh, renderData };
})();

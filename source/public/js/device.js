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
  const refreshButton = document.getElementById('device-refresh');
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
    if (n === 0) return "0 B";
    if (!n || n < 0) return "-";
    if (n < 1024) return n + " B";
    if (n < 1024 * 1024) return (n / 1024).toFixed(1) + " KB";
    if (n < 1024 * 1024 * 1024) return (n / 1024 / 1024).toFixed(1) + " MB";
    return (n / 1024 / 1024 / 1024).toFixed(2) + " GB";
  }
  function usage(used, total) {
    if (!Number.isFinite(used) || used < 0 || !Number.isFinite(total) || total <= 0) return null;
    return Math.min(100, used / total * 100);
  }

  // Accept numeric readings and NUT values like "9.5 %". Missing samples are
  // unknown, not empty batteries or idle CPUs.
  function percentReading(value) {
    const match = /^(\d+(?:\.\d+)?)\s*[%％]?$/.exec(String(value ?? "").trim());
    return match && Number(match[1]) <= 100 ? Number(match[1]) : null;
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

  function usageRing(width, key = "") {
    const cpu = key === "cpu-usage";
    const title = cpu ? "CPU 利用率" : "内存占用率";
    const shown = width === null ? null : Number(width.toFixed(cpu ? 1 : 0));
    const level = width >= 90 ? "crit" : width >= 75 ? "warn" : "";
    const label = shown === null ? "—" : width > 0 && width < 1 && !cpu ? "&lt;1%" :
      width < 100 && shown === 100 ? "&gt;99%" : `${!key ? Math.floor(width) : shown}%`;

    // A round linecap makes tiny allocations visible. Omit the arc for zero,
    // and draw a continuous circle at 100% so the two ends never overlap.
    const arc = width > 0 ? `<circle class="dev-arc" cx="24" cy="24" r="21.5" pathLength="100"
      ${width < 100 ? `stroke-dasharray="${width} 100"` : ""}/>` : "";
    return `<div class="dev-ring ${level}"${key ? ` data-key="${key}" title="${title}"` : ""}><svg viewBox="0 0 48 48" aria-hidden="true">
      <circle cx="24" cy="24" r="21.5"/>${arc}</svg><span class="dev-pct">${label}</span></div>`;
  }

  // Only static glyphs belong here; device strings are inserted as text.
  const icons = {
    device: '<rect x="3" y="3" width="18" height="18" rx="3"/><path d="M3 12h18M7 7.5h.1m3.4 0h.1M7 16.5h.1m3.4 0h.1M16 7.5h1m-1 9h1"/>',
    cpu: '<rect x="5" y="5" width="14" height="14" rx="2.5"/><rect x="9" y="9" width="6" height="6" rx="1"/><path d="M9 2v3m6-3v3M9 19v3m6-3v3M2 9h3m-3 6h3m14-6h3m-3 6h3"/>',
    memory: '<rect x="2" y="6" width="20" height="12" rx="2"/><path d="M6 10v3m4-3v3m4-3v3m4-3v3M6 18v2m4-2v2m4-2v2m4-2v2"/>',
    ups: '<rect x="1.5" y="5" width="18" height="14" rx="2.5"/><path d="M22.5 10v4M12 8l-4 4h5l-4 4"/>',
    storage: '<ellipse cx="12" cy="6" rx="8.2" ry="3.4"/><path d="M3.8 6v12c0 4.5 16.4 4.5 16.4 0V6M3.8 12c0 4.5 16.4 4.5 16.4 0"/>',
    disk: '<rect x="5" y="3" width="14" height="18" rx="3"/><path d="M5 14h14m-10 4h.1m3 0h.1"/>',
    upgrade: '<path d="M12 16V3m-5 5 5-5 5 5M4 15v4a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-4"/>',
  };
  function deviceIcon(key) {
    return `<svg class="dev-icon" viewBox="0 0 24 24" aria-hidden="true">${icons[key]}</svg>`;
  }
  function heading(icon, title, spec = "") {
    const badge = spec ? `<span class="dev-${icon}-spec">${escapeHtml(spec)}</span>` : "";
    return `<div class="dev-sub-title">${deviceIcon(icon)}${escapeHtml(title)}${badge}</div>`;
  }

  function capacityPair(used, total) {
    return `<strong>${escapeHtml(used)}</strong> / <span>${escapeHtml(total)}</span>`;
  }

  function renderMounts(title, mounts, icon) {
    let html = heading(icon, title);
    html += '<div class="dev-mount-list">';
    mounts.forEach((m) => {
      const percent = usage(m.used, m.total), ring = usageRing(percent);
      const remaining = percent >= 90 ? `<small class="dev-remaining">${percent>=100?'已用满':'剩余 '+fmtSize(m.total-m.used)}</small>` : '';
      const name = displayName(m.mount);
      const fs = m.fstype ? String(m.fstype).toLowerCase() : "";
      const fsTag = fs ? `<span class="fs">${escapeHtml(fs)}</span>` : "";
      html += `<div class="dev-mount">
        <div>
          <div class="mp">${escapeHtml(name)}${fsTag}</div>
          <div class="ms dev-capacity">${capacityPair(fmtSize(m.used), fmtSize(m.total))}${remaining}</div>
        </div>
        ${ring}
      </div>`;
    });
    html += '</div>';
    return html;
  }

  function render(d) {
    const cpuCores = d.cpu_cores ? `${d.cpu_cores} 核` : "";
    const cpuThreads = d.cpu_threads && d.cpu_threads !== d.cpu_cores ? `${d.cpu_threads} 线程` : "";
    const cpuSpec = [cpuCores, cpuThreads].filter(Boolean).join(" / ");
    const cpuModel = String(d.cpu_model || "").replace(/\((?:R|TM)\)/gi, "").replace(/\s+/g, " ").trim();
    const fullCpu = escapeHtml([d.cpu_model, cpuSpec].filter(Boolean).join(" ") || "—");
    const cpuUsage = percentReading(d.cpu_usage);
    const memory = usage(d.mem_used, d.mem_total);
    const used = memory === null ? "—" : fmtSize(d.mem_used);
    const total = Number.isFinite(d.mem_total) && d.mem_total > 0 ? fmtSize(d.mem_total) : "—";
    const memoryText = total === "—" ? "—" : `${used} / ${total}`;
    const uglink = d.uglink || "";
    const uglinkDisabled = d.uglink_disabled;

    // 关键修复：每个可填充字段用 data-key 唯一标识，避免按 card 索引错位
    let html = '<div class="dev-card dev-identity">' + heading("device", "基本信息");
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
          <span class="mcu-upgrade-icon" aria-hidden="true">${deviceIcon("upgrade")}</span>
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

    html += `<div class="dev-card dev-resources" role="group" aria-label="CPU 与内存">
      <div class="dev-metric">
        <div data-copy-label="处理器" data-copy-value="${fullCpu}" title="${fullCpu}">
          ${heading("cpu", "处理器", cpuSpec)}
          <div data-key="cpu"></div>
        </div>
        ${usageRing(cpuUsage, "cpu-usage")}
      </div>
      <div class="dev-metric">
        <div>
          ${heading("memory", "内存", "已用 / 总计")}
          <div class="dev-memory-sizes dev-capacity" data-copy-label="内存用量" data-copy-value="${memoryText}">${capacityPair(used, total)}</div>
        </div>
        ${usageRing(memory, "mem-usage")}
      </div>
    </div>`;

    const connected = d.ups_available !== false && d.ups_connected;
    const detected = d.ups_available !== false && !connected && d.ups_detected_not_enabled;
    const status = d.ups_available === false ? "未检测到 UPS 支持" : connected ? "已连接"
      : detected ? "检测到 UPS（未启用）" : "未连接";
    const battery = connected ? percentReading(d.ups_battery) : null;
    html += `<div class="dev-card dev-ups">
      ${heading("ups", "UPS")}
      <div class="dev-row"><span class="k">连接状态</span><span class="v ${connected ? "online" : detected ? "inactive" : ""}" data-key="ups-status">${status}</span></div>`;
    if (connected || detected) {
      html += '<div class="dev-row"><span class="k">型号</span><span class="v" data-key="ups-model"></span></div>';
    }
    const firmware = connected && String(d.ups_brand || '').trim().toUpperCase() === 'UGREEN' && d.ups_firmware;
    if (firmware) {
      html += '<div class="dev-row"><span class="k">固件版本</span><span class="v" data-key="ups-fw"></span></div>';
    }
    if (battery !== null && battery < 10) {
      html += `<div class="dev-row"><span class="k">电池电量</span><span class="v" data-key="ups-batt">${battery}%</span></div>`;
    }
    html += '</div>';

    // 存储空间（优先显示）
    const storage = (d.disk_storage_mounts || []).filter(m => !/^\/mnt\/@ugvault(?:\/|$)/.test(m.mount));
    if (storage.length) {
      html += '<div class="dev-card dev-disks">' + renderMounts("存储空间", storage, "storage") + '</div>';
    }

    // 系统盘
    if (d.disk_system_mounts && d.disk_system_mounts.length) {
      html += '<div class="dev-card dev-disks">' + renderMounts("系统盘", d.disk_system_mounts, "disk") + '</div>';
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
    set('cpu', cpuModel || '—');
    set('ups-model', d.ups_model || '-');
    if (firmware) {
      const value = content.querySelector('[data-key="ups-fw"]');
      const {version, confidence, transport, target, field, raw, reason} = firmware;
      value.textContent = version && ['reported', 'estimated'].includes(confidence)
        ? version + (confidence === 'estimated' ? '（推测）' : '') : '未知';
      value.title = [target, transport === 'nut_socket' ? 'NUT 驱动直读' : transport,
        field === 'ups.firmware' && field, raw && `outlet.id = ${raw}`, reason].filter(Boolean).join(' · ');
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
    if (el.dataset.copyLabel) return el.dataset.copyLabel;
    const row = el.closest(".dev-row");
    if (row) {
      const k = row.querySelector(".k");
      if (k) return k.textContent.trim();
    }
    if (el.closest(".dev-ring")) return "占用率";
    if (el.closest(".dev-mount")) return "挂载点";
    return "内容";
  }

  box.addEventListener("dblclick", (e) => {
    const target = e.target.closest(".dev-row .v, .dev-link, .dev-mount .mp, .dev-mount .ms, .dev-ring, [data-copy-label]");
    if (!target) return;
    e.preventDefault();
    const text = target.dataset.copyValue || target.textContent.trim();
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
    // v1.38: 面板不可见（用户切到终端/文件标签）或窗口最小化时跳过本次刷新——
    // 每次刷新在后端是一次 SSH 采集，后台空转轮询白白占用链路与 NAS 负载
    if (document.hidden || panel.hidden || meta(sid)?.lightMode) return;
    if (refreshRequest) return;
    const requestSid = sid, generation = refreshGeneration;
    const owner = meta(sid), token = owner?.toolToken || '';
    const current = () => sid === requestSid && generation === refreshGeneration &&
      owner === meta(requestSid) && token === (owner?.toolToken || '') && !owner?.stopRequested && !owner?.lightMode &&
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
      cancelRefresh();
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
    refreshButton.disabled = !!(sid && meta(sid)?.lightMode);
    if (!sid) {
      box.innerHTML = '<div class="device-empty">请先在左侧选择一个已连接的会话。</div>';
      return;
    }
    if (refreshButton.disabled) { applySnapshot({lightMode:true}); return; }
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
    if (meta(sid)?.lightMode) {
      applySnapshot({lightMode:true});
      return;
    }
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

  refreshButton.addEventListener('click', refresh);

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

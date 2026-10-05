// 工具面板：自动打快照（LVM）
// 每个会话（sid）独立持有自己的工具视图与进度，互不干扰；切换会话时保留之前的状态。
const Tool = (() => {
  const body = document.getElementById("tool-body");

  // sid -> {
  //   html: 最近一次渲染的 innerHTML（用于切回时恢复），
  //   lvmCache: 最近一次探测结果，
  //   result: 最近一次操作结果（创建/删除/还原）
  // }
  const stateBySid = new Map();

  function sid() {
    return window.__currentSid || "";
  }

  function ensureState(s) {
    if (!stateBySid.has(s)) {
      stateBySid.set(s, {
        html: '<div class="tool-empty">点击「探测 LVM」获取远端卷组 / 逻辑卷信息，再选择目标创建快照。</div>',
        lvmCache: null,
        result: null,
      });
    }
    return stateBySid.get(s);
  }

  // 切换会话时调用：恢复该会话之前保留的工具视图（不销毁、不清理）
  function show(s) {
    const st = ensureState(s);
    body.innerHTML = st.html;
    rebind(); // 恢复 DOM 后重新绑定事件
  }

  // 会话被停止/移除时清理（可选，避免内存无限增长）
  function drop(s) {
    stateBySid.delete(s);
  }

  function escapeHtml(s) {
    return (s || "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  }

  function logLine(msg, cls) {
    const div = document.createElement("div");
    div.className = "tool-line" + (cls ? " " + cls : "");
    div.textContent = msg;
    body.appendChild(div);
    body.scrollTop = body.scrollHeight;
  }

  function clearLog() {
    body.innerHTML = "";
  }

  // 渲染后把当前 html 与结果缓存进当前 sid 的状态
  function persist() {
    const st = ensureState(sid());
    st.html = body.innerHTML;
  }

  async function detect() {
    const s = sid();
    if (!s) {
      clearLog();
      logLine("请先在左侧选择一个已连接的会话。", "err");
      persist();
      return;
    }
    clearLog();
    logLine("正在探测远端 LVM 拓扑（vgs / lvs / losetup）…", "info");
    persist();
    try {
      const r = await fetch("/api/lvm/info?sid=" + encodeURIComponent(s));
      const j = await r.json();
      if (!j.ok) throw new Error(j.message || "探测失败");
      const st = ensureState(s);
      st.lvmCache = j.data || {};
      renderForm(st.lvmCache);
      logLine("探测完成。", "ok");
    } catch (e) {
      logLine("探测失败：" + e.message, "err");
    }
    persist();
  }

  function renderForm(d) {
    if (!d.ok) {
      clearLog();
      logLine("探测失败：" + (d.msg || "未知错误"), "err");
      return;
    }
    const vgs = (d.vgs || []).filter((v) => (v.lvs || []).length > 0);
    const snaps = d.snaps || [];
    const freeLoops = d.free_loops || [];
    const overlayFree = d.overlay_free || "未知";

    let vgOpts = '<option value="">— 选择卷组 —</option>';
    vgs.forEach((v) => {
      vgOpts += `<option value="${escapeHtml(v.name)}">${escapeHtml(v.name)}（空闲 ${escapeHtml(v.free)}）</option>`;
    });

    const snapRows = renderSnapList(snaps);

    // 联动：选 VG 后填充 LV
    const html = `
      <div class="tool-form">
        <div class="tool-row">
          <label>卷组 (VG)</label>
          <select id="snap-vg">${vgOpts}</select>
        </div>
        <div class="tool-row">
          <label>逻辑卷 (LV)</label>
          <select id="snap-lv"><option value="">— 先选择卷组 —</option></select>
        </div>
        <div class="tool-row">
          <label>快照大小</label>
          <input type="text" id="snap-size" value="9G" placeholder="如 9G（须小于 VG 空闲空间）" />
        </div>
        <div class="tool-row">
          <label>镜像路径</label>
          <input type="text" id="snap-img" value="/overlay/snap.img" />
        </div>
        <div class="tool-info">
          可用 loop：${freeLoops.length ? freeLoops.map(escapeHtml).join("、") : "无（将自动探测）"}<br/>
          /overlay 剩余：${escapeHtml(overlayFree)}
        </div>
        <div class="tool-actions">
          <button class="btn btn-sm btn-primary" id="snap-create">📸 创建快照</button>
        </div>
      </div>
      <div class="tool-result" id="snap-result"></div>
      <div class="tool-snaps">
        <div class="tool-snaps-title">已有快照（${snaps.length}）</div>
        ${snapRows}
      </div>
    `;
    body.innerHTML = html;

    body.dataset.vgs = JSON.stringify(vgs);
    rebind(); // 重新绑定创建按钮、快照操作按钮、VG 联动
  }

  function bindVgChange() {
    const vgSel = document.getElementById("snap-vg");
    const lvSel = document.getElementById("snap-lv");
    if (!vgSel || !lvSel || vgSel.dataset.bound) return;
    vgSel.dataset.bound = "1";
    let vgs = [];
    try {
      vgs = JSON.parse(body.dataset.vgs || "[]");
    } catch (e) {
      vgs = [];
    }
    vgSel.addEventListener("change", () => {
      const v = vgs.find((x) => x.name === vgSel.value);
      lvSel.innerHTML = '<option value="">— 选择逻辑卷 —</option>';
      if (v) {
        v.lvs.forEach((l) => {
          const o = document.createElement("option");
          o.value = l.name;
          o.textContent = `${l.name}（${l.size}）`;
          lvSel.appendChild(o);
        });
      }
    });
  }

  function renderSnapList(snaps) {
    if (!snaps.length) {
      return '<div class="tool-empty">暂无快照。选择 VG/LV 并点击「创建快照」可生成新快照。</div>';
    }
    let html = '<table class="tool-snap-table"><thead><tr><th>卷组</th><th>快照名</th><th>源 LV</th><th>大小</th><th>操作</th></tr></thead><tbody>';
    snaps.forEach((s) => {
      const mounted = s.origin_mounted;
      const mountBadge = mounted
        ? '<span class="tool-badge warn" title="源 LV 已挂载，还原前需先卸载">已挂载</span>'
        : '';
      const restoreBtn = mounted
        ? `<button class="btn btn-sm btn-warn" disabled title="源 LV 处于挂载状态，请先解除挂载再还原">⏪ 还原</button>`
        : `<button class="btn btn-sm btn-warn" data-action="snap-restore" data-vg="${escapeHtml(s.vg)}" data-snap="${escapeHtml(s.name)}">⏪ 还原</button>`;
      html += `<tr>
        <td>${escapeHtml(s.vg)}</td>
        <td>${escapeHtml(s.name)}${mountBadge}</td>
        <td>${escapeHtml(s.origin || "—")}</td>
        <td>${escapeHtml(s.size)}</td>
        <td>
          ${restoreBtn}
          <button class="btn btn-sm" data-action="snap-delete" data-vg="${escapeHtml(s.vg)}" data-snap="${escapeHtml(s.name)}">🗑 删除</button>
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
    const cls = obj.ok ? (obj.delayed_merge ? "warn" : "ok") : "err";
    el.innerHTML = `<div class="result-msg ${cls}">${escapeHtml(obj.msg || "")}</div>`
      + (steps ? `<div class="result-steps">${steps}</div>` : "");
  }

  async function createSnapshot() {
    const vg = document.getElementById("snap-vg").value;
    const lv = document.getElementById("snap-lv").value;
    const size = document.getElementById("snap-size").value.trim();
    const img = document.getElementById("snap-img").value.trim();
    if (!vg || !lv || !size) {
      showResult({ ok: false, msg: "请完整选择 VG / LV 并填写快照大小" });
      persist();
      return;
    }
    showResult({ ok: true, msg: "正在创建快照…" });
    persist();
    try {
      const r = await fetch("/api/snapshot/create?sid=" + encodeURIComponent(sid())
        + "&vg=" + encodeURIComponent(vg) + "&lv=" + encodeURIComponent(lv)
        + "&size=" + encodeURIComponent(size) + "&img=" + encodeURIComponent(img),
        { method: "POST" });
      const j = await r.json();
      if (!j.ok) throw new Error(j.message || "失败");
      showResult(Object.assign({ ok: true }, j.data));
      // 若后端自动重命名了镜像文件，把实际路径回填到输入框，
      // 方便用户看到真实路径；后续删除/还原会自动从 VG 定位 loop，不依赖此值。
      if (j.data && j.data.img_path) {
        const imgInput = document.getElementById("snap-img");
        if (imgInput) imgInput.value = j.data.img_path;
      }
      persist();
      // 创建成功后自动刷新快照列表
      await detect();
      logLine("快照创建成功，已刷新列表。", "ok");
      persist();
      return;
    } catch (e) {
      showResult({ ok: false, msg: e.message });
    }
    persist();
  }

  async function deleteSnapshot(vg, snapName) {
    const img = getInputValue("snap-img", "/overlay/snap.img");
    showResult({ ok: true, msg: `正在删除快照 ${vg}/${snapName}…` });
    persist();
    try {
      const r = await fetch("/api/snapshot/delete?sid=" + encodeURIComponent(sid())
        + "&vg=" + encodeURIComponent(vg) + "&snap=" + encodeURIComponent(snapName)
        + "&img=" + encodeURIComponent(img), { method: "POST" });
      const j = await r.json();
      if (!j.ok) throw new Error(j.message || "失败");
      showResult(Object.assign({ ok: true }, j.data));
      persist();
      await detect();
      logLine("快照已删除，列表已刷新。", "ok");
      persist();
      return;
    } catch (e) {
      showResult({ ok: false, msg: e.message });
    }
    persist();
  }

  async function restoreSnapshot(vg, snapName) {
    const img = getInputValue("snap-img", "/overlay/snap.img");
    showResult({ ok: true, msg: `正在还原快照 ${vg}/${snapName}（lvconvert --merge）…` });
    persist();
    try {
      const r = await fetch("/api/snapshot/restore?sid=" + encodeURIComponent(sid())
        + "&vg=" + encodeURIComponent(vg) + "&snap=" + encodeURIComponent(snapName)
        + "&img=" + encodeURIComponent(img), { method: "POST" });
      const j = await r.json();
      if (!j.ok) throw new Error(j.message || "失败");
      showResult(Object.assign({ ok: true }, j.data));
      persist();
      // 后端检测到源 LV 已挂载，要求先卸载
      if (j.data && j.data.needs_unmount) {
        logLine("⚠️ 源 LV 已挂载，请先在 NAS 端解除挂载再还原。", "err");
        return;
      }
      if (j.data && j.data.delayed_merge) {
        logLine("快照已排队合并，loop/PV/img 需重启或重新激活 LV 后再清理。", "warn");
      } else {
        await detect();
        logLine("快照已还原并清理完成，列表已刷新。", "ok");
      }
      persist();
      return;
    } catch (e) {
      showResult({ ok: false, msg: e.message });
    }
    persist();
  }

  function getInputValue(id, fallback) {
    const el = document.getElementById(id);
    return el ? el.value.trim() : fallback;
  }

  // 恢复 innerHTML 后，重新绑定按钮事件（表单回填时不会触发 change，但按钮需可点）
  function rebind() {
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
  }

  return { detect, renderForm, show, drop };
})();

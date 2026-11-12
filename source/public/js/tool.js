// 工具面板：模块化入口（v1.54）
//   模块 1：自动打快照（LVM）  —— 原有功能，逻辑不变
//   模块 2：bcache 缓存卸载   —— 新增（备份 DB → 完整官方卸载序列 → 删 DB 条目）
//   模块 3：BTRFS 平衡（v1.79）—— 扫描 /volume* btrfs 卷 → fi us 解析 →
//          自定义/渐进 dusage 平衡（nohup 后台 + 每 5 分钟状态轮询）+ Metadata 可选
// 每个会话（sid）独立持有自己的模块选择与各模块视图状态，互不干扰。
const Tool = (() => {
  const body = document.getElementById("tool-body");
  const headTitle = document.getElementById("tool-title");
  const headDetect = document.getElementById("tool-detect");
  const headBack = document.getElementById("tool-back");

  const SNAP_EMPTY = '<div class="tool-empty">点击「探测 LVM」获取远端卷组 / 逻辑卷信息，再选择目标创建快照。</div>';
  const BCACHE_EMPTY = '<div class="tool-empty">点击「探测 bcache」读取远端 bcache 缓存拓扑与数据库条目。</div>';
  const BTRFS_EMPTY = '<div class="tool-empty">点击「扫描存储卷」列出 /volume* 下的 BTRFS 存储卷，点选卡片后平衡。</div>';
  const VOLSCAN_EMPTY = '<div class="tool-empty">填写挂载点（默认 /volume1）后点击「扫描占用」，列出占用该卷的服务并可停用/启动。</div>';
  const TERMSNAP_EMPTY = '<div class="ts-wrap"><div class="ts-side" id="ts-side"><div class="ts-loading">正在加载快照列表…</div></div><div class="ts-main"><div class="ts-bar"><input id="ts-q" placeholder="搜索当前回放（回车）…"><button class="btn btn-sm" id="ts-jump">跳到匹配</button><button class="btn btn-sm" id="ts-next">下一处</button><button class="btn btn-sm btn-primary" id="ts-export">导出 txt</button><button class="btn btn-sm" id="ts-clean">立即清理</button><label class="ts-ck"><input type="checkbox" id="ts-en" checked />记录中</label><span id="ts-stat" class="ts-stat"></span></div><div class="ts-term" id="ts-term"></div><div class="ts-status"><span>回放模式 · 只读</span><span id="ts-meta"></span><span style="flex:1"></span><span id="ts-count"></span></div></div></div>';

  // sid -> {
  //   module: null | "snapshot" | "bcache" | "btrfs"  当前所在模块（null = 模块入口列表）
  //   snap:   { html, lvmCache }             快照模块状态
  //   bcache: { html, infoCache }            bcache 模块状态
  //   btrfs:  { html, volCache, infoCache, lastResult, prog }  BTRFS 模块状态
  // }
  const stateBySid = new Map();

  function sid() {
    return window.__currentSid || "";
  }

  function ensureState(s) {
      if (!stateBySid.has(s)) {
      stateBySid.set(s, {
        module: null,
        snap: { html: SNAP_EMPTY, lvmCache: null },
        bcache: { html: BCACHE_EMPTY, infoCache: null },
        btrfs: { html: BTRFS_EMPTY, volCache: null, infoCache: null, lastResult: null, prog: null, overviewCache: null, sel: null, dusageVal: 10 },
        volscan: { html: VOLSCAN_EMPTY, cache: null },
        termsnap: { html: TERMSNAP_EMPTY, list: null },
      });
    }
    return stateBySid.get(s);
  }

  function slotOf(st) {
    if (st.module === "bcache") return st.bcache;
    if (st.module === "btrfs") return st.btrfs;
    if (st.module === "volscan") return st.volscan;
    if (st.module === "termsnap") return st.termsnap;
    return st.snap;
  }

  // 切换会话时调用：恢复该会话之前保留的模块与视图（不销毁、不清理）
  function show(s) {
    const st = ensureState(s);
    renderCurrent(s);
  }

  function renderCurrent(s) {
    const st = ensureState(s);
    if (!st.module) {
      renderModuleList(s);
    } else {
      body.innerHTML = slotOf(st).html;
      rebind(); // 恢复 DOM 后重新绑定事件
    }
    updateHead(s);
  }

  // 会话被停止/移除时清理（可选，避免内存无限增长）
  function drop(s) {
    btrfsStopPoller(s); // v1.79：同时清理 BTRFS balance 轮询器
    btrfsStopOverviewPoller(s); // v1.81：清理总览轮询器
    tsDispose(); // v2.22：会话移除时释放回放 xterm
    stateBySid.delete(s);
  }

  function escapeHtml(s) {
    return (s || "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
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
    div.style.cssText = "margin:0 0 10px;padding:8px 12px;border:1px solid #b45309;" +
      "background:rgba(180,83,9,.16);color:#fbbf24;border-radius:8px;" +
      "font-size:12.5px;line-height:1.5;";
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
    const s = sid();
    if (!s) return;
    const st = ensureState(s);
    if (st.module === "termsnap") return; // v2.22: 含 xterm 实例的 DOM 不可持久化，切回时全量重建
    if (st.module) slotOf(st).html = body.innerHTML.replace(/ data-bound="1"/g, "");
  }

  function updateHead(s) {
    const st = ensureState(s);
    if (headTitle) {
      headTitle.textContent = !st.module ? "工具"
        : st.module === "snapshot" ? "工具 — 自动打快照（LVM）"
        : st.module === "btrfs" ? "工具 — BTRFS Balance"
        : st.module === "volscan" ? "工具 — 卷占用扫描"
        : "工具 — bcache 缓存卸载";
    }
    if (headDetect) {
      headDetect.style.display = st.module ? "" : "none";
      headDetect.textContent = st.module === "bcache" ? "🔍 探测 bcache"
        : st.module === "btrfs" ? "🔍 扫描存储卷"
        : st.module === "volscan" ? "🔍 扫描卷占用" : "🔍 探测 LVM";
    }
    if (headBack) headBack.style.display = st.module ? "" : "none";
  }

  // ---------- 模块入口列表 ----------
  function renderModuleList(s) {
    const st = ensureState(s);
    st.module = null;
    tsDispose(); // v2.22：回列表页释放回放 xterm
    body.innerHTML = `
      <div class="tool-modules">
        <div class="tool-module-card" data-module="snapshot">
          <div class="tm-icon">📸</div>
          <div class="tm-info">
            <div class="tm-name">自动打快照（LVM）</div>
            <div class="tm-desc">为目标逻辑卷创建快照镜像，支持还原与删除，操作可回滚</div>
          </div>
          <div class="tm-arrow">›</div>
        </div>
        <div class="tool-module-card" data-module="bcache">
          <div class="tm-icon">🧹</div>
          <div class="tm-info">
            <div class="tm-name">bcache 缓存卸载</div>
            <div class="tm-desc">完整卸载 SSD bcache 缓存（自动备份存储数据库，含删除缓存 LV 与数据库条目）</div>
          </div>
          <div class="tm-arrow">›</div>
        </div>
        <div class="tool-module-card" data-module="btrfs">
          <div class="tm-icon">⚖️</div>
          <div class="tm-info">
            <div class="tm-name">BTRFS Balance</div>
            <div class="tm-desc">回收 Data/Metadata 分配虚高容量，后台运行可关闭客户端</div>
          </div>
          <div class="tm-arrow">›</div>
        </div>
        <div class="tool-module-card" data-module="termsnap">
          <div class="tm-icon">⏺️</div>
          <div class="tm-info">
            <div class="tm-name">终端快照</div>
            <div class="tm-desc">终端输出全程记录（含 dmesg 长输出），按主机/时段回看，支持搜索与导出</div>
          </div>
          <div class="tm-arrow">›</div>
        </div>
        <div class="tool-module-card" data-module="volscan">
          <div class="tm-icon">🔎</div>
          <div class="tm-info">
            <div class="tm-name">卷占用扫描</div>
            <div class="tm-desc">扫描占用卷的服务（fuser + /proc），可停用/启动，便于生产环境 umount</div>
          </div>
          <div class="tm-arrow">›</div>
        </div>
      </div>`;
    updateHead(s);
    body.querySelectorAll(".tool-module-card").forEach((card) => {
      if (card.dataset.bound) return;
      card.dataset.bound = "1";
      card.addEventListener("click", () => {
        const st2 = ensureState(sid());
        st2.module = card.dataset.module;
        renderCurrent(sid());
        persist();
      });
    });
  }

  // ---------- 统一探测入口（头部按钮） ----------
  async function detect() {
    const st = ensureState(sid());
    if (st.module === "bcache") return bcacheDetect();
    if (st.module === "btrfs") return btrfsDetect();
    if (st.module === "volscan") return volscanDetect();
    return snapshotDetect();
  }

  // =====================================================================
  // 模块 1：自动打快照（LVM）—— 原有逻辑，原样保留
  // =====================================================================
  async function snapshotDetect() {
    const s = sid();
    if (!s) {
      clearLog();
      logLine("请先在左侧选择一个已连接的会话。", "err");
      persist();
      return;
    }
    clearLog();
    clearBanner(); // v1.74：新一轮探测开始，先撤掉旧提示
    logLine("正在探测远端 LVM 拓扑（vgs / lvs / losetup）…", "info");
    persist();
    try {
      const r = await fetch("/api/lvm/info?sid=" + encodeURIComponent(s));
      const j = await r.json();
      if (!j.ok) throw new Error(j.message || "探测失败");
      const st = ensureState(s);
      st.snap.lvmCache = j.data || {};
      renderForm(st.snap.lvmCache);
      logLine("探测完成。", "ok");
    } catch (e) {
      // v1.74：失败时若有上次成功数据，恢复数据视图 + 置顶断连提示，
      // 失败原因写入结果区——不再让旧 PV/VG/LV 信息被失败日志冲掉
      const st = ensureState(s);
      if (st.snap.lvmCache) {
        renderForm(st.snap.lvmCache);
        showResult({ ok: false, msg: "探测失败：" + e.message });
        setBanner("⚠ 连接异常：以下为最后一次数据，请重新连接会话");
      } else {
        setBanner("⚠ 连接异常：无法获取数据，请重新连接会话");
        logLine("探测失败：" + e.message, "err");
      }
    }
    persist();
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
        <div class="tool-hint warn" id="snap-vg-hint" style="display:none">请先选择VG卷组。</div>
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
          <button class="btn btn-sm btn-primary" id="snap-create" disabled>📸 创建快照</button>
        </div>
        <div class="tool-hint warn" id="snap-cache-hint" style="display:none">当前 LV 已启用缓存，请先卸载缓存后再创建快照。</div>
        <div class="tool-hint warn" id="snap-exist-hint" style="display:none">当前 LV 已存在快照，同一逻辑卷不可重复创建（如需重建请先删除旧快照）。</div>
      </div>
      <div class="tool-result" id="snap-result"></div>
      <div class="tool-snaps">
        <div class="tool-snaps-title">已有快照（${snaps.length}）</div>
        ${snapRows}
      </div>
      <div class="tool-log-wrap"><div class="tool-log-title">日志</div><div class="tool-log-box" id="tool-log"></div></div>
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

    body.dataset.vgs = JSON.stringify(vgs);
    body.dataset.snaps = JSON.stringify(snaps);  // v1.50: LV 是否已有快照的判定数据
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
    const createBtn = document.getElementById("snap-create");
    const cacheHint = document.getElementById("snap-cache-hint");
    // v1.50: 已有快照的源 LV 集合（vg/origin），用于置灰不可选
    let snapOrigins = new Set();
    try {
      snapOrigins = new Set((JSON.parse(body.dataset.snaps || "[]"))
        .map((s) => (s.vg || "") + "/" + (s.origin || ""))
        .filter((x) => !x.endsWith("/")));
    } catch (e) { snapOrigins = new Set(); }

    function updateCreateState() {
      const selected = lvSel.selectedOptions[0];
      const hasCache = selected && selected.dataset.cache === "1";
      const hasSnap = selected && selected.dataset.hassnap === "1";
      if (createBtn) createBtn.disabled = !lvSel.value || hasCache || hasSnap;
      if (cacheHint) cacheHint.style.display = hasCache ? "block" : "none";
      const existHint = document.getElementById("snap-exist-hint");
      if (existHint) existHint.style.display = hasSnap ? "block" : "none";
    }

    vgSel.addEventListener("change", () => {
      // v2.14: 选了 VG 后撤掉「请先选择VG卷组」提示
      const vgHint = document.getElementById("snap-vg-hint");
      if (vgHint) vgHint.style.display = "none";
      const v = vgs.find((x) => x.name === vgSel.value);
      lvSel.innerHTML = '<option value="">— 选择逻辑卷 —</option>';
      if (v) {
        v.lvs.forEach((l) => {
          const o = document.createElement("option");
          o.value = l.name;
          const cache = isCacheRelated(l.name, l.origin);
          const hasSnap = snapOrigins.has(vgSel.value + "/" + l.name);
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

    // v2.14: 未选 VG 直接点 LV 下拉 → LV 下方常驻黄色提示（不刷日志）；
    // 选择 VG 或重新探测 LVM（面板重绘）后提示消失
    lvSel.addEventListener("mousedown", () => {
      if (!vgSel.value) {
        const hint = document.getElementById("snap-vg-hint");
        if (hint) hint.style.display = "block";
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
        <td class="tool-snap-actions">
          <div class="tool-actions-col">
            ${restoreBtn}
            <button class="btn btn-sm" data-action="snap-delete" data-vg="${escapeHtml(s.vg)}" data-snap="${escapeHtml(s.name)}">🗑 删除</button>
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
      await snapshotDetect();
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
      await snapshotDetect();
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
      // v2.09：后端 json_ok 全字段透传，data.ok===false 是真实失败（含详细 msg），
      // 绝不能走 else 兜底报"完成"（v2.08 现场假完成根因）
      if (j.data && j.data.ok === false) {
        throw new Error(j.data.msg || "快照还原失败（后端未返回详细信息）");
      }
      showResult(Object.assign({ ok: true }, j.data));
      persist();
      // 后端检测到源 LV 已挂载，要求先卸载
      if (j.data && j.data.needs_unmount) {
        logLine("⚠️ 源 LV 已挂载，请先在 NAS 端解除挂载再还原。", "err");
        return;
      }
      if (j.data && j.data.delayed_merge) {
        logLine("快照已排队合并，loop/PV/img 需重启或重新激活 LV 后再清理。", "warn");
      } else if (j.data && j.data.merging) {
        // v1.94：内核后台合并已启动 → 轮询进度直到完全还原并清理完成
        logLine("合并已在内核后台启动，正在监视进度（大快照可能耗时较长）…", "warn");
        await pollRestoreProgress();
      } else {
        await snapshotDetect();
        logLine("快照已还原并清理完成，列表已刷新。", "ok");
      }
      persist();
      return;
    } catch (e) {
      showResult({ ok: false, msg: e.message });
    }
    persist();
  }

  // v1.94：快照还原后台合并进度轮询（2s 一次，直到 done/error）
  async function pollRestoreProgress() {
    for (;;) {
      await new Promise((res) => setTimeout(res, 2000));
      let d;
      try {
        const r = await fetch("/api/snapshot/restore/progress?sid=" + encodeURIComponent(sid()));
        const j = await r.json();
        d = j.data || {};
      } catch (e) {
        showResult({ ok: false, msg: "进度查询失败：" + (e.message || e) });
        persist();
        return;
      }
      if (d.status === "merging") {
        const pct = (d.percent == null) ? "…" : d.percent + "%";
        showResult({
          ok: true, merging: true,
          msg: `内核合并中 ${pct}（剩余 ${d.remaining == null ? "?" : d.remaining} / ${d.total == null ? "?" : d.total} 扇区），完成后自动清理 loop/PV/img`,
        });
        persist();
        continue;
      }
      if (d.status === "cleaning") {
        showResult({ ok: true, merging: true, msg: "内核合并完成，正在清理 loop/PV/img…" });
        persist();
        continue;
      }
      if (d.status === "done") {
        showResult({ ok: true, steps: d.steps, msg: d.msg || "快照已还原并清理完成" });
        persist();
        await snapshotDetect();
        logLine("快照已完全还原并清理完成，列表已刷新。", "ok");
        persist();
        return;
      }
      if (d.status === "error") {
        showResult({ ok: false, steps: d.steps, msg: d.msg || "还原后台任务出错" });
        persist();
        logLine("⚠️ 快照还原后台任务出错，详见结果区。", "err");
        return;
      }
      return; // status none：无任务
    }
  }

  // =====================================================================
  // 模块 4：卷占用扫描（v1.95）—— fuser + /proc 归并到服务/容器/会话，可停启
  // =====================================================================
  async function volscanDetect() {
    const s = sid();
    if (!s) {
      logLine("请先在左侧选择一个已连接的会话。", "err");
      persist();
      return;
    }
    const mount = getInputValue("volscan-mount", "/volume1") || "/volume1";
    showVolResult(`<div class="result-msg ok">正在扫描 ${escapeHtml(mount)} 的占用进程（fuser + /proc）…</div>`);
    persist();
    try {
      const r = await fetch("/api/volume/occupants?sid=" + encodeURIComponent(s)
        + "&mount=" + encodeURIComponent(mount));
      const j = await r.json();
      if (!j.ok) throw new Error(j.message || "扫描失败");
      const st = ensureState(s);
      st.volscan.cache = j.data;
      renderVolScan(j.data);
      logLine(j.data.total ? `扫描完成：${j.data.total} 个占用进程。` : "扫描完成：无占用进程，可直接 umount。", "ok");
    } catch (e) {
      showVolResult(`<div class="result-msg err">扫描失败：${escapeHtml(e.message || e)}</div>`);
      logLine("扫描失败：" + (e.message || e), "err");
    }
    persist();
  }

  function renderVolScan(d) {
    const st = ensureState(sid());
    const mount = d.mount || "/volume1";
    // v2.03：原生 datalist 样式与 UI 不匹配，改为与 VG/LV 一致的下拉列表
    const mountOpts = (d.mounts || []).map((m) =>
      `<option value="${escapeHtml(m)}"${m === mount ? " selected" : ""}>${escapeHtml(m)}</option>`).join("");
    // v1.99：紧凑布局——只列服务名（chip），去掉每行进程数与单独启停按钮；
    // Docker 容器区整体移除（停 docker_serv 即带下容器，用户定）
    // v2.00：日志式可滑动列表框，一行一个服务
    let rows = "";
    const svcs = (d.services || []).map((x) => x.unit);
    const sess = (d.sessions || []).map((x) => x.unit);
    let listLines = "";
    if (svcs.length) {
      listLines += `<div class="volscan-sec">systemd 服务（${svcs.length}）</div>`;
      svcs.forEach((u) => { listLines += `<div>• ${escapeHtml(u)}</div>`; });
    }
    if (sess.length) {
      listLines += `<div class="volscan-sec">用户会话（${sess.length}）</div>`;
      sess.forEach((u) => { listLines += `<div>• ${escapeHtml(u)}</div>`; });
    }
    if ((d.loose || []).length) {
      listLines += `<div class="volscan-sec">其他进程（仅展示，${d.loose.length}）</div>`;
      d.loose.slice(0, 20).forEach((p) => { listLines += `<div>• ${escapeHtml(p.comm || "?")}（pid ${p.pid}）</div>`; });
    }
    rows = listLines ? `<div class="volscan-list-box">${listLines}</div>` : "";
    // v2.09：NFS 导出占用提示（nfsd 内核持有，lsof/fuser 不可见）+ 同存储空间挂载点聚合
    let extraMsgs = "";
    const nfs = d.nfs || { exports: [], active: false };
    if ((nfs.exports || []).length) {
      extraMsgs += `<div class="result-msg warn">⚠️ NFS 导出占用（nfsd 内核持有，lsof/fuser 看不见）：${escapeHtml(nfs.exports.join("、"))}` +
        `（nfsd ${nfs.active ? "运行中" : "未运行，但内核导出仍生效"}）。一键停用将先执行 exportfs -ua 撤销导出。</div>`;
    }
    const sdm = d.same_device_mounts || [];
    if (sdm.length) {
      extraMsgs += `<div class="result-msg warn">📁 同存储空间挂载点：${sdm.map((x) => escapeHtml(x.mount)).join("、")}（同 device ${escapeHtml((sdm[0] || {}).device || "?")}）。` +
        `停服务扫描已按设备覆盖这些挂载点，无需单独再清一次。</div>`;
    }
    const summary = d.total
      ? `<div class="result-msg warn">共 ${d.total} 个进程占用 ${escapeHtml(mount)}。一键停用服务与会话后即可 umount（Docker 容器不在此列）。</div>`
      : `<div class="result-msg ok">当前无任何进程占用 ${escapeHtml(mount)}，可直接 umount。</div>`;
    const stoppedN = (st.volscan.stopped || []).length;
    const startBtn = stoppedN
      ? `<button class="btn btn-sm" id="volscan-startlast">▶ 一键启动上次停用（${stoppedN}）</button>` : "";
    body.innerHTML = `
      <div class="tool-form">
        <div class="tool-row">
          <label>挂载点</label>
          <select id="volscan-mount">${mountOpts}</select>
        </div>
        <div class="tool-actions">
          <button class="btn btn-sm btn-primary" id="volscan-scan">🔎 扫描占用</button>
          <button class="btn btn-sm" id="volscan-stopall">⛔ 一键停用所有应用</button>
          ${startBtn}
        </div>
        <div class="tool-info">停用 → umount → 一键启动恢复。storage_serv / ssh* / systemd-* 基础服务已排除；Docker 容器不处理。</div>
      </div>
      <div class="tool-result" id="volscan-result">${extraMsgs}${summary}${rows}</div>
      <div class="tool-log-wrap"><div class="tool-log-title">日志</div><div class="tool-log-box" id="tool-log"></div></div>`;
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
    bind("volscan-scan", () => volscanDetect());
    bind("volscan-stopall", () => requestStopAll());
    bind("volscan-stopall-go", () => executeStopAll());
    bind("volscan-stopall-cancel", () => volscanDetect());
    bind("volscan-startlast", () => startLastStopped());
  }

  function showVolResult(html) {
    const el = document.getElementById("volscan-result");
    if (el) el.innerHTML = html;
  }

  // v1.98：一键停用所有应用——systemd 服务 + 用户会话 scope（Docker 容器不处理，
  // storage_serv/ssh*/systemd-* 基础服务排除），先展示确认清单再逐一执行
  function buildStopAllList(d) {
    const PROTECTED = (u) => u === "storage_serv.service" || u.startsWith("ssh") || u.startsWith("systemd-");
    const list = [];
    // v2.09：NFS 导出占用（nfsd 内核持有）排最前，stop = exportfs -ua 撤销导出
    const nfs = d.nfs || { exports: [], active: false };
    if ((nfs.exports || []).length) {
      list.push({ unit: "nfs:exports", kind: "NFS", label: "撤销 NFS 导出（exportfs -ua）", count: nfs.exports.length });
    }
    (d.services || []).forEach((x) => {
      if (!PROTECTED(x.unit)) list.push({ unit: x.unit, kind: "服务", label: x.unit, count: x.count });
    });
    (d.sessions || []).forEach((x) => {
      list.push({ unit: x.unit, kind: "会话", label: x.unit + "（" + ((x.comm || []).join(", ") || "应用进程") + "）", count: x.count });
    });
    return list;
  }
  // v2.01：确认条插在结果区顶部（占用清单已在下方日志框中，不再重复枚举）
  function requestStopAll() {
    const st = ensureState(sid());
    const list = buildStopAllList(st.volscan.cache || {});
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
    st.volscan.pending = list;
    const banner = document.createElement("div");
    banner.id = "volscan-stopall-banner";
    banner.className = "result-msg warn";
    banner.innerHTML = `一键停用将按上方清单顺序停止 ${list.length} 项（Docker 容器不处理；storage_serv / ssh* / systemd-* 基础服务已排除）。` +
      ` <button class="btn btn-sm btn-primary" id="volscan-stopall-go">✅ 确认停用（${list.length} 项）</button>` +
      ` <button class="btn btn-sm" id="volscan-stopall-cancel">取消</button>`;
    el.insertBefore(banner, el.firstChild);
    persist();
    bindVolScanButtons();
  }
  function setStopAllBanner(html) {
    const b = document.getElementById("volscan-stopall-banner");
    if (b) b.innerHTML = html;
    persist();
  }
  async function executeStopAll() {
    const st = ensureState(sid());
    const list = st.volscan.pending || [];
    let okN = 0;
    const fail = [];
    st.volscan.stopped = st.volscan.stopped || [];
    for (let i = 0; i < list.length; i++) {
      const x = list[i];
      setStopAllBanner(`⏳ 正在停用 ${i + 1}/${list.length}：${escapeHtml(x.label)} …`);
      try {
        const r = await fetch("/api/volume/service?sid=" + encodeURIComponent(sid())
          + "&unit=" + encodeURIComponent(x.unit) + "&action=stop", { method: "POST" });
        const j = await r.json();
        if (j.ok) {
          okN++;
          // v2.09：NFS 项（exportfs -ua）也记录进 stopped，供一键启动恢复（exportfs -ra）
          if (x.kind === "服务" || x.kind === "NFS") st.volscan.stopped.push({ unit: x.unit, kind: x.kind });
        } else {
          fail.push(x.label + "：" + (j.message || "失败"));
        }
      } catch (e) {
        fail.push(x.label + "：" + (e.message || e));
      }
    }
    setStopAllBanner(`${fail.length ? "⚠️" : "✅"} 停用完成：成功 ${okN} / ${list.length}。` +
      (fail.length ? "失败项：" + escapeHtml(fail.join("；")) : "") +
      (st.volscan.stopped.length ? " 服务类停用项可「一键启动上次停用」恢复。" : ""));
    await volscanDetect();
  }
  // v1.99：一键启动上次停用的服务（会话 scope 瞬态不参与，应用重启自动恢复）
  // v2.09：NFS 导出（exportfs -ra 重导出）一并恢复
  async function startLastStopped() {
    const st = ensureState(sid());
    const list = (st.volscan.stopped || []).filter((x) => x.kind === "服务" || x.kind === "NFS");
    if (!list.length) return;
    let okN = 0;
    const remain = [];
    for (let i = 0; i < list.length; i++) {
      const x = list[i];
      showVolResult(`<div class="result-msg ok">正在启动 ${i + 1}/${list.length}：${escapeHtml(x.unit)} …</div>`);
      persist();
      try {
        const r = await fetch("/api/volume/service?sid=" + encodeURIComponent(sid())
          + "&unit=" + encodeURIComponent(x.unit) + "&action=start", { method: "POST" });
        const j = await r.json();
        if (j.ok) okN++; else remain.push(x);
      } catch (e) {
        remain.push(x);
      }
    }
    st.volscan.stopped = remain;
    showVolResult(`<div class="result-msg ${remain.length ? "warn" : "ok"}">启动完成：成功 ${okN} / ${list.length}。正在重新扫描…</div>`);
    persist();
    await volscanDetect();
  }

  function getInputValue(id, fallback) {
    const el = document.getElementById(id);
    return el ? el.value.trim() : fallback;
  }

  // =====================================================================
  // 模块 2：bcache 缓存卸载（v1.54 新增）
  // =====================================================================
  async function bcacheDetect(opts) {
    const keepResult = !!(opts && opts.keepResult);
    const s = sid();
    if (!s) {
      clearLog();
      logLine("请先在左侧选择一个已连接的会话。", "err");
      persist();
      return;
    }
    clearLog();
    clearBanner(); // v1.74：新一轮探测开始，先撤掉旧提示
    logLine("正在探测远端 bcache 拓扑与存储数据库条目…", "info");
    persist();
    try {
      const r = await fetch("/api/bcache/info?sid=" + encodeURIComponent(s));
      const j = await r.json();
      if (!j.ok) throw new Error(j.message || "探测失败");
      const st = ensureState(s);
      st.bcache.infoCache = j.data || {};
      if (!keepResult) st.bcache.lastResult = null;  // 手动探测 = 全新视图，清掉上次卸载结果
      renderBcache(st.bcache.infoCache);
      logLine("探测完成。", "ok");
    } catch (e) {
      // v1.74：失败时若有上次成功数据，恢复数据视图 + 置顶断连提示
      const st = ensureState(s);
      if (st.bcache.infoCache && st.bcache.infoCache.topo) {
        renderBcache(st.bcache.infoCache);
        bcacheShowResult({ ok: false, msg: "探测失败：" + e.message });
        setBanner("⚠ 连接异常：以下为最后一次数据，请重新连接会话");
      } else {
        setBanner("⚠ 连接异常：无法获取数据，请重新连接会话");
        logLine("探测失败：" + e.message, "err");
      }
    }
    persist();
  }

  function renderBcache(d) {
    const topo = d.topo || {};
    const db = d.db || {};
    const devices = topo.devices || [];
    const hasDev = devices.length > 0;
    const dev = hasDev ? devices[0] : null;
    const cacheVg = topo.cache_vg || "";
    const cacheLvs = topo.cache_lvs || [];

    let devHtml = "";
    if (hasDev) {
      const kv = (k, v, cls) =>
        `<div class="bc-kv"><span class="k">${escapeHtml(k)}</span><span class="v ${cls || ""}">${escapeHtml(v)}</span></div>`;
      devHtml = `
        <div class="bc-dev-card">
          <div class="bc-dev-title">检测到 bcache 设备：/dev/${escapeHtml(dev.dev)}${topo.scheme === "bcache-v1" ? "（bcache-v1 新方案）" : topo.scheme === "lvmcache" ? "（lvmcache 旧方案）" : ""}</div>
          ${kv("缓存方案", topo.scheme === "bcache-v1" ? "bcache-v1（8K 头拼接，研发《Bcache方案》）" : topo.scheme === "lvmcache" ? "lvmcache（旧方案 dm-v1/lvm-v1）" : "未知")}
          ${kv("缓存状态 state", dev.state || "未知", dev.state === "clean" ? "ok" : (dev.state === "dirty" ? "warn" : ""))}
          ${kv("缓存模式", dev.cache_mode || "未知")}
          ${kv("脏数据", dev.dirty_data || "未知", dev.dirty_data && dev.dirty_data !== "0.0k" ? "warn" : "ok")}
          ${kv("缓存集 UUID", dev.uuid || "未关联缓存集")}
          ${kv("挂载点", ((dev.mounts || []).map((m) => m.target).join("、")) || dev.mount || "无",
               (dev.mounts || []).length || dev.mount ? "warn" : "")}
          ${kv("文件系统", dev.fstype || "未知")}
          ${dev.scheme === "bcache-v1" ? kv("拼接设备", dev.dm_name || "未知") : ""}
          ${dev.scheme === "bcache-v1" ? kv("数据卷设备", dev.data_dev || "未知") : ""}
          ${dev.scheme === "bcache-v1" ? kv("8K 头设备", dev.header_dev || "未知") : ""}
          ${kv("数据链路", (dev.chain || []).join(" ← ") || "未知")}
        </div>`;
    } else {
      devHtml = '<div class="tool-empty">未检测到 bcache 设备（/sys/block 下无 bcache*）。该机器可能没有配置 bcache 缓存。</div>';
    }

    const lvHtml = cacheVg
      ? `<div class="tool-info">缓存卷组：<code>${escapeHtml(cacheVg)}</code>　缓存 LV：${cacheLvs.map((l) => `<code>${escapeHtml(l.name)}</code>（${escapeHtml(l.size)}）`).join("、") || "无"}</div>`
      : '<div class="tool-info">未识别到缓存卷组/LV。</div>';

    const poolRows = (db.cache_pool && db.cache_pool.rows) || [];
    const volRows = (db.cache_volume && db.cache_volume.rows) || [];
    const colIdx = (t, name) => ((db[t] && db[t].cols) || []).indexOf(name);
    const pick = (t, row, names) => names.map((n) => {
      const i = colIdx(t, n);
      return i >= 0 ? (row[i] || "—") : "—";
    });
    let dbHtml = "";
    if (db.exists === false) {
      dbHtml = `<div class="tool-hint warn">未找到存储数据库 ${escapeHtml(d.db_path || "/etc/nas_storage/storage_db.db")}，卸载时将跳过备份与条目删除。</div>`;
    } else if (db.err) {
      dbHtml = `<div class="tool-hint warn">数据库读取失败：${escapeHtml(db.err)}</div>`;
    } else {
      let poolTable = "";
      if (poolRows.length) {
        poolTable = '<table class="tool-snap-table"><thead><tr><th>ID</th><th>名称</th><th>卷组</th><th>版本</th></tr></thead><tbody>'
          + poolRows.map((r) => {
            const v = pick("cache_pool", r, ["id", "name", "vg_name", "cache_version"]);
            return `<tr>${v.map((x) => `<td>${escapeHtml(x)}</td>`).join("")}</tr>`;
          }).join("") + "</tbody></table>";
      }
      let volTable = "";
      if (volRows.length) {
        volTable = '<table class="tool-snap-table"><thead><tr><th>ID</th><th>缓存 LV</th><th>卷组</th><th>模式</th></tr></thead><tbody>'
          + volRows.map((r) => {
            const v = pick("cache_volume", r, ["id", "lv_name", "vg_name", "mode"]);
            return `<tr>${v.map((x) => `<td>${escapeHtml(x)}</td>`).join("")}</tr>`;
          }).join("") + "</tbody></table>";
      }
      dbHtml = `
        <div class="bc-db-title">存储数据库条目（卸载时将删除，删除前自动备份）</div>
        ${poolTable || '<div class="tool-empty">cache_pool 无条目</div>'}
        ${volTable || '<div class="tool-empty">cache_volume 无条目</div>'}`;
    }

    const allMps = ((dev.mounts || []).map((m) => m.target).join("、")) || dev.mount || "挂载点";
    const isV1 = topo.scheme === "bcache-v1";
    const flowText = isV1
      ? `删除流程（研发《Bcache方案》bcache-v1 官方序列 + 保守收尾）：<br/>
          ① 备份数据库 → ② 等脏数据刷回 → ③ detach 缓存集 → ④ 卸载全部挂载点（占用时自动优雅停服务，失败自动回滚）→
          ⑤ 停 bcache 设备 → ⑥ 注销缓存集 → ⑦ 数据卷按原参数挂回原位 → ⑧ dmsetup remove 删除拼接设备 →
          ⑨ 删除缓存 LV（data + 8K header）→ ⑩ 最后一个缓存则删除缓存池 → ⑪ 删除数据库条目 → ⑫ 重启存储服务刷新 UI`
      : `卸载流程（基于 UGOS storage_serv 官方序列 + 收尾补全）：<br/>
          ① 备份数据库 → ② 等脏数据刷回 → ③ detach 缓存集 → ④ 卸载全部挂载点（占用时自动优雅停服务，失败自动回滚）→
          ⑤ 停 bcache 设备 → ⑥ dmsetup --retry remove → ⑦ 停缓存集 → ⑧ 删除缓存 LV/VG → ⑨ 删除数据库条目 →
          ⑩ 按原参数重新挂载 → ⑪ 停用缓存 md 并抹除元数据 → ⑫ 重启存储服务刷新 UI`;
    const warnText = isV1
      ? `⚠️ 删除缓存不可逆：${escapeHtml(allMps)}（挂载点）会短暂掉线后自动挂回、缓存 LV 与数据库条目会被删除。
          数据卷文件系统在 0 扇区原位不动，删除后数据完好；缓存可按《Bcache方案》SOP 重建。`
      : `⚠️ 完整卸载不可逆：${escapeHtml(allMps)}（挂载点）会掉线再自动挂回、缓存 LV 与数据库条目会被删除、
          缓存功能无法在 UGOS 界面一键恢复。数据仍在底层机械盘卷组上，但重新启用需手工处理。`;
    const html = `
      <div class="tool-form">
        <div class="tool-info">
          ${flowText}
        </div>
        ${devHtml}
        ${lvHtml}
        ${dbHtml}
        <div class="tool-hint warn" style="display:block">
          ${warnText}
        </div>
        <div class="tool-actions">
          <button class="btn btn-sm btn-warn" id="bcache-unload" ${hasDev ? "" : "disabled"}>🗑 执行完整卸载</button>
        </div>
      </div>
      <div class="tool-result" id="bcache-result"></div>
      <div class="tool-log-wrap"><div class="tool-log-title">日志</div><div class="tool-log-box" id="tool-log"></div></div>
      <div class="tool-foot-hint" id="bcache-foot-hint"></div>
    `;
    body.innerHTML = html;
    rebind();
    // 面板重绘后回填上次卸载结果（卸载流程调用 / 切页签恢复时可见）
    const stBc = ensureState(sid());
    if (stBc && stBc.bcache && stBc.bcache.lastResult) bcacheShowResult(stBc.bcache.lastResult);
  }

  function bcacheShowResult(obj) {
    // 结果同时缓存进会话状态：面板重绘（探测/切页签）后由 renderBcache 回填，避免「详见结果区」却看不到结果
    const st = ensureState(sid());
    if (st && st.bcache) st.bcache.lastResult = obj || null;
    const el = document.getElementById("bcache-result");
    if (!el) return;
    const steps = (obj.steps || []).map((s) => "• " + escapeHtml(s)).join("<br/>");
    el.innerHTML = `<div class="result-msg ${obj.ok ? "ok" : "err"}">${escapeHtml(obj.msg || "")}</div>`
      + (steps ? `<div class="result-steps">${steps}</div>` : "");
    el.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }

  async function bcacheUnload() {
    const btn = document.getElementById("bcache-unload");
    if (!btn || btn.disabled) return;
    // 二次确认：第一次点击进入武装态（6 秒内再点一次才执行）
    if (btn.dataset.armed !== "1") {
      btn.dataset.armed = "1";
      btn.classList.add("btn-danger");
      btn.textContent = "⚠️ 再点一次确认彻底卸载（不可逆）";
      setTimeout(() => {
        if (btn.isConnected && btn.dataset.armed === "1") {
          btn.dataset.armed = "";
          btn.classList.remove("btn-danger");
          btn.textContent = "🗑 执行完整卸载";
        }
      }, 6000);
      return;
    }
    btn.dataset.armed = "";
    btn.disabled = true;
    btn.textContent = "正在卸载…（可能需要数分钟）";
    bcacheShowResult({ ok: true, msg: "正在执行完整卸载序列…" });
    persist();
    try {
      const r = await fetch("/api/bcache/unload?sid=" + encodeURIComponent(sid()), { method: "POST" });
      const j = await r.json();
      if (!j.ok) throw new Error(j.message || "卸载失败");
      const data = j.data || { ok: false, msg: "空响应" };
      await bcacheDetect({ keepResult: true });  // 先重绘面板（保留结果缓存，不写入）
      bcacheShowResult(data);                    // 结果最后写入：重绘不会把它冲掉
      persist();
      if (data.ok) {
        logLine("bcache 缓存卸载完成，已重新探测。", "ok");
      } else {
        logLine("⚠️ bcache 卸载未完成（中止并回滚），失败原因与已执行步骤见下方结果区。", "err");
      }
    } catch (e) {
      bcacheShowResult({ ok: false, msg: e.message });
    }
    persist();
  }

  // =====================================================================
  // 模块 3：BTRFS 平衡（BTRFS Balance，v1.79 新增）
  //   扫描 /volume* btrfs 卷 → fi us 解析（Unallocated/Metadata 风险提示）→
  //   自定义 dusage 单次 / 渐进 10→N（relocate=0 自动 +10）→
  //   nohup 后台运行（关客户端不影响）+ 每 5 分钟轮询 btrfs balance status
  // =====================================================================
  const btrfsPollers = {}; // sid -> setInterval id

  function btrfsStopPoller(s) {
    if (btrfsPollers[s]) { clearInterval(btrfsPollers[s]); delete btrfsPollers[s]; }
  }

  // v1.81：底部统一进度框总览轮询（每 5 分钟，与单卷状态轮询独立）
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
      if (sid() === s && ensureState(s).module === "btrfs") btrfsBalanceWatch(s);
      else btrfsStopOverviewPoller(s);
    }, 20 * 1000);
  }

  // v1.81：拉取每卷总览（健康度 + balance 进度），一次抓全
  async function btrfsOverview(s, manual) {
    if (!s) return;
    try {
      const r = await fetch("/api/btrfs/overview?sid=" + encodeURIComponent(s));
      const j = await r.json();
      if (!j.ok) throw new Error(j.message || "总览读取失败");
      const st = ensureState(s);
      st.btrfs.overviewCache = j.data || {};
      if (s === sid() && st.module === "btrfs") {
        renderBtrfsOverview();
        if (manual) btrfsLog("总览已刷新。", "ok");
      }
    } catch (e) {
      if (manual && s === sid()) btrfsShowResult({ ok: false, msg: "总览读取失败：" + e.message });
    }
    persist();
  }

  // v1.81：健康徽标
  function btrfsHealthBadge(h) {
    if (h === "urgent") return '<span class="bf-badge urgent">🔴 紧急</span>';
    if (h === "advise") return '<span class="bf-badge advise">💡 建议平衡</span>';
    return '<span class="bf-badge ok">✅ 正常</span>';
  }

  // v1.82：当前选中卷（状态优先，DOM 兜底）
  function btrfsMount() {
    const st = ensureState(sid());
    if (st && st.btrfs && st.btrfs.sel) return st.btrfs.sel;
    const el = document.getElementById("btrfs-mount");
    return el ? el.value : "";
  }

  // v1.81：渲染总览（左侧存储卷卡片列表 + 底部统一进度框）
  function renderBtrfsOverview() {
    const healthEl = document.getElementById("btrfs-health");
    const progEl = document.getElementById("btrfs-progress");
    if (!healthEl || !progEl) return;
    const st = ensureState(sid());
    const vols = (st.btrfs.overviewCache && st.btrfs.overviewCache.volumes) || [];
    if (!vols.length) {
      healthEl.innerHTML = '<div class="tool-empty-sm">暂无数据，点右上角「扫描存储卷」。</div>';
      progEl.innerHTML = '<div class="tool-empty-sm">暂无 balance 状态数据。</div>';
      return;
    }
    // 左侧卡片列表：存储空间 N + 健康徽标 + 关键数字；长设备名只进悬浮 title
    healthEl.innerHTML = vols.map((v) => {
      const sel = btrfsMount() === v.mount ? " sel" : "";
      const dataTxt = v.data ? `Data ${v.data.pct}%` : "Data —";
      const unTxt = v.unalloc_h ? `Unalloc ${v.unalloc_h}` : "";
      const msg = v.health && v.health !== "ok" ? `<div class="bf-vol-msg">${escapeHtml(v.health_msg || "")}</div>` : "";
      return `<div class="bf-vol-card${sel}" data-mount="${escapeHtml(v.mount)}"`
        + ` title="${escapeHtml(v.short || v.mount)} · ${escapeHtml(v.device || "")}">`
        + `<div class="bf-vol-head"><span class="bf-vol-name">存储空间 ${escapeHtml(v.num)}</span>${btrfsHealthBadge(v.health)}</div>`
        + `<div class="bf-vol-meta">${escapeHtml(dataTxt)}${unTxt ? " · " + escapeHtml(unTxt) : ""}</div>${msg}</div>`;
    }).join("");
    renderBtrfsProgress(vols);
    // 卡片点击 = 选中该卷 → 右侧操作面板联动（v1.82）
    healthEl.querySelectorAll(".bf-vol-card").forEach((card) => {
      if (card.dataset.bound) return;
      card.dataset.bound = "1";
      card.addEventListener("click", () => {
        const st2 = ensureState(sid());
        st2.btrfs.sel = card.dataset.mount;
        healthEl.querySelectorAll(".bf-vol-card").forEach((c) => c.classList.remove("sel"));
        card.classList.add("sel");
        renderBtrfsOps();
        persist();
      });
    });
  }

  // v2.14: 底部「Balance 进度」卡独立渲染（watch 只刷新这一块，不重绘健康卡）
  function renderBtrfsProgress(vols) {
    const progEl = document.getElementById("btrfs-progress");
    if (!progEl) return;
    if (!vols || !vols.length) {
      progEl.innerHTML = '<div class="tool-empty-sm">暂无 balance 状态数据。</div>';
      return;
    }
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
        inner = `<div class="bf-prog-txt ok">✅ 已完成：relocate ${b.relocated || 0} / ${b.chunks || 0} 块</div>`;
      } else if (b.state === "error") {
        inner = `<div class="bf-prog-txt err">⚠️ 异常结束：${escapeHtml(b.text || "详见日志区")}</div>`;
      } else {
        inner = '<div class="bf-prog-txt">无任务</div>';
      }
      return `<div class="bf-prog-row"><div class="bf-prog-name">存储空间 ${escapeHtml(v.num)}</div>${inner}</div>`;
    }).join("");
  }

  // v2.14: 20 秒轻量 watch——只拉各卷 balance 状态与百分比，合并进缓存后单刷进度卡
  async function btrfsBalanceWatch(s) {
    if (!s) return;
    try {
      const r = await fetch("/api/btrfs/balance/overview?sid=" + encodeURIComponent(s));
      const j = await r.json();
      if (!j.ok) return;
      const st = ensureState(s);
      const cache = st.btrfs.overviewCache;
      if (!cache || !Array.isArray(cache.volumes)) return;
      (j.data.volumes || []).forEach((b) => {
        const v = cache.volumes.find((x) => x.mount === b.mount);
        if (!v) return;
        const old = v.balance || {};
        // 任务刚结束时 status 已查不到任务（none），保留最近一次「已完成」结论不被冲掉
        if (b.state === "none" && old.state === "done") return;
        v.balance = { state: b.state };
        if (b.progress) v.balance.progress = b.progress;
        if (b.text) v.balance.text = b.text;
      });
      if (s === sid() && st.module === "btrfs") renderBtrfsProgress(cache.volumes);
    } catch (e) { /* watch 静默失败，下个周期重试 */ }
  }

  // v1.82：右侧操作面板——选中卷后才出现 dusage 填写与操作按钮（图标 + hover 详情）
  function renderBtrfsOps() {
    const ops = document.getElementById("btrfs-ops");
    if (!ops) return;
    const st = ensureState(sid());
    const sel = st.btrfs.sel;
    if (!sel) {
      ops.innerHTML = '<div class="bf-ops-empty">点击左侧存储卷卡片选中后，<br/>在此填写 dusage 并开始平衡。</div>';
      return;
    }
    const vols = (st.btrfs.overviewCache && st.btrfs.overviewCache.volumes) || [];
    const v = vols.find((x) => x.mount === sel);
    const nameHtml = v ? `存储空间 ${escapeHtml(v.num)} <span class="bf-vol-sub">(${escapeHtml(v.short || "")})</span>`
      : escapeHtml(sel);
    const usedHtml = v && v.used ? `<div class="bf-ops-meta">已用 ${escapeHtml(v.used)} / ${escapeHtml(v.size || "—")} · ${escapeHtml(v.use_pct || "")}</div>` : "";
    ops.innerHTML = `
      <div class="bf-sec-title">操作</div>
      <div class="bf-ops-vol">${nameHtml}</div>${usedHtml}
      <div class="bf-ops-row">
        <label>dusage</label>
        <input type="number" id="btrfs-dusage" value="${st.btrfs.dusageVal || 10}" min="1" max="100" />
        <label class="bf-ck"><input type="checkbox" id="btrfs-musage" />Metadata</label>
      </div>
      <div class="tool-actions bf-actions">
        <button class="btn btn-sm ibtn" id="btrfs-info-btn" title="btrfs fi usage 块使用详情">🔍</button>
        <button class="btn btn-sm btn-primary ibtn" id="btrfs-start" title="开始平衡（单次，当前 dusage）">⚖</button>
        <button class="btn btn-sm btn-primary ibtn" id="btrfs-prog" title="渐进平衡（区间步进）：设置区间与步长，逐轮跑到结束值">🚀</button>
        <button class="btn btn-sm ibtn" id="btrfs-status-btn" title="刷新 balance 状态">🔄</button>
        <button class="btn btn-sm btn-warn ibtn" id="btrfs-cancel" title="取消进行中的平衡">⏹</button>
        <button class="btn btn-sm btn-warn ibtn" id="btrfs-full" title="全量平衡 --full-balance（最后手段，耗时数小时）">⚠</button>
        <span class="ibtn-help" title="平衡只回收利用率低于 dusage 的数据块；按 SOP 从 10 起逐步加大。后台运行，关闭客户端不影响。">?</span>
      </div>`;
    rebind();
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
    clearLog();
    clearBanner();
    logLine("正在扫描 /volume* 下的 BTRFS 挂载点…", "info");
    persist();
    try {
      const r = await fetch("/api/btrfs/scan?sid=" + encodeURIComponent(s));
      const j = await r.json();
      if (!j.ok) throw new Error(j.message || "扫描失败");
      const st = ensureState(s);
      st.btrfs.volCache = j.data || {};
      renderBtrfs(st.btrfs.volCache);
      const vols = (j.data && j.data.volumes) || [];
      logLine(vols.length ? `扫描完成，发现 ${vols.length} 个 BTRFS 存储卷。`
        : "扫描完成：/volume* 下未发现 BTRFS 文件系统。", vols.length ? "ok" : "warn");
    } catch (e) {
      const st = ensureState(s);
      if (st.btrfs.volCache) {
        renderBtrfs(st.btrfs.volCache);
        btrfsShowResult({ ok: false, msg: "扫描失败：" + e.message });
        setBanner("⚠ 连接异常：以下为最后一次数据，请重新连接会话");
      } else {
        setBanner("⚠ 连接异常：无法获取数据，请重新连接会话");
        logLine("扫描失败：" + e.message, "err");
      }
    }
    persist();
  }

  function btrfsInfoHtml(u) {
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
    (u.warnings || []).forEach((w) => {
      html += `<div class="tool-hint warn" style="display:block">${escapeHtml(w)}</div>`;
    });
    html += "</div>";
    return html;
  }

  function renderBtrfs(d) {
    const st = ensureState(sid());
    const infoHtml = st.btrfs.infoCache && st.btrfs.infoCache.mount ? btrfsInfoHtml(st.btrfs.infoCache) : "";
    // v1.82：左列 = 存储卷卡片列表（点击选中），右列 = 操作面板（选中后出现 dusage + 图标按钮）
    const html = `
      <div class="bf-layout">
        <div class="bf-left">
          <div class="bf-sec-title">存储卷</div>
          <div id="btrfs-health"></div>
        </div>
        <div class="bf-right" id="btrfs-ops"></div>
      </div>
      <div class="tool-info" id="btrfs-volume-info">${infoHtml}</div>
      <div class="tool-result" id="btrfs-result"></div>
      <div class="bf-prog-box">
        <div class="bf-prog-title">Balance 进度</div>
        <div id="btrfs-progress"></div>
      </div>
      <div class="tool-log-wrap"><div class="tool-log-title">日志</div><div class="tool-log-box" id="tool-log"></div></div>
      <div class="tool-foot-hint" id="btrfs-foot-hint"></div>`;
    body.innerHTML = html;
    rebind();
    const stB = ensureState(sid());
    if (stB && stB.btrfs && stB.btrfs.lastResult) btrfsShowResult(stB.btrfs.lastResult);
    // v1.81：先渲染缓存总览，再拉最新数据并挂 5 分钟轮询；操作面板按选中态联动
    renderBtrfsOps();
    renderBtrfsOverview();
    btrfsOverview(sid(), false);
    btrfsStartOverviewPoller(sid());
  }

  async function btrfsInfo() {
    const mount = btrfsMount();
    if (!mount) {
      btrfsShowResult({ ok: false, msg: "请先选择目标存储卷" });
      persist();
      return;
    }
    btrfsShowResult({ ok: true, msg: "正在读取 btrfs fi usage…" });
    persist();
    try {
      const r = await fetch("/api/btrfs/info?sid=" + encodeURIComponent(sid())
        + "&mount=" + encodeURIComponent(mount));
      const j = await r.json();
      if (!j.ok) throw new Error(j.message || "读取失败");
      const st = ensureState(sid());
      st.btrfs.infoCache = j.data;
      const el = document.getElementById("btrfs-volume-info");
      if (el) el.innerHTML = btrfsInfoHtml(j.data);
      btrfsShowResult({ ok: true,
        msg: (j.data.warnings && j.data.warnings.length) ? "读取完成，注意上方风险提示。" : "读取完成，未发现风险项。" });
    } catch (e) {
      btrfsShowResult({ ok: false, msg: e.message });
    }
    persist();
  }

  async function btrfsStart(mode) {
    const mount = btrfsMount();
    if (!mount) {
      btrfsShowResult({ ok: false, msg: "请先选择目标存储卷" });
      persist();
      return;
    }
    const st = ensureState(sid());
    // v2.14: 🚀 渐进平衡改为「区间步进」内嵌面板（UI 内展开，非弹窗）：
    // 设置区间与步长，从起始 dusage 逐轮 +步长跑到结束值为止，不以 relocate 0 判断停止
    if (mode === "progressive") {
      btrfsRenderProgPanel();
      persist();
      return;
    }
    let dusage = parseInt((document.getElementById("btrfs-dusage") || {}).value, 10);
    if (!(dusage >= 1 && dusage <= 100)) {
      btrfsShowResult({ ok: false, msg: "dusage 需在 1-100 之间" });
      persist();
      return;
    }
    st.btrfs.dusageVal = dusage; // v1.82：记住填写值，面板重绘后回填
    const musage = !!(document.getElementById("btrfs-musage") || {}).checked;
    st.btrfs.prog = null;
    const full = mode === "full";
    btrfsShowResult({ ok: true, msg: full ? "正在启动全量平衡（--full-balance）…"
      : `正在启动 balance（-dusage=${dusage}${musage ? " + -musage=" + dusage : ""}）…` });
    persist();
    try {
      const q = "/api/btrfs/balance/start?sid=" + encodeURIComponent(sid())
        + "&mount=" + encodeURIComponent(mount)
        + "&dusage=" + dusage + (musage ? "&musage=1" : "") + (full ? "&full=1" : "");
      const r = await fetch(q, { method: "POST" });
      const j = await r.json();
      if (!j.ok) throw new Error(j.message || "启动失败");
      btrfsShowResult({ ok: true, msg: j.data.msg, steps: ["任务日志：" + (j.data.log || "—")] });
      btrfsLog("balance 已启动：" + j.data.msg, "ok");
      btrfsStartPoller(sid(), mount);
      btrfsOverview(sid(), false); // v1.81：立即刷新底部进度框
      setTimeout(() => btrfsPollFor(sid(), mount, false), 3000); // 3 秒后先确认跑起来了
    } catch (e) {
      btrfsShowResult({ ok: false, msg: e.message });
      if (st.btrfs.prog) st.btrfs.prog.active = null;
    }
    persist();
  }

  // v2.14: 渐进平衡内嵌配置面板（UI 内展开/收起，非弹窗）
  function btrfsRenderProgPanel() {
    const ops = document.getElementById("btrfs-ops");
    if (!ops) return;
    const old = document.getElementById("btrfs-prog-panel");
    if (old) { old.remove(); return; } // 再点一次 🚀 收起面板
    const st = ensureState(sid());
    const p = st.btrfs.prog;
    const vols = (st.btrfs.overviewCache && st.btrfs.overviewCache.volumes) || [];
    const v = vols.find((x) => x.mount === btrfsMount());
    const volName = v ? `存储空间 ${escapeHtml(v.num)}` : escapeHtml(btrfsMount());
    const div = document.createElement("div");
    div.className = "bf-prog-panel";
    div.id = "btrfs-prog-panel";
    if (p && p.active && typeof p.end === "number") {
      div.innerHTML = `
        <div class="bf-sec-title">渐进平衡（区间步进）</div>
        <div class="bf-prog-desc" style="color:#22c55e">渐进平衡进行中：当前 dusage=${p.cur}（区间 ${p.start}-${p.end}，步长 ${p.step}）</div>
        <div class="bf-prog-desc">每轮完成后自动 +${p.step}，跑到结束值 ${p.end} 为止。</div>
        <div class="tool-actions"><button class="btn btn-sm btn-warn" id="btrfs-prog-stop">⏹ 停止自动步进</button></div>`;
    } else {
      div.innerHTML = `
        <div class="bf-sec-title">渐进平衡（区间步进）</div>
        <div class="bf-prog-grid">
          <div class="bf-prog-field">
            <div class="bf-prog-label">① 平衡区间（dusage）</div>
            <div class="bf-prog-ctl">
              <input type="number" id="btrfs-prog-start" value="${p && typeof p.start === "number" ? p.start : 0}" min="0" max="100" />
              <span>–</span>
              <input type="number" id="btrfs-prog-end" value="${p && typeof p.end === "number" ? p.end : (st.btrfs.dusageVal || 50)}" min="0" max="100" />
            </div>
          </div>
          <div class="bf-prog-field">
            <div class="bf-prog-label">② 步长（每轮完成后递增）</div>
            <div class="bf-prog-ctl">
              <input type="number" id="btrfs-prog-step" value="${p && typeof p.step === "number" ? p.step : 5}" min="1" max="100" />
              <label class="bf-ck"><input type="checkbox" id="btrfs-prog-musage" ${p && p.musage ? "checked" : ""} />Metadata</label>
            </div>
          </div>
        </div>
        <div class="bf-prog-desc">从起始 dusage 逐轮平衡，每轮完成后 +步长（如区间 0-50、步长 5 → 依次跑 0 5 10 … 50），跑到结束值为止。</div>
        <div class="tool-actions"><button class="btn btn-sm btn-primary" id="btrfs-prog-go">🚀 开始渐进平衡</button></div>`;
    }
    ops.appendChild(div);
    const go = document.getElementById("btrfs-prog-go");
    if (go) go.addEventListener("click", () => {
      const st2 = ensureState(sid());
      const start = parseInt((document.getElementById("btrfs-prog-start") || {}).value, 10);
      const end = parseInt((document.getElementById("btrfs-prog-end") || {}).value, 10);
      const step = parseInt((document.getElementById("btrfs-prog-step") || {}).value, 10);
      const musage = !!(document.getElementById("btrfs-prog-musage") || {}).checked;
      const mount = btrfsMount();
      if (!(start >= 0 && start <= 100) || !(end >= 0 && end <= 100)) {
        btrfsShowResult({ ok: false, msg: "区间需在 0-100 之间" }); return;
      }
      if (!(step >= 1)) { btrfsShowResult({ ok: false, msg: "步长需 ≥ 1" }); return; }
      if (start > end) { btrfsShowResult({ ok: false, msg: "起始不能大于结束" }); return; }
      if (!mount) { btrfsShowResult({ ok: false, msg: "请先选择目标存储卷" }); return; }
      st2.btrfs.prog = { active: true, start, end, step, cur: start, mount, musage };
      persist();
      div.remove();
      btrfsShowResult({ ok: true, msg: `渐进平衡启动：区间 ${start}-${end}，步长 ${step}，从 dusage=${start} 开始` });
      btrfsLog(`【渐进平衡】启动：区间 ${start}-${end}，步长 ${step}，从 dusage=${start} 开始。`, "ok");
      btrfsProgStartRun(sid(), mount, start, musage);
    });
    const stop = document.getElementById("btrfs-prog-stop");
    if (stop) stop.addEventListener("click", () => {
      const st3 = ensureState(sid());
      if (st3.btrfs.prog) st3.btrfs.prog.active = null;
      btrfsShowResult({ ok: true, msg: "渐进链将在本轮结束后停止自动步进（当前 balance 不中断，可用 ⏹ 取消）。" });
      btrfsLog("【渐进平衡】已请求停止自动步进。", "warn");
      persist();
      btrfsRenderProgPanel(); // 重绘面板为配置态
    });
  }

  // v2.14: 渐进链单轮启动（绕过 dusage 输入框校验，允许 0 起步）
  async function btrfsProgStartRun(s, mount, dusage, musage) {
    try {
      const q = "/api/btrfs/balance/start?sid=" + encodeURIComponent(s)
        + "&mount=" + encodeURIComponent(mount) + "&dusage=" + dusage + (musage ? "&musage=1" : "");
      const r = await fetch(q, { method: "POST" });
      const j = await r.json();
      if (!j.ok) throw new Error(j.message || "启动失败");
      btrfsLog(`【渐进平衡】balance 已启动：-dusage=${dusage}${musage ? " + -musage=" + dusage : ""}`, "ok");
      // 渐进链 20 秒轮询：单轮 balance 可能几十秒内跑完（尤其低 dusage），快速衔接下一轮
      btrfsStartPoller(s, mount, 20 * 1000);
      btrfsOverview(s, false);
      setTimeout(() => btrfsPollFor(s, mount, false), 3000);
    } catch (e) {
      const st = ensureState(s);
      if (st.btrfs.prog) st.btrfs.prog.active = null;
      btrfsShowResult({ ok: false, msg: `渐进平衡中断（dusage=${dusage} 启动失败）：` + e.message });
      btrfsLog(`【渐进平衡】中断：` + e.message, "err");
    }
    persist();
  }

  async function btrfsFull() {
    const btn = document.getElementById("btrfs-full");
    if (!btn) return;
    // 二次确认（同 bcache 卸载的武装态模式，v1.82 图标按钮：换图标 + 换 title）
    const ARM_TITLE = "全量平衡 --full-balance（最后手段，耗时数小时）";
    if (btn.dataset.armed !== "1") {
      btn.dataset.armed = "1";
      btn.classList.add("btn-danger");
      btn.textContent = "❗";
      btn.title = "全量平衡非常耗时（可能数小时），再点一次确认";
      setTimeout(() => {
        if (btn.isConnected && btn.dataset.armed === "1") {
          btn.dataset.armed = "";
          btn.classList.remove("btn-danger");
          btn.textContent = "⚠";
          btn.title = ARM_TITLE;
        }
      }, 6000);
      return;
    }
    btn.dataset.armed = "";
    btn.classList.remove("btn-danger");
    btn.textContent = "⚠";
    btn.title = ARM_TITLE;
    btrfsStart("full");
  }

  function btrfsStatusResult(d) {
    if (d.state === "running" || d.state === "active" || d.state === "paused") {
      const p = d.progress;
      const label = d.state === "paused" ? "已暂停" : "运行中";
      return { ok: true,
        msg: p ? `balance ${label}：已平衡 ${p.done} / 约 ${p.total} 个数据块（进度 ${p.pct}%）`
               : `balance ${label}…`,
        steps: (d.text || "").split("\n").filter(Boolean) };
    }
    if (d.state === "done") {
      return { ok: true, msg: `✅ 已完成：relocate ${d.relocated} / ${d.chunks} 个数据块`,
        steps: ["btrfs balance status 已无任务，任务日志末行：", d.text] };
    }
    if (d.state === "error") {
      return { ok: false, msg: "balance 任务异常结束", steps: (d.text || "").split("\n") };
    }
    return { ok: true, msg: "当前没有进行中的 balance 任务（可能刚启动尚未注册，或此前任务已结束）" };
  }

  async function btrfsPollFor(s, mount, manual) {
    const ui = (fn) => { if (s === sid()) fn(); };
    try {
      const r = await fetch("/api/btrfs/balance/status?sid=" + encodeURIComponent(s)
        + "&mount=" + encodeURIComponent(mount));
      const j = await r.json();
      if (!j.ok) throw new Error(j.message || "查询失败");
      const d = j.data || {};
      const st = ensureState(s);
      if (d.state === "done") {
        btrfsStopPoller(s);
        const obj = btrfsStatusResult(d);
        // v2.14: 渐进链——区间步进，跑到结束值为止；不以 relocate 0 判断停止
        if (st.btrfs.prog && st.btrfs.prog.active && typeof st.btrfs.prog.end === "number") {
          const p = st.btrfs.prog;
          const relocated = d.relocated || 0;
          if (p.cur < p.end) {
            const prev = p.cur;
            const next = Math.min(prev + p.step, p.end);
            p.cur = next;
            ui(() => btrfsShowResult({ ok: true,
              msg: `渐进平衡进行中：dusage=${prev} 轮完成（relocate ${relocated} 块），步进到 ${next}`
                + `（区间 ${p.start}-${p.end}，步长 ${p.step}）` }));
            ui(() => btrfsLog(`【渐进平衡】dusage=${prev} 轮完成，步进到 ${next}。`, "info"));
            persist();
            btrfsProgStartRun(s, mount, next, p.musage);
          } else {
            p.active = null;
            ui(() => btrfsShowResult({ ok: true,
              msg: `✅ 渐进平衡完成：区间 ${p.start}-${p.end} 已全部跑完（末轮 dusage=${p.cur}，relocate ${relocated} 块）`,
              steps: ["建议：点「🔍」复查 Data 分配是否回落。"] }));
            ui(() => btrfsLog(`【渐进平衡】完成：区间 ${p.start}-${p.end} 已全部跑完。`, "ok"));
          }
        } else {
          ui(() => btrfsShowResult(obj));
          ui(() => btrfsLog("balance 已完成。", "ok"));
        }
      } else if (d.state === "error") {
        btrfsStopPoller(s);
        if (st.btrfs.prog) st.btrfs.prog.active = null;
        ui(() => btrfsShowResult(btrfsStatusResult(d)));
        ui(() => btrfsLog("balance 异常结束，详见结果区。", "err"));
      } else {
        // running / paused / none：不中断轮询
        const obj = btrfsStatusResult(d);
        ui(() => btrfsShowResult(obj));
        if (d.state === "running") ui(() => btrfsLog("【状态】" + obj.msg, "info"));
      }
      // v1.81：单卷状态变化后同步底部进度框
      if (s === sid() && ensureState(s).module === "btrfs") btrfsOverview(s, false);
    } catch (e) {
      if (manual) {
        const uiErr = (s === sid());
        if (uiErr) btrfsShowResult({ ok: false, msg: "状态查询失败：" + e.message });
      }
    }
    persist();
  }

  function btrfsPoll(manual) {
    const s = sid();
    const mount = btrfsMount();
    if (!s || !mount) return;
    btrfsPollFor(s, mount, manual);
  }

  function btrfsStartPoller(s, mount, interval) {
    btrfsStopPoller(s);
    // v2.14: 渐进链传 20s（单轮低 dusage 可能很快跑完，快速衔接下一轮）；单次/全量默认 5 分钟
    btrfsPollers[s] = setInterval(() => btrfsPollFor(s, mount, false), interval || 5 * 60 * 1000);
  }

  async function btrfsCancel() {
    const mount = btrfsMount();
    if (!mount) return;
    btrfsShowResult({ ok: true, msg: "正在取消 balance…" });
    persist();
    try {
      const r = await fetch("/api/btrfs/balance/cancel?sid=" + encodeURIComponent(sid())
        + "&mount=" + encodeURIComponent(mount), { method: "POST" });
      const j = await r.json();
      btrfsShowResult({ ok: j.ok, msg: j.ok ? j.data.msg : (j.message || "取消失败") });
      if (j.ok) {
        const st = ensureState(sid());
        if (st.btrfs.prog) st.btrfs.prog.active = null;
        btrfsStopPoller(sid());
        btrfsOverview(sid(), false); // v1.81：立即刷新底部进度框
        btrfsLog("balance 已取消。", "warn");
      }
    } catch (e) {
      btrfsShowResult({ ok: false, msg: e.message });
    }
    persist();
  }

  // =====================================================================
  // 事件绑定
  // =====================================================================
  // =====================================================================
  // 模块 5：终端快照（v2.22）—— 输出全程落盘 + 只读回放 + 搜索/导出
  // =====================================================================
  let tsTerm = null;
  let tsCur = { host: "", name: "" };
  let tsMarks = [];
  let tsMi = 0;

  function tsTheme() {
    try {
      return window.TermMgr && TermMgr.termTheme ? TermMgr.termTheme() : undefined;
    } catch (e) { return undefined; }
  }

  function tsDispose() {
    if (tsTerm) {
      try { tsTerm.dispose(); } catch (e) {}
      tsTerm = null;
    }
  }

  function tsNewTerm() {
    tsDispose();
    const host = document.getElementById("ts-term");
    if (!host) return null;
    tsTerm = new Terminal({
      disableStdin: true,
      scrollback: 100000,
      fontSize: 12,
      fontFamily: 'Consolas, "Courier New", monospace',
      theme: tsTheme(),
    });
    tsTerm.open(host);
    // 宽列固定 120：保证 dmesg / btrfs fi us 等宽输出不被窄容器折行
    const rows = Math.max(24, Math.floor(host.clientHeight / 16) || 30);
    try { tsTerm.resize(120, rows); } catch (e) {}
    return tsTerm;
  }

  function tsFmtSize(n) {
    if (n >= 1048576) return (n / 1048576).toFixed(1) + " MB";
    if (n >= 1024) return (n / 1024).toFixed(1) + " KB";
    return n + " B";
  }

  function tsFmtStart(stem) {
    // yyyymmdd-HHMMSS → MM-dd HH:MM:SS
    if (!/^\d{8}-\d{6}$/.test(stem)) return stem;
    return stem.slice(4, 6) + "-" + stem.slice(6, 8) + " " + stem.slice(9, 11) + ":" + stem.slice(11, 13) + ":" + stem.slice(13, 15);
  }

  function tsLabel(dirName) {
    // 目录名 = <label>-<sid8>，把尾部 sid8 摘掉做展示
    return dirName.replace(/-[0-9a-f]{8}$/i, "") || dirName;
  }

  async function termsnapLoad(prefer) {
    const side = document.getElementById("ts-side");
    const stat = document.getElementById("ts-stat");
    const en = document.getElementById("ts-en");
    if (!side) return;
    let j;
    try {
      const r = await fetch("/api/termsnap/list");
      j = await r.json();
    } catch (e) {
      side.innerHTML = '<div class="ts-empty">加载失败：' + escapeHtml(e.message) + "</div>";
      return;
    }
    if (!j.ok) {
      side.innerHTML = '<div class="ts-empty">' + escapeHtml(j.message || "加载失败") + "</div>";
      return;
    }
    const hosts = (j.data && j.data.hosts) || [];
    const stats = (j.data && j.data.stats) || {};
    if (en) en.checked = !!(j.data && j.data.enabled);
    if (stat) stat.textContent = "共 " + hosts.length + " 台主机 · " + (stats.segments || 0) + " 段 · " + tsFmtSize(stats.total || 0) + " / " + tsFmtSize(stats.cap || 0);
    if (!hosts.length) {
      side.innerHTML = '<div class="ts-empty">暂无快照。终端会话的输出会自动全程记录，断开重连后到这里回看。</div>';
      return;
    }
    let html = "";
    hosts.forEach((h) => {
      html += '<div class="ts-host">' + escapeHtml(tsLabel(h.dir)) + ' <span class="ts-dim">' + tsFmtSize(h.total) + '</span></div>';
      h.segs.forEach((s) => {
        html += '<div class="ts-seg" data-host="' + escapeHtml(h.dir) + '" data-name="' + escapeHtml(s.name) + '">'
          + '<span class="ts-t">' + tsFmtStart(s.start) + "</span>"
          + '<span class="ts-dim">' + tsFmtSize(s.size) + "</span></div>";
      });
    });
    side.innerHTML = html;
    side.querySelectorAll(".ts-seg").forEach((el) => {
      el.addEventListener("click", () => termsnapReplay(el.dataset.host, el.dataset.name));
    });
    // 默认回放：prefer 优先，否则最新的段（hosts 已按最新排序）
    let target = null;
    if (prefer) target = prefer;
    else target = { host: hosts[0].dir, name: hosts[0].segs[0].name };
    termsnapReplay(target.host, target.name);
  }

  async function termsnapReplay(host, name) {
    tsCur = { host, name };
    sideSel(host, name);
    const meta = document.getElementById("ts-meta");
    const count = document.getElementById("ts-count");
    if (meta) meta.textContent = tsLabel(host) + " · " + tsFmtStart(name.replace(".snap", ""));
    if (count) count.textContent = "加载中…";
    const term = tsNewTerm();
    if (!term) return;
    try {
      const r = await fetch("/api/termsnap/raw?host=" + encodeURIComponent(host) + "&name=" + encodeURIComponent(name));
      if (!r.ok) throw new Error("HTTP " + r.status);
      const buf = new Uint8Array(await r.arrayBuffer());
      term.write(buf);
      // 统计实际渲染行数
      try { count.textContent = buf.length.toLocaleString() + " 字节 · " + term.buffer.active.length.toLocaleString() + " 行"; } catch (e) {}
    } catch (e) {
      if (count) count.textContent = "";
      try { term.write("\x1b[31m快照读取失败：" + e.message + "\x1b[0m"); } catch (e2) {}
    }
  }

  function sideSel(host, name) {
    const side = document.getElementById("ts-side");
    if (!side) return;
    side.querySelectorAll(".ts-seg").forEach((el) => {
      const on = el.dataset.host === host && el.dataset.name === name;
      el.classList.toggle("on", on);
    });
  }

  function tsSearch() {
    const qEl = document.getElementById("ts-q");
    const qstat = document.getElementById("ts-qstat") || document.getElementById("ts-count");
    if (!qEl || !tsTerm) return;
    const q = qEl.value.trim();
    tsMarks = [];
    tsMi = 0;
    try { tsTerm.clearSelection(); } catch (e) {}
    if (!q) return;
    const buf = tsTerm.buffer.active;
    const ql = q.toLowerCase();
    for (let i = 0; i < buf.length; i++) {
      const line = buf.getLine(i);
      if (line && line.translateToString(true).toLowerCase().includes(ql)) tsMarks.push(i);
    }
    if (!tsMarks.length) {
      if (qstat) qstat.textContent = "无匹配";
      return;
    }
    tsGoto(0);
  }

  function tsGoto(idx) {
    const count = document.getElementById("ts-count");
    if (!tsMarks.length || !tsTerm) return;
    tsMi = ((idx % tsMarks.length) + tsMarks.length) % tsMarks.length;
    const line = tsMarks[tsMi];
    try {
      tsTerm.scrollToLine(line);
      tsTerm.selectLines(line, line);
    } catch (e) {}
    if (count) count.textContent = "命中 " + tsMarks.length + " 处 · 第 " + (tsMi + 1) + " 处";
  }

  async function tsExport() {
    if (!tsCur.name) return;
    try {
      const r = await fetch("/api/termsnap/text?host=" + encodeURIComponent(tsCur.host) + "&name=" + encodeURIComponent(tsCur.name));
      const j = await r.json();
      if (!j.ok) throw new Error(j.message || "导出失败");
      const blob = new Blob([j.text], { type: "text/plain;charset=utf-8" });
      const a = document.createElement("a");
      a.href = URL.createObjectURL(blob);
      a.download = tsLabel(tsCur.host) + "-" + tsCur.name.replace(".snap", "") + ".txt";
      a.click();
      setTimeout(() => URL.revokeObjectURL(a.href), 3000);
    } catch (e) {
      if (window.Status && Status.toast) Status.toast("导出失败", e.message, "err");
    }
  }

  async function tsClean() {
    try {
      const r = await fetch("/api/termsnap/cleanup", { method: "POST" });
      const j = await r.json();
      if (window.Status && Status.toast) {
        Status.toast("终端快照清理", "已删除 " + ((j.data && j.data.removed) || 0) + " 个过期/超限段", "ok");
      }
      termsnapLoad(tsCur.name ? tsCur : null);
    } catch (e) {
      if (window.Status && Status.toast) Status.toast("清理失败", e.message, "err");
    }
  }

  function bindTermsnap() {
    const q = document.getElementById("ts-q");
    const jump = document.getElementById("ts-jump");
    const next = document.getElementById("ts-next");
    const exp = document.getElementById("ts-export");
    const clean = document.getElementById("ts-clean");
    const en = document.getElementById("ts-en");
    if (!q || q.dataset.bound) return;
    q.dataset.bound = "1";
    q.addEventListener("keydown", (e) => { if (e.key === "Enter") tsSearch(); });
    jump.dataset.bound = "1"; jump.addEventListener("click", tsSearch);
    next.dataset.bound = "1"; next.addEventListener("click", () => tsGoto(tsMi + 1));
    exp.dataset.bound = "1"; exp.addEventListener("click", tsExport);
    clean.dataset.bound = "1"; clean.addEventListener("click", tsClean);
    en.dataset.bound = "1";
    en.addEventListener("change", async () => {
      try {
        await fetch("/api/termsnap/toggle", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ enabled: en.checked }),
        });
        if (window.Status && Status.toast) {
          Status.toast("终端快照", en.checked ? "已开启记录（新会话生效）" : "已暂停记录（进行中的段不受影响）", "ok");
        }
      } catch (e) { en.checked = !en.checked; }
    });
    termsnapLoad(null);
  }

  function rebind() {
    // ---- 终端快照模块（v2.22）----
    bindTermsnap();
    // ---- 快照模块 ----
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
    // ---- bcache 模块 ----
    const unloadBtn = document.getElementById("bcache-unload");
    if (unloadBtn && !unloadBtn.dataset.bound) {
      unloadBtn.dataset.bound = "1";
      unloadBtn.addEventListener("click", () => bcacheUnload());
    }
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
    btrfsBtn("btrfs-prog", () => btrfsStart("progressive"));
    btrfsBtn("btrfs-status-btn", () => { btrfsPoll(true); btrfsOverview(sid(), true); }); // v1.81：同时刷新总览
    btrfsBtn("btrfs-cancel", () => btrfsCancel());
    btrfsBtn("btrfs-full", () => btrfsFull());
    // v1.82：dusage 填写值实时记住，操作面板重绘（切换选中卷）后回填
    const dusageInput = document.getElementById("btrfs-dusage");
    if (dusageInput && !dusageInput.dataset.bound) {
      dusageInput.dataset.bound = "1";
      dusageInput.addEventListener("change", () => {
        const v = parseInt(dusageInput.value, 10);
        if (v >= 1 && v <= 100) ensureState(sid()).btrfs.dusageVal = v;
      });
    }
    // ---- 卷占用扫描模块（v2.00：统一走 bindVolScanButtons） ----
    bindVolScanButtons();
  }

  // 头部「返回模块列表」按钮（静态 DOM，绑定一次即可）
  if (headBack && !headBack.dataset.bound) {
    headBack.dataset.bound = "1";
    headBack.addEventListener("click", () => renderModuleList(sid()));
  }

  return { detect, renderForm, show, drop, renderModuleList };
})();

/* SFTP 文件传输面板 */
const SFTP = (() => {
  let sid = null;
  let path = "/";
  let items = [];
  let selected = null;
  let useShell = false;
  let shellHintSids = new Set(); // 已对哪些 sid 提示过「可开终端视图」
  // 按会话缓存文件列表状态：切换会话来回切时不重置、不白屏
  const sessionCache = {}; // sid -> { path, useShell, items }

  const listEl = document.getElementById("sftp-list");
  const pathEl = document.getElementById("sftp-path");
  const footEl = document.getElementById("sftp-foot");
  const shellViewCheck = document.getElementById("sftp-shell-view");

  // 拖拽上传：监听 dragenter/dragover/dragleave/drop
  ["dragenter", "dragover", "dragleave", "drop"].forEach((name) => {
    listEl.addEventListener(name, (e) => { e.preventDefault(); e.stopPropagation(); });
  });
  listEl.addEventListener("dragenter", () => listEl.classList.add("drag-over"));
  listEl.addEventListener("dragover", () => listEl.classList.add("drag-over"));
  listEl.addEventListener("dragleave", (e) => {
    if (!listEl.contains(e.relatedTarget)) listEl.classList.remove("drag-over");
  });
  listEl.addEventListener("drop", (e) => {
    listEl.classList.remove("drag-over");
    if (!sid) { Status.toast("提示", "请先选择一个已连接的会话", "info"); return; }
    const files = e.dataTransfer.files;
    if (!files || files.length === 0) return;
    if (files.length > 1) {
      Status.toast("提示", "暂不支持多文件同时拖拽上传，将上传第一个文件", "info");
    }
    SFTP.upload(files[0]);
  });

  function fmtSize(n) {
    if (n == null) return "-";
    if (n < 1024) return n + " B";
    if (n < 1024 * 1024) return (n / 1024).toFixed(1) + " KB";
    if (n < 1024 * 1024 * 1024) return (n / 1024 / 1024).toFixed(1) + " MB";
    return (n / 1024 / 1024 / 1024).toFixed(2) + " GB";
  }
  function fmtTime(t) {
    if (!t) return "-";
    const d = new Date(t * 1000);
    return d.toLocaleString();
  }

    async function load(p) {
    if (!sid) return;
    path = p || path;
    pathEl.value = path;
    footEl.textContent = "加载中…";
    try {
      const shellParam = useShell ? "&shell=1" : "";
      const r = await fetch(`/api/sftp/list?sid=${encodeURIComponent(sid)}&path=${encodeURIComponent(path)}${shellParam}`);
      const j = await r.json();
      if (!j.ok) throw new Error(j.message);
      items = j.data.items;
      selected = null;
      render();
      // 回写该会话的缓存（路径/视图/列表），供来回切换时恢复
      if (sid) sessionCache[sid] = { path, useShell, items: items.slice() };
      const viewLabel = useShell ? "（终端视图）" : "";
      footEl.textContent = `${items.length} 项 ${viewLabel}`;
      // 自动提醒：/ 下若缺少常见系统目录，很可能是 NAS 的 SFTP 被隔离
      if (!useShell && path === "/" && sid && !shellHintSids.has(sid)) {
        const sysDirs = ["bin", "etc", "usr", "lib", "dev", "proc", "sys", "tmp", "var", "root", "sbin"];
        const hasSys = items.some((it) => sysDirs.includes(it.name));
        if (!hasSys && items.length > 0) {
          shellHintSids.add(sid);
          Status.toast("目录视图不一致？", "SFTP 看到的 / 与终端不同，可尝试开启「终端视图」", "info");
        }
      }
    } catch (e) {
      // 若是因为未填密码导致终端视图不可用，自动回退到普通视图
      if (useShell && /需要密码/.test(e.message)) {
        useShell = false;
        if (shellViewCheck) shellViewCheck.checked = false;
        Status.toast("已切换普通视图", "终端视图需要密码，已回退到普通 SFTP（目录可能不同）", "info");
        return load(path);  // 用普通视图重试一次
      }
      // 若 SFTP 子系统不可用（后端未建立 SFTP 通道），自动切到终端视图重试
      if (!useShell && /SFTP 未就绪|SFTP 子系统|未提供 SFTP/.test(e.message)) {
        useShell = true;
        if (shellViewCheck) shellViewCheck.checked = true;
        Status.toast("SFTP 不可用", "已自动切换到终端视图（需密码）进行文件浏览/传输", "warn", 10000);
        return load(path);  // 用终端视图重试一次
      }
      footEl.textContent = "加载失败：" + e.message;
      Status.toast("SFTP 错误", e.message, "err");
    }
  }

  function render() {
    if (!sid) {
      listEl.innerHTML = '<div class="sftp-empty">请先在左侧选择一个已连接的会话。</div>';
      return;
    }
    if (!items.length) {
      listEl.innerHTML = '<div class="sftp-empty">空目录</div>';
      return;
    }
    listEl.innerHTML = "";
    items.forEach((it) => {
      const row = document.createElement("div");
      row.className = "sftp-row" + (it.is_dir ? " dir" : " file");
      row.dataset.name = it.name;
      row.innerHTML =
        `<span class="ic">${it.is_dir ? "📁" : "📄"}</span>` +
        `<span class="nm"></span>` +
        `<span class="sz">${it.is_dir ? "—" : fmtSize(it.size)}</span>` +
        `<span class="mt">${fmtTime(it.mtime)}</span>`;
      row.querySelector(".nm").textContent = it.name;
      row.addEventListener("click", () => {
        document.querySelectorAll(".sftp-row.selected").forEach((e) => e.classList.remove("selected"));
        row.classList.add("selected");
        selected = it.name;
      });
      row.addEventListener("dblclick", () => {
        if (it.is_dir) load((path.replace(/\/$/, "")) + "/" + it.name);
      });
      // 文件支持拖拽下载：WebView2 不支持把文件原生拖出到 Windows 资源管理器，
      // 因此统一改为「拖出文件行 → 释放时弹出另存为对话框」下载该文件。
      if (!it.is_dir) {
        row.draggable = true;
        row.title = "拖动文件即可下载（弹出保存对话框选择本地位置）";
        row.addEventListener("dragstart", (e) => {
          selected = it.name;  // 提前选中，dragend 的 download 会用到
          try {
            e.dataTransfer.setData("text/plain", it.name);
          } catch (e) {}
          e.dataTransfer.effectAllowed = "copy";
        });
        row.addEventListener("dragend", () => {
          // 从文件行拖出即视为「想下载」，直接弹出保存对话框
          SFTP.download();
        });
      }
      listEl.appendChild(row);
    });
  }

  function open(s, opts) {
    sid = s;
    const cached = sessionCache[s];
    if (cached) {
      // 该会话之前打开过：恢复到上次停留的目录与视图，并即时渲染缓存列表（不白屏）
      path = cached.path || "/";
      useShell = cached.useShell !== false;
      items = cached.items ? cached.items.slice() : [];
      if (shellViewCheck) shellViewCheck.checked = useShell;
      selected = null;
      render();
      footEl.textContent = "恢复中…";
      // 后台静默刷新，拿到最新列表
      load(path);
    } else {
      // 首次打开：默认开启「终端视图」，使文件面板与 sudo -i 终端看到的是同一套 root 文件系统。
      // v1.48：root 账号直登的会话默认改用普通 SFTP 视图——root 无需 sudo 提权，
      // 且终端视图的 find -printf 在旧系统（UGOS，BusyBox find）上不支持会报错。
      useShell = !(opts && opts.defaultShellView === false);
      if (shellViewCheck) shellViewCheck.checked = useShell;
      load("/");
    }
  }
  // v1.97：停止 SFTP 通道（优雅 exit，SSH 连接保持；停止后给出「连接 SFTP」重连入口）
  async function stopSftp() {
    footEl.textContent = "SFTP 停止中…";
    try {
      const r = await fetch("/api/sessions/" + encodeURIComponent(sid) + "/sftp-stop", { method: "POST" });
      const j = await r.json();
      if (!j.ok) throw new Error(j.message);
      listEl.innerHTML = '<div class="sftp-empty">SFTP 通道已停止（终端连接保持）。</div>'
        + '<div class="sftp-empty"><button class="btn btn-sm" id="sftp-manual-connect">🔌 连接 SFTP</button></div>';
      footEl.textContent = "SFTP 已停止 — 重新连接可随时恢复";
      const btn = document.getElementById("sftp-manual-connect");
      if (btn) btn.addEventListener("click", async () => {
        footEl.textContent = "SFTP 连接中…";
        try {
          await fetch("/api/sessions/" + encodeURIComponent(sid) + "/sftp-enable", { method: "POST" });
          open(sid, {});
        } catch (e) {
          footEl.textContent = "SFTP 连接失败：" + (e.message || e);
        }
      });
      if (window.Status) Status.toast("SFTP 已停止", "终端连接保持，可随时重新连接", "ok");
    } catch (e) {
      footEl.textContent = "SFTP 停止失败：" + (e.message || e);
      if (window.Status) Status.toast("SFTP 停止失败", e.message || String(e), "err");
    }
  }

  function setSid(s) { sid = s; }
  function refresh() { load(path); }
  function updir() {
    if (path === "/") return;
    const parts = path.replace(/\/$/, "").split("/");
    parts.pop();
    load((parts.join("/") || "/"));
  }
  function goto() { load(pathEl.value.trim() || "/"); }

  async function mkdir() {
    const name = prompt("新建文件夹名称：");
    if (!name) return;
    const full = (path.replace(/\/$/, "")) + "/" + name;
    footEl.textContent = "创建中…";
    const shellParam = useShell ? "&shell=1" : "";
    try {
      const r = await fetch(`/api/sftp/mkdir?sid=${encodeURIComponent(sid)}&path=${encodeURIComponent(full)}${shellParam}`, { method: "POST" });
      const j = await r.json();
      if (!j.ok) throw new Error(j.message);
      Status.toast("成功", "已创建 " + full, "ok");
      load(path);
    } catch (e) {
      Status.toast("创建失败", e.message, "err");
      footEl.textContent = "创建失败：" + e.message;
    }
  }

  function pickFile() {
    document.getElementById("sftp-file").click();
  }

  // 上传状态（单文件顺序上传）
  let uploadCtrl = null; // { upload_id, controller }

  async function doUpload(file) {
    if (!file || !sid) return;
    const MAX_UPLOAD_SIZE = 256 * 1024 * 1024; // 256 MB
    if (file.size > MAX_UPLOAD_SIZE) {
      Status.toast("文件过大", `暂不支持单次上传超过 ${fmtSize(MAX_UPLOAD_SIZE)} 的文件，请改用其他方式传输。`, "err");
      footEl.textContent = "已取消上传：文件超过 " + fmtSize(MAX_UPLOAD_SIZE);
      return;
    }
    const full = (path.replace(/\/$/, "")) + "/" + file.name;
    const shellParam = useShell ? "&shell=1" : "";

    // 显示进度条
    const progEl = document.getElementById("sftp-progress");
    const nameEl = document.getElementById("sp-name");
    const fillEl = document.getElementById("sp-fill");
    const infoEl = document.getElementById("sp-info");
    progEl.hidden = false;
    nameEl.textContent = "上传中… " + file.name;
    fillEl.style.width = "0%";
    infoEl.textContent = "0%";

    // 1) 申请上传任务 id（用于取消）
    let uploadId = "";
    try {
      const b = await fetch("/api/sftp/upload/begin", { method: "POST" });
      const bj = await b.json();
      if (bj.ok) uploadId = bj.data.upload_id;
    } catch (e) { /* 忽略，取消功能不可用 */ }

    const controller = new AbortController();
    uploadCtrl = { upload_id: uploadId, controller };

    // 取消按钮
    document.getElementById("sp-cancel").onclick = async () => {
      controller.abort();
      if (uploadId) {
        try {
          await fetch(`/api/sftp/upload/cancel?upload_id=${encodeURIComponent(uploadId)}`, { method: "POST" });
        } catch (e) {}
      }
      progEl.hidden = true;
      footEl.textContent = "已取消上传：" + file.name;
      Status.toast("已取消", "上传已取消：" + file.name, "info");
      uploadCtrl = null;
    };

    // 读取整个文件并直接作为二进制流上传（避免 FormData 的 multipart boundary 污染文件内容）
    const buf = await file.arrayBuffer();
    try {
      const url =
        `/api/sftp/upload?sid=${encodeURIComponent(sid)}&path=${encodeURIComponent(full)}${shellParam}` +
        (uploadId ? `&upload_id=${encodeURIComponent(uploadId)}` : "");
      const j = await new Promise((resolve, reject) => {
        const xhr = new XMLHttpRequest();
        xhr.open("POST", url);
        xhr.setRequestHeader("Content-Type", "application/octet-stream");
        xhr.responseType = "text";
        xhr.upload.onprogress = (e) => {
          if (e.lengthComputable) {
            const pct = Math.min(90, Math.round((e.loaded / e.total) * 100));
            fillEl.style.width = pct + "%";
            infoEl.textContent = pct + "%";
          }
        };
        xhr.onload = () => {
          if (xhr.status >= 200 && xhr.status < 300) {
            try {
              resolve(JSON.parse(xhr.responseText));
            } catch (err) {
              reject(new Error("服务器返回异常：" + xhr.responseText.slice(0, 200)));
            }
          } else {
            reject(new Error(`上传失败 (${xhr.status})：${xhr.statusText || "网络错误"}`));
          }
        };
        xhr.onerror = () => reject(new Error("网络错误，请检查连接"));
        xhr.onabort = () => reject(new Error("AbortError"));
        xhr.ontimeout = () => reject(new Error("请求超时"));
        controller.signal.addEventListener("abort", () => { xhr.abort(); });
        xhr.send(buf);
        // HTTP 数据已全部发给后端，进入后端写入阶段
        fillEl.style.width = "90%";
        infoEl.textContent = "服务器写入中…";
      });
      if (j.ok) {
        if (j.data && j.data.cancelled) {
          // 已被取消（后端返回）
          footEl.textContent = "已取消上传：" + file.name;
          Status.toast("已取消", "上传已取消：" + file.name, "info");
        } else {
          // 完成：进度推到 100%
          fillEl.style.width = "100%";
          infoEl.textContent = "100%";
          const savedAs = j.data && j.data.saved_as;
          if (j.data && j.data.renamed) {
            Status.toast("已上传（已重命名）", `同名文件已存在，实际保存为 ${savedAs}`, "info");
            footEl.textContent = `已上传 ${file.name} → ${savedAs}`;
          } else {
            Status.toast("成功", "已上传 " + file.name, "ok");
            footEl.textContent = "已上传 " + file.name;
          }
          load(path);
        }
      } else {
        throw new Error(j.message);
      }
    } catch (e) {
      if (e.message === "AbortError" || e.name === "AbortError") {
        // 前端已处理取消提示
      } else {
        Status.toast("上传失败", e.message, "err");
        footEl.textContent = "上传失败：" + e.message;
      }
    } finally {
      progEl.hidden = true;
      fillEl.style.width = "0%";
      if (uploadCtrl && uploadCtrl.upload_id === uploadId) uploadCtrl = null;
    }
  }

  async function upload(file) {
    await doUpload(file);
  }
  async function download() {
    if (!selected) { Status.toast("提示", "请先选中要下载的文件", "info"); return; }
    const it = items.find((x) => x.name === selected);
    if (!it || it.is_dir) { Status.toast("提示", "请选择文件（暂不支持整目录下载）", "info"); return; }
    const full = (path.replace(/\/$/, "")) + "/" + it.name;

    // 先由 pywebview 在主线程弹出系统「另存为」对话框，避免后端线程弹窗失败
    let localPath = "";
    try {
      if (window.pywebview?.api?.pick_save_path) {
        localPath = await window.pywebview.api.pick_save_path(it.name);
      }
    } catch (e) {
      Status.toast("下载失败", e.message || "无法打开保存对话框", "err");
      footEl.textContent = "下载失败：" + (e.message || "无法打开保存对话框");
      return;
    }
    if (!localPath) { footEl.textContent = "下载已取消"; return; }

    footEl.textContent = "下载中… " + it.name;
    try {
      const r = await fetch("/api/sftp/download-to", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ sid, path: full, shell: useShell ? "1" : "0", local_path: localPath }),
      });
      const j = await r.json();
      if (!j.ok) throw new Error(j.message || "下载失败");
      Status.toast("成功", `已下载 ${it.name}\n保存位置：${j.data.path}`, "ok", 5000);
      footEl.textContent = "已下载到 " + j.data.path;
    } catch (e) {
      Status.toast("下载失败", e.message, "err");
      footEl.textContent = "下载失败：" + e.message;
    }
  }

  function setShellView(on) {
    useShell = !!on;
    // 同步更新该会话缓存里的视图设置，避免来回切换后丢失
    if (sid && sessionCache[sid]) sessionCache[sid].useShell = useShell;
    if (sid) load(path);
  }

  return { open, setSid, refresh, updir, goto, mkdir, pickFile, upload, download, setShellView, stopSftp };
})();

document.getElementById("sftp-refresh").addEventListener("click", () => SFTP.refresh());
document.getElementById("sftp-stop").addEventListener("click", () => SFTP.stopSftp());
document.getElementById("sftp-updir").addEventListener("click", () => SFTP.updir());
document.getElementById("sftp-goto").addEventListener("click", () => SFTP.goto());
document.getElementById("sftp-mkdir").addEventListener("click", () => SFTP.mkdir());
document.getElementById("sftp-up").addEventListener("click", () => SFTP.pickFile());
document.getElementById("sftp-down").addEventListener("click", () => SFTP.download());
document.getElementById("sftp-file").addEventListener("change", (e) => {
  const f = e.target.files[0];
  SFTP.upload(f);
  e.target.value = "";
});
const shellViewCheckEl = document.getElementById("sftp-shell-view");
if (shellViewCheckEl) {
  shellViewCheckEl.addEventListener("change", (e) => {
    SFTP.setShellView(e.target.checked);
  });
}


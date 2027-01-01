/* SSH 直连文件传输面板 */
const RemoteFiles = (() => {
  const states = new Map();
  let active = null, picker = null;
  const info = sid => window.__toolSessionInfo?.(sid) || {};
  const valid = s => !!s && states.get(s.sid) === s && (info(s.sid).toolToken || '') === s.token;
  const visible = s => valid(s) && active === s;
  const params = (s, extra = {}) => new URLSearchParams({sid:s.sid, token:s.token, ...extra});
  const fullPath = (s, name) => s.path.replace(/\/$/, '') + '/' + name;
  const current = s => visible(s) && !s.loading && s.ready;

  const listEl = document.getElementById("files-list");
  const pathEl = document.getElementById("files-path");
  const footEl = document.getElementById("files-foot");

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
    if (!current(active)) { Status.toast('提示', '请先打开可用目录', 'info'); return; }
    const files = e.dataTransfer.files;
    if (!files || files.length === 0) return;
    if (files.length > 1) {
      Status.toast("提示", "暂不支持多文件同时拖拽上传，将上传第一个文件", "info");
    }
    RemoteFiles.upload(files[0]);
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

  async function api(url, options = {}) {
    const r = await fetch(url, options);
    const text = await r.text();
    let j;
    try { j = JSON.parse(text); } catch { throw new Error(text || '连接已中断'); }
    if (!j.ok) throw new Error(j.message || '操作失败');
    return j.data;
  }

  function paintProgress() {
    const job = active?.job;
    document.getElementById('files-progress').hidden = !job;
    if (!job) return;
    document.getElementById('sp-name').textContent = (job.cancelled?'正在取消… ':job.download?'下载中… ':'上传中… ') + job.file.name;
    const pct = job.file.size ? Math.min(99,Math.floor(job.written * 100 / job.file.size)) : 0;
    const fill = document.getElementById('sp-fill');
    fill.parentElement.hidden = !!job.file.batch;
    fill.style.width = pct + '%';
    document.getElementById('sp-info').textContent = job.file.batch ?
      `已下载 ${fmtSize(job.written)} · 已接收 ${job.files || 0} 个文件` : `${fmtSize(job.written)} / ${fmtSize(job.file.size)} · ${job.written === job.file.size ? '正在确认…' : pct + '%'}`;
    document.getElementById('sp-cancel').disabled = !!job.cancelled;
    document.getElementById('sp-cancel').onclick = job.cancel;
  }

  function paintFoot(s) {
    const count = s?.selected.size || 0;
    footEl.textContent = (count && !s.loading ? `已选 ${count} 项 · ` : '') + (s?.message || '');
  }

  function paint(redraw=true) {
    const s = active;
    document.getElementById('files-owner').textContent = s ? info(s.sid).host || info(s.sid).name || '' : '';
    pathEl.value = s?.requested || s?.path || '';
    paintFoot(s);
    for (const id of ['files-mkdir','files-up','files-down']) document.getElementById(id).disabled = !current(s);
    paintProgress();
    if (redraw) render();
  }

  async function load(path, s = active) {
    if (!valid(s)) return;
    path ||= s.path;
    const sequence = ++s.sequence;
    s.dialog = null;
    // A selection and its range anchor belong to one directory, not to its history.
    if (path !== s.path) {
      s.selected.clear();
      s.anchor = null;
    }
    s.request?.abort();
    const controller = s.request = new AbortController();
    const latest = () => valid(s) && sequence === s.sequence;
    s.loading = true; s.requested = path; s.message = '加载中…';
    if (visible(s)) paint(!s.ready || path !== s.path);
    try {
      const data = await api('/api/files/list?' + params(s,{path}), {signal:controller.signal});
      if (!latest()) return;
      if (path !== s.path) s.scroll = 0;
      else if (s.selected.size) {
        s.selected = new Set(data.items.filter(it=>s.selected.has(it.name)).map(it=>it.name));
        if (!s.selected.size || !data.items.some(it=>it.name === s.anchor)) s.anchor = null;
      }
      const label = info(s.sid).fileSudo ? 'SSH 直连（sudo）' : 'SSH 直连';
      Object.assign(s,{path,items:data.items,ready:true,message:`${data.items.length} 项 · ${label}`});
    } catch (e) {
      if (!latest()) return;
      s.message = '加载失败：' + e.message;
      if (visible(s)) Status.toast('目录加载失败',e.message,'err');
    } finally {
      if (latest()) {
        Object.assign(s,{loading:false,requested:null,request:null});
        if (visible(s)) paint();
      }
    }
  }

  function selectRow(s, index, event = {}) {
    const name = s.items[index].name;
    const additive = event.ctrlKey || event.metaKey;
    const anchor = event.shiftKey ? s.items.findIndex(it=>it.name === s.anchor) : -1;
    if (!additive) s.selected.clear();
    if (anchor >= 0) {
      // Use the entire directory, not just the rows mounted by the virtual list.
      for (let i = Math.min(anchor,index); i <= Math.max(anchor,index); i++) s.selected.add(s.items[i].name);
    } else {
      if (additive && s.selected.has(name)) s.selected.delete(name);
      else s.selected.add(name);
      s.anchor = s.selected.size ? name : null;
    }
    s.dialog = null;
    listEl.querySelectorAll('.files-row').forEach(row => row.classList.toggle('selected',s.selected.has(row.dataset.name)));
    paintFoot(s);
  }

  const ROW_HEIGHT = 38;
  let repaintId, renderedList, renderedStart;
  listEl.addEventListener('scroll', () => {
    if (!active?.ready || active.loading || renderedList !== active.items) return;
    active.scroll = listEl.scrollTop;
    if (active.items.length <= 150 || repaintId) return;
    repaintId = requestAnimationFrame(()=>{repaintId=0;if(active?.items===renderedList)render(true);});
  });
  function render(scrolling=false) {
    const s = active;
    if (!s) {
      listEl.innerHTML = '<div class="files-empty">请先在左侧选择一个已连接的会话。</div>';
      return;
    }
    if (!s.ready || (s.loading && s.requested !== s.path)) {
      listEl.textContent = s.loading ? '加载中…' : s.message;
      return;
    }
    if (!s.items.length) {
      listEl.innerHTML = '<div class="files-empty">空目录</div>';
      return;
    }
    const virtual = s.items.length > 150, height = listEl.clientHeight || 600;
    const top = Math.min(s.scroll || 0,Math.max(0,s.items.length*ROW_HEIGHT-height));
    const start = virtual ? Math.max(0,Math.floor(top/ROW_HEIGHT)-10) : 0;
    if (scrolling && renderedStart === start && renderedList === s.items) return;
    renderedStart = start; renderedList = s.items;
    const end = virtual ? Math.min(s.items.length,start+Math.ceil(height/ROW_HEIGHT)+22) : s.items.length;
    const frag = document.createDocumentFragment();
    const spacer = n => {if(n){const el=document.createElement('div');el.style.height=n*ROW_HEIGHT+'px';frag.append(el);}};
    spacer(start);
    s.items.slice(start,end).forEach((it, offset) => {
      const row = document.createElement("div");
      row.className = "files-row" + (it.is_dir ? " dir" : " file");
      row.dataset.name = it.name;
      row.classList.toggle('selected',s.selected.has(it.name));
      row.innerHTML =
        `<span class="ic"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="${it.is_dir?'M2 5h8l2 3h10v12H2zM2 10h20':'M5 2h9l5 5v15H5zM14 2v6h5M8 12h8M8 16h6'}"/></svg></span>` +
        `<span class="nm"></span>` +
        `<span class="sz">${it.is_dir ? "—" : fmtSize(it.size)}</span>` +
        `<span class="mt">${fmtTime(it.mtime)}</span>`;
      row.querySelector(".nm").textContent = it.name;
      const live = () => current(s) && row.parentNode === listEl;
      row.addEventListener('click', e => { if (live()) selectRow(s, start + offset, e); });
      row.addEventListener('dblclick', e => {
        if (live() && it.is_dir && !e.shiftKey && !e.ctrlKey && !e.metaKey) load(fullPath(s,it.name));
      });
      // WebView2 不能直接拖出到资源管理器，拖动已选文件时保留多选并只弹一次保存对话框。
      if (!it.is_dir) {
        row.draggable = true;
        row.title = "拖动文件即可下载（弹出保存对话框选择本地位置）";
        row.addEventListener("dragstart", (e) => {
          if (!live()) { e.preventDefault(); return; }
          if (!s.selected.has(it.name)) selectRow(s, start + offset);
          try {
            e.dataTransfer.setData("text/plain", it.name);
          } catch (e) {}
          e.dataTransfer.effectAllowed = "copy";
        });
        row.addEventListener("dragend", () => {
          // 从文件行拖出即视为「想下载」，直接弹出保存对话框
          if (current(s) && s.selected.has(it.name)) RemoteFiles.download();
        });
      }
      row.title = `${it.name} · ${fmtTime(it.mtime)}${row.title?' · '+row.title:''}`;
      frag.append(row);
    });
    spacer(s.items.length-end); listEl.replaceChildren(frag); listEl.scrollTop=top;
  }

  function drop(sid) {
    const s = states.get(sid);
    if (!s) return;
    states.delete(sid);
    s.request?.abort();
    s.job?.cancel();
    if (active === s) setSid(null);
  }

  function setSid(sid) {
    renderedList = null;
    if (active && active.sid !== sid) active.dialog = null;
    active = states.get(sid) || null;
    paint();
  }

  function open(sid) {
    const token = info(sid).toolToken || '';
    if (states.get(sid)?.token !== token) drop(sid);
    if (!states.has(sid)) states.set(sid,{sid,token,path:'/',items:[],sequence:0,selected:new Set()});
    if (active !== states.get(sid)) setSid(sid);
    if (document.getElementById('body-files').hidden) return;
    if (!active.loading && (!active.ready || active.dirty)) { active.dirty = false; load(active.path); }
    else if (active.ready && active.items.length > 150) render();
  }

  function notify(s,title,message,kind) {
    if (!valid(s)) return;
    s.message = message;
    if (visible(s)) { paintFoot(s); Status.toast(title,message,kind); }
  }
  function refresh() { if (active) load(active.path); }
  function updir() { if (active && active.path !== '/') load(active.path.replace(/\/?[^/]+\/?$/, '') || '/'); }
  function goto() { if (active) load(pathEl.value.trim() || '/'); }
  async function mkdir() {
    const s = active;
    if (!current(s)) return;
    const name = prompt('新建文件夹名称：');
    if (!name || !current(s)) return;
    const target = {path:fullPath(s,name)};
    try {
      await api('/api/files/mkdir?' + params(s,target),{method:'POST'});
      notify(s,'成功','已创建 ' + target.path,'ok');
      if (valid(s) && !s.loading) load(s.path,s);
    } catch(e) { notify(s,'创建失败',e.message,'err'); }
  }

  function pickFile() {
    if (!current(active)) return;
    picker = {s:active,sequence:active.sequence};
    document.getElementById('files-file').click();
  }
  function picked(file) {
    const owner = picker; picker = null;
    if (owner && current(owner.s) && owner.s.sequence === owner.sequence) upload(file);
  }

  function outcome(s, title, message, kind) {
    if (visible(s) && !document.getElementById('body-files').hidden) Status.toast(title,message,kind);
  }
  async function upload(file) {
    const s = active;
    if (!file || !current(s)) return;
    if (s.job) return Status.toast('上传中','请等待当前文件上传完成','info');
    if (file.size > 256 * 1024 * 1024) return notify(s,'文件过大','暂不支持单次上传超过 256 MB 的文件','err');
    const target = {path:fullPath(s,file.name)};
    return transfer(s,file,target);
  }
  async function transfer(s,file,target,local=null) {
    const download = !!local, label = download ? '下载' : '上传';
    const destination = {path:s.path};
    const job = s.job = {file, written:0, download, controller:new AbortController()};
    const url = part => '/api/files/upload' + part + '?' + params(s,{...(download ? {} : target),upload_id:job.id || ''});
    const cancelRemote = () => api(url('/cancel'),{method:'POST'}).catch(()=>{});
    job.cancel = () => {
      if (job.cancelled || s.job !== job) return;
      job.cancelled = true;
      if (job.id) cancelRemote();
      // A request to cancel can race a completed rename. Wait for the transfer's
      // final reply, and never report cancellation on a transport error alone.
      if (job.id) job.deadline = setTimeout(()=>job.controller.abort(), 15000);
      if (visible(s)) paintProgress();
    };
    const poll = async () => {
      if (job.cancelled || s.job !== job || !valid(s)) return;
      try {
        const data = await api(url('/progress'),{signal:job.controller.signal});
        job.written = data.written; job.files = data.files;
        if (visible(s) && s.job === job && !job.cancelled) paintProgress();
      } catch { /* Completion and cancellation also retire the progress record. */ }
      if (s.job === job && !job.cancelled) job.timer = setTimeout(poll,600);
    };
    paint(false);
    try {
      const creation = new AbortController();
      const timeout = setTimeout(() => creation.abort(), 15000);
      const begin = await api('/api/files/upload/begin?' + params(s,{direction:download?'download':'upload'}),{method:'POST',signal:creation.signal})
        .finally(() => clearTimeout(timeout));
      job.id = begin.upload_id;
      if (!job.id) throw new Error('无法创建传输任务');
      if (job.cancelled || !valid(s) || s.job !== job) {cancelRemote(); return;}
      job.timer = setTimeout(poll,500);
      const data = download ? await api('/api/files/download-to',{method:'POST',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({...target,local_path:local,download_id:job.id}),signal:job.controller.signal}) :
        await api(url(''),{method:'POST',body:file,signal:job.controller.signal,headers:{'Content-Type':'application/octet-stream'}});
      if (data.cancelled) {job.cancelled=true;return;}
      if (!valid(s) || s.job !== job) return;
      job.cancelled = false;
      if (download) {
        const skipped = data.skipped ? `，跳过 ${data.skipped} 个链接、特殊文件或挂载点` : '';
        const renamed = data.renamed ? `，${data.renamed} 项重名已另存` : '';
        const prefix = file.batch && data.files ? `已下载 ${data.files} 个文件到 ` : '已下载到 ';
        outcome(s,skipped?'下载完成（有跳过项）':'下载成功',prefix+data.path+renamed+skipped,skipped?'info':'ok');
        return;
      }
      const name = data.saved_as || file.name;
      const saved = destination.path.replace(/\/$/, '') + '/' + name;
      outcome(s,'上传成功',data.renamed ? `同名文件已存在，实际保存为 ${saved}` : '已上传 '+saved,'ok');
      if (s.path === destination.path) {
        if (!s.loading && visible(s) && !document.getElementById('body-files').hidden) load(s.path,s);
        else s.dirty = true;
      }
    } catch(e) {
      if (job.cancelled && job.id) {
        job.cancelled = false;
        outcome(s,'取消未确认',label+'取消结果未知，请核对 '+file.name,'err');
      } else if (!job.cancelled) {
        if (job.id) cancelRemote();
        outcome(s,label+'失败',label+'失败：'+e.message,'err');
      }
    } finally {
      if (job.cancelled) outcome(s,'已取消','已取消'+label+'：'+file.name,'info');
      clearTimeout(job.deadline); clearTimeout(job.timer);
      if (s.job === job) s.job = null;
      if (visible(s)) paint(false);
    }
  }

  async function download() {
    const s = active;
    if (!current(s)) return;
    if (s.job) return Status.toast('传输中','请等待当前传输完成','info');
    if (s.dialog) return;
    const items = s.items.filter(it=>s.selected.has(it.name));
    if (!items.length) return Status.toast('提示','请先选中要下载的文件或文件夹','info');
    const batch = items.length > 1 || items[0].is_dir;
    const file = batch ? {batch:true,name:items.length > 1 ? `已选的 ${items.length} 项` : items[0].name} : items[0];
    const target = {sid:s.sid, token:s.token, path:s.path};
    if (batch) target.items = items.map(it => ({name:it.name, directory:!!it.is_dir}));
    else target.path = fullPath(s,file.name);
    const sequence = s.sequence, dialog = s.dialog = {};
    const live = () => current(s) && sequence === s.sequence && s.dialog === dialog && !s.job;
    try {
      const bridge = window.pywebview?.api;
      const local = batch ? await bridge.pick_directory() : await bridge.pick_save_path(file.name);
      if (!live()) return;
      if (!local) { footEl.textContent = '下载已取消'; return; }
      s.dialog = null;
      await transfer(s,file,target,local);
    } catch(e) { if (live()) notify(s,'下载失败','下载失败：' + e.message,'err'); }
    finally { if (s.dialog === dialog) s.dialog = null; }
  }

  return {open, setSid, drop, refresh, updir, goto, mkdir, pickFile, picked, upload, download};
})();

document.getElementById("files-refresh").addEventListener("click", () => RemoteFiles.refresh());
document.getElementById("files-updir").addEventListener("click", () => RemoteFiles.updir());
document.getElementById("files-goto").addEventListener("click", () => RemoteFiles.goto());
document.getElementById("files-mkdir").addEventListener("click", () => RemoteFiles.mkdir());
document.getElementById("files-up").addEventListener("click", () => RemoteFiles.pickFile());
document.getElementById("files-down").addEventListener("click", () => RemoteFiles.download());
document.getElementById("files-file").addEventListener("change", (e) => {
  const f = e.target.files[0];
  RemoteFiles.picked(f);
  e.target.value = "";
});

/* SFTP 文件传输面板 */
const SFTP = (() => {
  const states = new Map();
  let active = null, picker = null;
  const info = sid => window.__toolSessionInfo?.(sid) || {};
  const valid = s => !!s && states.get(s.sid) === s && (info(s.sid).toolToken || '') === s.token;
  const visible = s => valid(s) && active === s;
  const params = (s, extra = {}) => new URLSearchParams({sid:s.sid, token:s.token, ...extra});
  const locationOf = s => ({path:s.path, shell:s.shell ? '1' : '0'});
  const fullPath = (s, name) => s.path.replace(/\/$/, '') + '/' + name;
  const current = s => visible(s) && !s.loading && s.ready;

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
    if (!current(active)) { Status.toast('提示', '请先打开可用目录', 'info'); return; }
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
    const recent = document.getElementById('sftp-recent'), last = active?.last;
    recent.hidden = !last;
    recent.querySelector('span').textContent = last ? `${last.time} · ${last.message}` : '';
    recent.className = last?.kind || '';
    const locate = document.getElementById('sp-locate');
    locate.hidden = !last?.target;
    const owner = active;
    locate.onclick = async () => {
      if (!current(owner) || !last?.target) return;
      const {path, shell, name} = last.target;
      await load(path,shell,owner);
      if (!current(owner) || owner.path !== path || owner.shell !== shell) return;
      const i = owner.items.findIndex(it=>it.name===name);
      if (i < 0) return Status.toast('未找到文件', name, 'info');
      owner.selected = name; owner.scroll = i * ROW_HEIGHT; render();
      listEl.querySelector('.selected')?.scrollIntoView({block:'nearest'});
    };
    document.getElementById('sftp-progress').hidden = !job;
    if (!job) return;
    document.getElementById('sp-name').textContent = (job.cancelled?'正在取消… ':job.download?'下载中… ':'上传中… ') + job.file.name;
    const pct = job.file.size ? Math.min(99,Math.floor(job.written * 100 / job.file.size)) : 0;
    document.getElementById('sp-fill').style.width = pct + '%';
    document.getElementById('sp-info').textContent = `${fmtSize(job.written)} / ${fmtSize(job.file.size)} · ${job.written === job.file.size ? '正在确认…' : pct + '%'}`;
    document.getElementById('sp-cancel').disabled = !!job.cancelled;
    document.getElementById('sp-cancel').onclick = job.cancel;
  }

  function paint(redraw=true) {
    const s = active;
    document.getElementById('sftp-owner').textContent = s ? info(s.sid).host || info(s.sid).name || '' : '';
    pathEl.value = s?.requested || s?.path || '';
    shellViewCheck.checked = !!(s?.requestedShell ?? s?.shell);
    footEl.textContent = s?.message || '';
    for (const id of ['sftp-mkdir','sftp-up','sftp-down']) document.getElementById(id).disabled = !current(s);
    paintProgress();
    if (redraw) render();
  }

  async function load(path, shell = active?.shell, s = active) {
    if (!valid(s)) return;
    path ||= s.path;
    const sequence = ++s.sequence;
    s.request?.abort();
    const controller = s.request = new AbortController();
    const latest = () => valid(s) && sequence === s.sequence;
    s.loading = true; s.requested = path; s.requestedShell = shell; s.message = '加载中…';
    if (visible(s)) paint(!s.ready || path !== s.path || shell !== s.shell);
    try {
      for (let attempt = 0; attempt < 2; ++attempt) {
        try {
          const data = await api('/api/sftp/list?' + params(s,{path,shell:shell?'1':'0'}), {signal:controller.signal});
          if (!latest()) return;
          if (path !== s.path || shell !== s.shell) s.scroll = 0;
          if (path !== s.path || shell !== s.shell || !data.items.some(it=>it.name===s.selected)) s.selected = null;
          Object.assign(s,{path,shell,items:data.items,ready:true,message:`${data.items.length} 项${shell?'（终端视图）':''}`});
          if (visible(s) && !shell && path === '/' && !s.hinted && s.items.length &&
              !s.items.some(it=>['bin','etc','usr','lib','dev','proc','sys','tmp','var','root','sbin'].includes(it.name))) {
            s.hinted = true;
            Status.toast('目录视图不一致？','SFTP 看到的 / 与终端不同，可尝试开启「终端视图」','info');
          }
          break;
        } catch (e) {
          if (!latest()) return;
          const unavailable = shell ? /需要密码/.test(e.message) : /SFTP 未就绪|SFTP 子系统|未提供 SFTP/.test(e.message);
          if (attempt || !unavailable) throw e;
          shell = !shell;
          if (visible(s)) Status.toast('切换文件视图',shell?'SFTP 不可用，尝试终端视图':'终端视图需要密码，尝试普通 SFTP','info');
        }
      }
    } catch (e) {
      if (!latest()) return;
      s.message = '加载失败：' + e.message;
      if (visible(s)) Status.toast('SFTP 错误',e.message,'err');
    } finally {
      if (latest()) {
        Object.assign(s,{loading:false,requested:null,requestedShell:null,request:null});
        if (visible(s)) paint();
      }
    }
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
      listEl.innerHTML = '<div class="sftp-empty">请先在左侧选择一个已连接的会话。</div>';
      return;
    }
    if (!s.ready || (s.loading && (s.requested !== s.path || s.requestedShell !== s.shell))) {
      listEl.textContent = s.loading ? '加载中…' : s.message;
      return;
    }
    if (!s.items.length) {
      listEl.innerHTML = '<div class="sftp-empty">空目录</div>';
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
    s.items.slice(start,end).forEach((it) => {
      const row = document.createElement("div");
      row.className = "sftp-row" + (it.is_dir ? " dir" : " file");
      row.dataset.name = it.name;
      row.classList.toggle('selected',s.selected===it.name);
      row.innerHTML =
        `<span class="ic"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="${it.is_dir?'M2 5h8l2 3h10v12H2zM2 10h20':'M5 2h9l5 5v15H5zM14 2v6h5M8 12h8M8 16h6'}"/></svg></span>` +
        `<span class="nm"></span>` +
        `<span class="sz">${it.is_dir ? "—" : fmtSize(it.size)}</span>` +
        `<span class="mt">${fmtTime(it.mtime)}</span>`;
      row.querySelector(".nm").textContent = it.name;
      const selectRow = () => {
        if (!current(s) || row.parentNode !== listEl) return false;
        listEl.querySelector('.sftp-row.selected')?.classList.remove('selected');
        row.classList.add('selected');
        s.selected = it.name;
        return true;
      };
      row.addEventListener("click", selectRow);
      row.addEventListener("dblclick", () => {
        if (current(s) && it.is_dir) load(fullPath(s,it.name));
      });
      // 文件支持拖拽下载：WebView2 不支持把文件原生拖出到 Windows 资源管理器，
      // 因此统一改为「拖出文件行 → 释放时弹出另存为对话框」下载该文件。
      if (!it.is_dir) {
        row.draggable = true;
        row.title = "拖动文件即可下载（弹出保存对话框选择本地位置）";
        row.addEventListener("dragstart", (e) => {
          if (!selectRow()) { e.preventDefault(); return; }
          try {
            e.dataTransfer.setData("text/plain", it.name);
          } catch (e) {}
          e.dataTransfer.effectAllowed = "copy";
        });
        row.addEventListener("dragend", () => {
          // 从文件行拖出即视为「想下载」，直接弹出保存对话框
          if (current(s) && s.selected === it.name) SFTP.download();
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
    document.querySelector('.file-more').open = false;
    renderedList = null;
    active = states.get(sid) || null;
    paint();
  }

  function open(sid, opts) {
    const token = info(sid).toolToken || '';
    if (states.get(sid)?.token !== token) drop(sid);
    if (!states.has(sid)) states.set(sid,{sid,token,path:'/',items:[],shell:opts?.defaultShellView !== false,sequence:0});
    if (active !== states.get(sid)) setSid(sid);
    if (document.getElementById('body-sftp').hidden) return;
    if (!active.loading && (!active.ready || active.dirty)) { active.dirty = false; load(active.path); }
    else if (active.ready && active.items.length > 150) render();
  }

  async function stopSftp() {
    const s = active;
    if (!valid(s) || s.stopping) return;
    s.stopping = true;
    footEl.textContent = 'SFTP 停止中…';
    try {
      await api(`/api/sessions/${encodeURIComponent(s.sid)}/sftp-stop?${params(s)}`,{method:'POST'});
      if (!valid(s)) return;
      const show = visible(s);
      drop(s.sid);
      window.dispatchEvent(new CustomEvent('sftpstopped',{detail:{sid:s.sid,token:s.token}}));
      if (show) Status.toast('SFTP 已停止','终端连接保持，可随时重新连接','ok');
    } catch(e) { notify(s,'SFTP 停止失败',e.message,'err'); }
    finally { s.stopping = false; }
  }

  function notify(s,title,message,kind) {
    if (!valid(s)) return;
    s.message = message;
    if (visible(s)) { footEl.textContent = message; Status.toast(title,message,kind); }
  }
  function refresh() { if (active) load(active.path); }
  function updir() { if (active && active.path !== '/') load(active.path.replace(/\/?[^/]+\/?$/, '') || '/'); }
  function goto() { if (active) load(pathEl.value.trim() || '/'); }
  function setShellView(on) { if (active) load(active.path, !!on); }

  async function mkdir() {
    const s = active;
    if (!current(s)) return;
    const name = prompt('新建文件夹名称：');
    if (!name || !current(s)) return;
    const target = {...locationOf(s),path:fullPath(s,name)};
    try {
      await api('/api/sftp/mkdir?' + params(s,target),{method:'POST'});
      notify(s,'成功','已创建 ' + target.path,'ok');
      if (valid(s) && !s.loading) load(s.path,s.shell,s);
    } catch(e) { notify(s,'创建失败',e.message,'err'); }
  }

  function pickFile() {
    if (!current(active)) return;
    picker = {s:active,sequence:active.sequence};
    document.getElementById('sftp-file').click();
  }
  function picked(file) {
    const owner = picker; picker = null;
    if (owner && current(owner.s) && owner.s.sequence === owner.sequence) upload(file);
  }

  function outcome(s, title, message, kind, target) {
    if (!valid(s)) return;
    s.last = {time:new Date().toLocaleTimeString(), message, kind, target};
    if (visible(s)) {paintProgress(); if (!document.getElementById('body-sftp').hidden) Status.toast(title,message,kind);}
  }
  async function upload(file) {
    const s = active;
    if (!file || !current(s)) return;
    if (s.job) return Status.toast('上传中','请等待当前文件上传完成','info');
    if (file.size > 256 * 1024 * 1024) return notify(s,'文件过大','暂不支持单次上传超过 256 MB 的文件','err');
    const target = {...locationOf(s),path:fullPath(s,file.name)};
    return transfer(s,file,target);
  }
  async function transfer(s,file,target,local=null) {
    const download = !!local, label = download ? '下载' : '上传';
    const destination = {path:s.path, shell:s.shell};
    const job = s.job = {file, written:0, download, controller:new AbortController()};
    const url = part => '/api/sftp/upload' + part + '?' + params(s,{...target,upload_id:job.id || ''});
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
        job.written = data.written;
        if (visible(s) && s.job === job && !job.cancelled) paintProgress();
      } catch { /* Completion and cancellation also retire the progress record. */ }
      if (s.job === job && !job.cancelled) job.timer = setTimeout(poll,600);
    };
    paintProgress();
    try {
      const creation = new AbortController();
      const timeout = setTimeout(() => creation.abort(), 15000);
      const begin = await api('/api/sftp/upload/begin?' + params(s,{direction:download?'download':'upload'}),{method:'POST',signal:creation.signal})
        .finally(() => clearTimeout(timeout));
      job.id = begin.upload_id;
      if (!job.id) throw new Error('无法创建传输任务');
      if (job.cancelled || !valid(s) || s.job !== job) {cancelRemote(); return;}
      job.timer = setTimeout(poll,500);
      const data = download ? await api('/api/sftp/download-to',{method:'POST',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({...target,local_path:local,download_id:job.id}),signal:job.controller.signal}) :
        await api(url(''),{method:'POST',body:file,signal:job.controller.signal,headers:{'Content-Type':'application/octet-stream'}});
      if (data.cancelled) {job.cancelled=true;return;}
      if (!valid(s) || s.job !== job) return;
      job.cancelled = false;
      if (download) {outcome(s,'下载成功','已下载到 '+data.path,'ok');return;}
      const name = data.saved_as || file.name;
      const saved = destination.path.replace(/\/$/, '') + '/' + name;
      outcome(s,'上传成功',data.renamed ? `同名文件已存在，实际保存为 ${saved}` : '已上传 '+saved,'ok',{...destination,name});
      if (s.path === destination.path && s.shell === destination.shell) {
        if (!s.loading && visible(s) && !document.getElementById('body-sftp').hidden) load(s.path,s.shell,s);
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
      if (visible(s)) paintProgress();
    }
  }

  async function download() {
    const s = active;
    if (!current(s)) return;
    const it = s.items.find(x=>x.name===s.selected);
    if (s.job) return Status.toast('传输中','请等待当前传输完成','info');
    if (!it || it.is_dir) return Status.toast('提示','请先选中要下载的文件','info');
    const sequence = s.sequence;
    const target = {sid:s.sid, token:s.token, ...locationOf(s), path:fullPath(s,it.name)};
    try {
      const local = await window.pywebview?.api?.pick_save_path?.(it.name);
      if (!current(s) || sequence !== s.sequence) return;
      if (!local) { if (visible(s)) footEl.textContent = '下载已取消'; return; }
      if (!s.job) await transfer(s,it,target,local);
    } catch(e) { notify(s,'下载失败','下载失败：' + e.message,'err'); }
  }

  document.addEventListener('click', e => {
    if (!e.target.closest('.file-more summary')) document.querySelector('.file-more').open = false;
  });
  return {open, setSid, drop, refresh, updir, goto, mkdir, pickFile, picked, upload, download, setShellView, stopSftp};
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
  SFTP.picked(f);
  e.target.value = "";
});
const shellViewCheckEl = document.getElementById("sftp-shell-view");
if (shellViewCheckEl) {
  shellViewCheckEl.addEventListener("change", (e) => {
    SFTP.setShellView(e.target.checked);
  });
}


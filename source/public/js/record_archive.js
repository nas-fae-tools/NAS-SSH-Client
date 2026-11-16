/* v2.24: private recording archive; no passwords in status responses or UI logs. */
window.RecordArchive = (() => {
  const el = id => document.getElementById('archive-' + id);
  const modal = el('modal');
  let timer = null, busy = false, loading = false, generation = 0;
  async function api(action = '', body) {
    const r = await fetch('/api/termsnap/archive' + action, body === undefined ? {} : {
      method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)
    });
    const j = await r.json();
    if (!j.ok) throw new Error(j.message || 'NAS 备份请求失败');
    return j.data;
  }
  function status(message, error = false) {
    el('status').textContent = message;
    el('status').classList.toggle('archive-error', error);
  }
  function render(data, form) {
    const cfg = data.config || {};
    if (form) {
      el('host').value = cfg.host || ''; el('port').value = cfg.port || 22;
      el('user').value = cfg.username || ''; el('path').value = cfg.path || '';
      el('enabled').checked = !!cfg.enabled; el('password').value = '';
      el('password').placeholder = cfg.password_saved ? '密码已加密保存，留空不变' : '请输入 NAS 密码';
      el('fingerprint').textContent = cfg.fingerprint ? '已锁定主机指纹：' + cfg.fingerprint : '';
    }
    if (!busy) status(data.busy ? `${data.busy.phase} · ${data.busy.name}` :
      data.error ? '备份未完成，将重试：' + data.error :
      data.offline ? data.offline :
      `${cfg.enabled ? '自动备份已开启' : '自动备份已暂停'} · 已保存 ${data.backed_up || 0} 个记录副本 · 待传队列 ${data.queued || 0}`, !!data.error);
    el('recent').replaceChildren();
    for (const row of data.records || []) {
      const div = document.createElement('div'); div.className = 'archive-record';
      const title = document.createElement('strong'); title.textContent = row.name;
      const detail = document.createElement('div');
      detail.textContent = (row.error ? '待重试：' + row.error : row.waiting_network ? '已保留本地记录，等待 NAS 恢复连接' : row.state || '') +
        '\nID: ' + row.record_id + (row.path ? '\n' + row.path : '');
      div.append(title, detail); el('recent').append(div);
    }
  }
  async function refresh(form = false) {
    if (loading) return;
    loading = true; const token = generation;
    try { const data = await api(); if (token === generation && modal.classList.contains('show')) render(data, form); }
    catch (e) { if (token === generation) status(e.message, true); }
    finally { loading = false; }
  }
  async function open() {
    generation++; modal.classList.add('show');
    await refresh(true);
    clearInterval(timer); timer = setInterval(() => refresh(), 2500);
  }
  function close() {
    generation++; modal.classList.remove('show'); clearInterval(timer); timer = null;
    el('password').value = '';
  }
  async function action(fn) {
    if (busy) return;
    busy = true; const token = generation;
    for (const id of ['save', 'upload-all', 'disable']) el(id).disabled = true;
    try { await fn(); }
    catch (e) { if (token === generation) status(e.message, true); }
    finally { busy = false; for (const id of ['save', 'upload-all', 'disable']) el(id).disabled = false; }
  }
  el('open').onclick = open; el('close').onclick = close;
  modal.addEventListener('mousedown', e => { if (e.target === modal) close(); });
  modal.addEventListener('keydown', e => { if (e.key === 'Escape') { e.stopPropagation(); close(); } });
  el('save').onclick = () => action(async () => {
    const body = {host: el('host').value, port: Number(el('port').value),
      username: el('user').value, password: el('password').value,
      path: el('path').value, enabled: el('enabled').checked};
    status('正在测试目录写入、原子替换和读回校验…');
    const cfg = await api('/configure', body); el('password').value = '';
    el('fingerprint').textContent = '已锁定主机指纹：' + cfg.fingerprint;
    status('连接与目录测试通过，配置已保存。');
  });
  el('upload-all').onclick = () => action(async () => {
    const r = await api('/upload', {}); status(`已加入 ${r.queued} 条待处理记录；记录中的会话将在断开后备份。`);
  });
  el('disable').onclick = () => action(async () => {
    status('正在等待当前任务结束并暂停…');
    await api('/disable', {}); el('enabled').checked = false; status('自动备份已暂停。');
  });
  async function upload(host, name) {
    try {
      await api('/upload', {host, name});
      if (window.Status) Status.toast('NAS 备份', '已加入上传队列，可在会话记录旁的 NAS 按钮查看进度。', 'ok');
    } catch (e) { if (window.Status) Status.toast('NAS 备份', e.message, 'err'); }
  }
  return {open, upload};
})();

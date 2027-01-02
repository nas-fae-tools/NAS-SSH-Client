/* Opening this panel only queries the selected SSH device. All remote work uses root. */
(() => {
  'use strict';
  const labels = {starting:'启动中',running:'运行中',stopping:'停止中',completed:'已完成',failed:'失败',stopped:'已停止',unknown:'状态未知'};
  const fields = ['name','command','log-path'];
  let modal, sid = '', binding = null, generation = 0, timer, controller;
  let snapshot = null, busy = false, draftId = '', tab = 'jobs', pending = null;
  const drafts = new Map();
  const $ = selector => modal.querySelector(selector);
  const open = () => modal?.classList.contains('show');
  const info = () => window.__toolSessionInfo?.(window.__currentSid) || {};
  function currentBinding() {
    const live=window.__toolSessionInfo?.(sid)||{};
    return binding&&window.__currentSid===sid&&live.status==='connected'&&!live.lightMode&&
      live.toolToken===binding.token&&live.host===binding.host&&String(live.port)===binding.port&&live.username===binding.username;
  }
  function invalidateView() {
    abort();snapshot=null;clearConfirmation();$('#bt-stop-confirm').hidden=true;setBusy(false);render();
    message('SSH 连接已变更，旧任务操作已取消，请刷新当前会话',true);
  }
  function ensureCurrent(owner=binding) {
    if(owner!==binding)return false;
    if(currentBinding())return true;
    invalidateView();return false;
  }
  const message = (text, bad = false) => {
    $('#bt-status').textContent = text;
    $('#bt-status').className = 'bt-status' + (bad ? ' bad' : '');
  };
  const stamp = value => value ? new Date(value * 1000).toLocaleString('zh-CN', {hour12:false}) : '—';
  function abort() { generation++; controller?.abort(); controller = null; clearTimeout(timer); }
  function clearConfirmation() { pending = null; $('#bt-start-confirm').hidden = true; }
  function saveDraft() {
    if(binding)drafts.set(binding.key,{values:fields.map(field=>$('#bt-'+field).value),id:draftId,token:binding.token});
  }
  function loadDraft() {
    const draft = drafts.get(binding?.key) || {};
    fields.forEach((field,index)=>$('#bt-'+field).value=draft.values?.[index] || '');
    draftId = draft.token===binding?.token ? draft.id || '' : '';
  }
  function consumeDraft(owner, task) {
    const draft = drafts.get(owner.key);
    // Only consume the exact submitted draft. A late reply must not erase a new
    // command typed after closing the panel or switching SSH sessions.
    if (!draft || draft.id !== task.id || draft.values[1] !== task.command) return;
    drafts.delete(owner.key);
    // Reconnecting clears the retry ID but can still be displaying this exact
    // saved draft. Edited fields save a new draft with no submitted ID above.
    if (binding?.key === owner.key && (draftId === task.id || !draftId) &&
        fields.every((field,index) => $('#bt-' + field).value === draft.values[index])) {
      fields.forEach(field => $('#bt-' + field).value = '');
      draftId = '';
      clearConfirmation();
    }
  }
  function setBusy(value) {
    busy = value;
    $('#bt-start').disabled = value || !currentBinding();
    $('#bt-refresh').disabled = value;
    $('#bt-clear-finished').disabled = value || !currentBinding() || !snapshot;
    fields.forEach(field=>$('#bt-'+field).disabled=value);
    for (const button of modal.querySelectorAll('[data-task-stop], [data-task-clear], #bt-start-confirm button'))
      button.disabled = value || button.dataset.taskClear!==undefined && button.dataset.clearable!=='true';
  }
  async function request(path = '', data, signal, accepted) {
    const owner=binding;
    if(!ensureCurrent(owner))throw new Error('连接已变更，请刷新任务列表');
    const headers = {'X-SSH-Tasks':'1', 'X-Tool-Token':owner.token || ''};
    const args = {sid:owner.sid, ...data};
    let url = '/api/background-tasks' + path;
    const options = {headers, signal};
    if (data === undefined) url += '?' + new URLSearchParams(args);
    else { options.method = 'POST'; headers['Content-Type'] = 'application/json'; options.body = JSON.stringify(args); }
    const response = await fetch(url, options);
    const result = await response.json();
    if (response.ok && result.ok) accepted?.(result.data, owner);
    if(owner!==binding||!ensureCurrent(owner))throw new Error('连接已变更，已忽略旧操作结果');
    if(result.code==='connection_changed')invalidateView();
    if (!response.ok || !result.ok) {
      const error = new Error(result.message || '后台任务操作失败');
      error.code = result.code; error.confirmation = result.confirmation; error.normalizedCommand = result.normalized_command; throw error;
    }
    return result.data;
  }
  function cell(row, value, cls = '') {
    const td = document.createElement('td'); td.textContent = value; if (cls) td.className = cls; row.append(td); return td;
  }
  function render() {
    const body = $('#bt-rows'); body.replaceChildren();
    const jobs = snapshot?.jobs || [], running = new Set(['starting','running','stopping']);
    const group = j => running.has(j.state) ? 'active' : ['failed','unknown'].includes(j.state) ? 'attention' : 'done';
    const order = ['active','attention','done'];
    const filter = $('#bt-filter');
    filter.hidden = tab!=='jobs';
    for (const opt of filter.options) opt.textContent = opt.dataset.label + ' · ' + jobs.filter(j=>!opt.value || group(j)===opt.value).length;
    const rows = tab === 'jobs' ? jobs.filter(j=>!filter.value || group(j)===filter.value).sort((a,b)=>order.indexOf(group(a))-order.indexOf(group(b))) : snapshot?.processes || [];
    $('#bt-head').innerHTML = tab === 'jobs' ? '<tr><th>任务 / 日志路径</th><th>状态</th><th>PID</th><th>操作</th></tr>' :
      '<tr><th>进程命令（只读）</th><th>状态</th><th>PID</th><th>进程组</th></tr>';
    for (const job of rows) {
      const owner=binding;
      const row = document.createElement('tr');
      if (tab === 'jobs') {
        row.dataset.job = job.id;
        const title = cell(row, '', 'bt-command-cell');
        title.title = '创建时间：' + stamp(job.created) + '\n工作目录：' + job.cwd + (job.error ? '\n' + job.error : '');
        const name = document.createElement('strong'); name.textContent = job.name;
        const command = document.createElement('code'); command.className='bt-command'; command.textContent = job.command; command.title=job.command;
        const path = document.createElement('code'); path.className='bt-log-path'; path.textContent=job.log_path || '无日志路径'; path.title=job.log_path || '';
        const when=document.createElement('small'); when.className='bt-when';when.textContent=stamp(job.created);
        title.append(name,when,command,path);
        if(job.error){const detail=document.createElement('div');detail.className='bt-failure';detail.textContent=job.error;title.append(detail);}
        const state=cell(row,(labels[job.state] || job.state)+(job.exit_code!=null?' ('+job.exit_code+')':''),'bt-state '+job.state);
        state.title=job.error || '';
        cell(row, job.pid || '—');
        const actions = cell(row, '', 'bt-actions');
        const copy = document.createElement('button'); copy.type='button'; copy.className='btn btn-sm'; copy.textContent='复制日志路径';
        copy.dataset.copyLog=job.id; copy.disabled=!job.log_path;
        copy.addEventListener('click',async()=>{
          if(!ensureCurrent(owner))return;
          const copied=await Status.copyText(job.log_path);
          Status.toast('后台任务',copied?'日志路径已复制':'复制失败，请手动复制：'+job.log_path,copied?'ok':'warn',3000);
        }); actions.append(copy);
        if (job.can_stop) {
          const stop=document.createElement('button');stop.type='button';stop.className='btn btn-sm';stop.dataset.taskStop=job.id;stop.disabled=busy;
          stop.textContent=job.state==='stopping'?'强制停止':'停止';stop.addEventListener('click',()=>confirmStop(job,owner));actions.append(stop);
        }
        const clear=document.createElement('button');clear.type='button';clear.className='btn btn-sm bt-clear-icon';
        clear.dataset.taskClear=job.id;clear.dataset.clearable=String(!!job.can_clear);clear.disabled=busy||!job.can_clear;
        clear.title=job.can_clear?'清理任务记录及默认 /tmp 日志（自定义日志保留）':'任务结束后可清理';
        clear.setAttribute('aria-label','清理任务“'+job.name+'”');
        clear.innerHTML='<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true"><path d="M3 6h18M9 6V3h6v3M5 6l1 15h12l1-15M10 10v7M14 10v7"/></svg>';
        clear.addEventListener('click',()=>clearTasks(job,owner));actions.append(clear);
      } else { cell(row,job.command,'bt-command-cell');cell(row,job.state);cell(row,job.pid);cell(row,job.pgid); }
      body.append(row);
    }
    if (!rows.length) {
      const row=document.createElement('tr');const empty=cell(row,tab==='jobs'?(filter.value?'没有符合筛选条件的任务':'还没有本工具创建的 root 任务'):'未发现可显示的 root 后台进程');empty.colSpan=4;body.append(row);
    }
    for(const [id,value] of [['#bt-jobs-tab','jobs'],['#bt-processes-tab','processes']]){
      $(id).classList.toggle('on',tab===value);$(id).setAttribute('aria-pressed',String(tab===value));
    }
    $('#bt-clear-finished').hidden=tab!=='jobs';
    $('#bt-clear-finished').disabled=busy||!currentBinding()||!snapshot;
  }
  function schedule() {
    clearTimeout(timer);
    if(open()&&$('#bt-auto').checked&&$('#bt-stop-confirm').hidden&&$('#bt-start-confirm').hidden)timer=setTimeout(refresh,3000);
  }
  async function refresh() {
    if(!open()||busy||!sid||pending)return;
    if(!currentBinding()){bindSession();return;}
    abort();const version=generation;controller=new AbortController();
    try{
      const data=await request('',undefined,controller.signal);
      if(!open()||version!==generation)return;
      // A timed-out submission can still have created a remote job. Its ID is
      // retained for safe retries until this read-only query confirms it exists.
      for (const task of data.jobs || []) consumeDraft(binding, task);
      snapshot=data;render();
      message(`root · 任务 ${data.jobs.length} 个 · 后台进程 ${data.processes.length} 个`+
        (data.jobs_truncated||data.processes_truncated?'（已显示最近记录）':''));
    }catch(error){if(open()&&version===generation&&error.name!=='AbortError')message(error.message+'；当前列表保留上次数据',true);}
    finally{if(version===generation)schedule();}
  }
  function confirmStop(job,owner) {
    if(busy||!ensureCurrent(owner))return;
    clearConfirmation();clearTimeout(timer);
    const force=job.state==='stopping',box=$('#bt-stop-confirm');box.hidden=false;
    box.textContent=`设备“${$('#bt-device').textContent}”：${force?'强制停止':'停止'}任务“${job.name}”（PID ${job.pid}）及其进程组？`;
    const yes=document.createElement('button');yes.type='button';yes.className='btn btn-sm';yes.textContent=force?'确认强制停止':'确认停止';
    const no=document.createElement('button');no.type='button';no.className='btn btn-sm';no.textContent='取消';
    no.addEventListener('click',()=>{box.hidden=true;schedule();});
    const version=generation;
    yes.addEventListener('click',async()=>{
      if(!open()||version!==generation||busy||!ensureCurrent(owner)){box.hidden=true;return;}
      box.hidden=true;abort();setBusy(true);const actionVersion=generation;
      try{await request('/stop',{id:job.id,force});if(open()&&actionVersion===generation)Status.toast('后台任务',force?'已发送强制停止请求':'已发送停止请求','info',3000);}
      catch(error){if(open()&&actionVersion===generation)message(error.message,true);}
      finally{if(actionVersion===generation){setBusy(false);if(open())refresh();}}
    });box.append(yes,no);
  }
  function confirmStart(payload,error,version) {
    if(typeof error.normalizedCommand==='string'&&error.normalizedCommand!==payload.command){
      payload={...payload,command:error.normalizedCommand};$('#bt-command').value=payload.command;saveDraft();
    }
    pending={payload,confirmation:error.confirmation,version};clearTimeout(timer);
    const box=$('#bt-start-confirm');box.replaceChildren();box.hidden=false;
    const title=document.createElement('strong');title.textContent=error.message;
    const preview=document.createElement('pre');preview.textContent=payload.command;
    const details=document.createElement('div');details.className='bt-confirm-details';
    details.textContent='设备：'+$('#bt-device').textContent+' · 日志：'+payload.log_path+' · 工作目录：/root';
    const yes=document.createElement('button');yes.id='bt-confirm-start';yes.type='button';yes.className='btn btn-primary btn-sm';yes.textContent='确认以 root 执行';
    const no=document.createElement('button');no.type='button';no.className='btn btn-sm';no.textContent='取消';
    yes.addEventListener('click',()=>{const action=pending;if(action&&action.version===generation&&!busy)submit(action.payload,action.confirmation);});
    no.addEventListener('click',()=>{clearConfirmation();message('已取消执行');schedule();});
    box.append(title,preview,details,yes,no);yes.focus();
  }
  async function submit(payload,confirmation) {
    if(busy||!sid||!ensureCurrent())return;
    clearConfirmation();abort();setBusy(true);$('#bt-stop-confirm').hidden=true;const version=generation;
    message('正在核对命令并以 root 启动任务…');
    let needsConfirmation=false;
    try{
      await request('',{...payload,...(confirmation?{confirmation}:{})},undefined,
        (task, owner) => consumeDraft(owner, task));
      if(!open()||version!==generation)return;
      tab='jobs';
      Status.toast('后台任务已提交','任务以 root 独立运行，可在列表复制日志路径','ok',4000);
    }catch(error){
      if(open()&&version===generation){
        if(error.code==='confirmation_required'&&error.confirmation){needsConfirmation=true;confirmStart(payload,error,version);message('请核对实际执行命令并确认',true);}
        else{message(error.message,true);Status.toast('后台任务提交失败',error.message,'err',6000);}
      }
    }finally{if(version===generation){setBusy(false);if(open()&&!needsConfirmation)await refresh();}}
  }
  async function clearTasks(job,owner=binding) {
    if(!open()||busy||!ensureCurrent(owner)||job&&!job.can_clear)return;
    clearConfirmation();$('#bt-stop-confirm').hidden=true;abort();setBusy(true);const actionVersion=generation;
    try{
      const result=await request('/clear',job?{id:job.id}:{completed:true});
      if(open()&&actionVersion===generation)Status.toast('后台任务清理',
        `已清理 ${result.removed} 条记录、${result.logs_removed} 个默认日志`+(result.logs_kept?`；保留 ${result.logs_kept} 个日志`:'')+(result.skipped?'；未结束的任务已跳过':''),'ok',4000);
    }catch(error){if(open()&&actionVersion===generation)message(error.message,true);}
    finally{if(actionVersion===generation){setBusy(false);if(open())refresh();}}
  }
  function confirmClear(owner=binding) {
    if(busy||!ensureCurrent(owner))return;
    clearConfirmation();clearTimeout(timer);
    const box=$('#bt-stop-confirm');box.replaceChildren();box.hidden=false;
    const text=document.createElement('div');text.textContent='设备“'+$('#bt-device').textContent+'”：'+
      '清理所有已完成、失败、已停止的任务记录？'+
      '同时删除本工具生成的默认 /tmp 日志，自定义路径日志保留。运行中任务会跳过。';
    const yes=document.createElement('button');yes.id='bt-confirm-clear';yes.type='button';yes.className='btn btn-primary btn-sm';yes.textContent='确认清理';
    const no=document.createElement('button');no.type='button';no.className='btn btn-sm';no.textContent='取消';
    no.addEventListener('click',()=>{box.hidden=true;schedule();});
    const version=generation;
    yes.addEventListener('click',()=>{
      if(!open()||version!==generation||busy||!ensureCurrent(owner)){box.hidden=true;return;}
      clearTasks(null,owner);
    });box.append(text,yes,no);yes.focus();
  }
  function start() {
    if(busy||!sid||!ensureCurrent())return;
    const command=$('#bt-command').value;
    if(!command.trim()){message('请填写要后台执行的命令',true);$('#bt-command').focus();return;}
    if(command.length>16000){message('命令最多 16000 字符',true);return;}
    if(!draftId)draftId=crypto.randomUUID().replaceAll('-','');
    const logPath=$('#bt-log-path').value.trim()||'/tmp/nas-ssh-task-'+draftId+'.log';
    if(!logPath.startsWith('/')){message('日志文件须使用远端绝对路径，例如 /tmp/task.log',true);return;}
    saveDraft();submit({id:draftId,name:$('#bt-name').value,command,log_path:logPath});
  }
  function bindSession() {
    abort();saveDraft();sid=window.__currentSid||'';
    const live=info();binding={sid,token:live.toolToken,host:live.host,port:String(live.port),username:live.username};
    binding.key=JSON.stringify([sid,binding.host,binding.port,binding.username]);
    tab='jobs'; $('#bt-filter').value=''; $('#bt-editor').open=false;
    snapshot=null;setBusy(false);clearConfirmation();$('#bt-stop-confirm').hidden=true;loadDraft();
    $('#bt-device').textContent=info().name?`${info().name} · ${info().username}@${info().host}:${info().port}`:'未选择会话';
    render();if(open()&&currentBinding())refresh();else message(live.lightMode?'轻量连接仅提供终端':'SSH 未连接，请连接后刷新',true);
  }
  function close(){saveDraft();abort();clearConfirmation();modal.classList.remove('show');}
  function create() {
    modal=document.createElement('div');modal.id='background-tasks-modal';modal.className='modal-mask';
    modal.innerHTML=`<section class="modal bt-modal" role="dialog" aria-modal="true" aria-labelledby="bt-title">
      <div class="modal-head"><span id="bt-title">后台任务 <small class="bt-root-badge">root</small></span><button class="modal-close" id="bt-close" type="button" aria-label="关闭后台任务">×</button></div>
      <div class="modal-body">
        <div class="bt-toolbar"><div id="bt-device" class="bt-device"></div><span class="bt-spacer"></span>
          <label class="bt-check"><input id="bt-auto" type="checkbox" checked />自动刷新</label><button id="bt-refresh" class="btn btn-sm" type="button">刷新</button></div>
        <details id="bt-editor"><summary>＋ 新建任务</summary>
        <p class="muted bt-help">root · 工作目录 /root · 断开后继续执行，无需追加 nohup 或 &amp;。</p>
        <label class="fld"><span>执行命令</span><textarea autocomplete="off" id="bt-command" rows="2" maxlength="16000" spellcheck="false" placeholder="支持多行命令"></textarea></label>
        <div class="row2"><label class="fld"><span>任务名称（可选）</span><input autocomplete="off" id="bt-name" maxlength="100" placeholder="例如：日志打包" /></label>
          <label class="fld bt-path-field"><span>日志文件路径</span><input autocomplete="off" id="bt-log-path" maxlength="4096" placeholder="留空自动生成 /tmp/nas-ssh-task-任务编号.log" spellcheck="false" /></label></div>
        <button id="bt-start" class="btn btn-primary" type="button">后台运行</button>
        <div id="bt-start-confirm" class="bt-confirm bt-danger-confirm" role="alert" hidden></div></details>
        <div id="bt-status" class="bt-status" role="status" aria-live="polite"></div>
        <div class="bt-tabs"><button id="bt-jobs-tab" class="btn btn-sm on" type="button">本工具任务</button><button id="bt-processes-tab" class="btn btn-sm" type="button">root 后台进程（只读）</button><select id="bt-filter" aria-label="筛选任务"><option value="" data-label="全部"></option><option value="active" data-label="进行中"></option><option value="attention" data-label="需关注"></option><option value="done" data-label="已结束"></option></select>
        <span class="bt-spacer"></span><button id="bt-clear-finished" class="btn btn-sm" type="button" title="清理已结束任务记录及默认 /tmp 日志；自定义日志保留">清理已结束任务</button></div>
        <div id="bt-stop-confirm" class="bt-confirm" role="alert" hidden></div>
        <div class="bt-table-wrap"><table class="bt-table"><thead id="bt-head"></thead><tbody id="bt-rows"></tbody></table></div>
      </div><div class="modal-foot"><span class="muted bt-footnote">关闭窗口不会停止运行中的任务</span><button id="bt-cancel" class="btn btn-sm" type="button">关闭</button></div></section>`;
    document.body.append(modal);
    $('#bt-editor').addEventListener('toggle',()=>{if(!$('#bt-editor').open)clearConfirmation();});
    $('#bt-filter').onchange=()=>{$('#bt-stop-confirm').hidden=true;render();};
    $('#bt-close').addEventListener('click',close);$('#bt-cancel').addEventListener('click',close);
    modal.addEventListener('keydown',event=>{if(event.key==='Escape')close();});
    $('#bt-start').addEventListener('click',start);$('#bt-refresh').addEventListener('click',()=>{clearConfirmation();$('#bt-stop-confirm').hidden=true;refresh();});
    $('#bt-clear-finished').addEventListener('click',()=>confirmClear());
    fields.forEach(field=>$('#bt-'+field).addEventListener('input',()=>{clearConfirmation();draftId='';saveDraft();schedule();}));
    $('#bt-auto').addEventListener('change',()=>{clearTimeout(timer);if($('#bt-auto').checked)refresh();});
    for(const [id,value] of [['#bt-jobs-tab','jobs'],['#bt-processes-tab','processes']])$(id).addEventListener('click',()=>{tab=value;clearConfirmation();$('#bt-stop-confirm').hidden=true;render();refresh();});
  }
  document.getElementById('btn-background-tasks').addEventListener('click',()=>{
    if(!window.__currentSid||info().status!=='connected'){Status.toast('请先选择会话','选择已连接的 SSH 会话后再管理后台任务','warn',3000);return;}
    if(!modal)create();modal.classList.add('show');bindSession();$('#bt-editor summary').focus();
  });
  window.BackgroundTasks={onSessionChange(){if(open())bindSession();}};
})();

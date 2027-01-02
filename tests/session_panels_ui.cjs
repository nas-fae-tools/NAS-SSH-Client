'use strict';
const fs = require('node:fs'), path = require('node:path'), Module = require('node:module');
const assert = require('node:assert/strict');
const harness = path.join(__dirname, 'focus_workspace_ui.cjs');
const h = new Module(harness, module); h.filename = harness; h.paths = Module._nodeModulePaths(__dirname);
h._compile(fs.readFileSync(harness, 'utf8').replace(
  'main().catch(error => { console.error(error); process.exitCode = 1; });',
  'module.exports={fixture,chromium,selectSession,waitUntil,setBrowser:b=>browser=b};'), harness);
const {fixture, chromium, selectSession, waitUntil, setBrowser} = h.exports;

(async () => {
  const browser = await chromium.launch({headless:true, executablePath:process.env.EDGE_PATH});
  setBrowser(browser);
  let f;
  try {
    f = await fixture();
    const p = f.page, a = 'fixture-a', b = 'fixture-b';
    const press = selector => p.locator(selector).evaluate(el => el.click());
    const row = sid => `.session-item[data-sid="${sid}"] `;
    const file = sid => p.waitForFunction(s => document.querySelector(`#files-list [data-name="${s}.txt"]`) &&
      !document.getElementById('files-up').disabled, sid);
    const select = async sid => { await selectSession(p,sid); await press('#tab-files'); await file(sid); };
    const text = selector => p.locator(selector).textContent();
    await p.evaluate(() => {
      const original = window.fetch;
      window.calls = []; window.holds = {}; window.modes = {};
      for (const sid of ['fixture-a','fixture-b']) window.__toolSessionInfo(sid).toolToken = 'gen-' + sid;
      // Deliberately ignore abort signals: a late transport response must still be harmless.
      window.fetch = async (url, options={}) => {
        const u = new URL(url,location.href), query = Object.fromEntries(u.searchParams);
        const kind = u.pathname.split('/').at(-1);
        if (!['list','services','smart','begin','upload','cancel','download-to','progress'].includes(kind)) return original(url,options);
        const mode = modes[kind];
        calls.push({kind,query,body:kind === 'download-to' ? JSON.parse(options.body) : null});
        if (mode === 'hold') await new Promise(resolve => holds[kind] = resolve);
        const ok = data => Response.json({ok:true,data});
        const fail = message => Response.json({ok:false,message});
        if (mode === 'fail') return fail('fixture timeout');
        if (mode === 'lost') return fail('SSH 通道断开');
        if (kind === 'list') {
          if (query.path === '/missing') return fail('denied');
          const items = [{name:query.sid+'.txt',size:1}];
          if (mode === 'many') {
            items.unshift({name:'资料',is_dir:true,size:4096});
            for(let i=0;i<185;i++) items.push({name:`file${i}.bin`,size:9});
          }
          return ok({items});
        }
        if (kind === 'services') return ok(mode === 'partial' ? {complete:false,services:[],notes:['timeout']} :
          {complete:true,services:[{name:query.sid+'.service',category:'system'}]});
        if (kind === 'smart') return ok({disks:[{name:query.sid,model:'obsolete',health:'PASSED'}]});
        if (kind === 'progress') return ok({written:1024,files:3});
        if (kind === 'download-to') return ok({path:'fixture-folder',files:4,skipped:2,renamed:1});
        if (kind === 'begin') return ok({upload_id:'pending'});
        return ok({});
      };
    });
    const mode = (kind,value) => p.evaluate(([k,v]) => { modes[k]=v; delete holds[k]; },[kind,value]);
    const held = k => p.waitForFunction(k => !!holds[k],k);
    const release = k => p.evaluate(k => { holds[k](); delete modes[k]; },k);
    const calls = k => p.evaluate(k => calls.filter(x => x.kind === k),k);
    await p.evaluate(() => { window.__toolSessionInfo('fixture-a').lightMode = true; });
    await selectSession(p,a);
    await p.evaluate(() => {
      for (const status of ['connecting','connected']) {
        window.dispatchEvent(new CustomEvent('termstatus',{detail:{sid:'fixture-a',status}}));
      }
    });
    assert.match(await text('#device-info'),/轻量连接/);
    assert.equal(await p.locator('#device-refresh').isDisabled(),true);
    for (const id of ['btn-services','btn-smart','btn-background-tasks']) {
      assert.equal(await p.locator('#'+id).isDisabled(),true);
    }
    await press('#tab-tool');
    assert.match(await text('#tool-body'),/轻量连接/);
    await p.evaluate(() => { window.__toolSessionInfo('fixture-a').lightMode = false; });
    await selectSession(p,b);
    assert.equal(await p.locator('#device-refresh').isDisabled(),false);
    await mode('list','hold'); await selectSession(p,a); assert.equal((await calls('list')).length,0); await press('#tab-files'); await held('list');
    await p.evaluate(() => delete modes.list); await select(b); await release('list');
    assert.equal(await text('#files-list .nm'), b+'.txt');
    await p.evaluate(() => { document.getElementById('files-path').value='/missing'; RemoteFiles.goto(); });
    await p.waitForFunction(() => document.getElementById('files-foot').textContent.includes('denied'));
    assert.equal(await p.inputValue('#files-path'),'/'); assert.equal(await text('#files-list .nm'), b+'.txt');
    const n = (await calls('list')).length;
    await mode('list','fail'); await press('#files-refresh');
    await p.waitForFunction(() => document.getElementById('files-foot').textContent.includes('fixture timeout'));
    assert.equal((await calls('list')).length-n,1); await mode('list','normal');
    await press('#files-refresh'); await file(b);
    assert.equal((await calls('list')).at(-1).query.shell,undefined);
    assert.match(await text('#files-foot'),/SSH 直连/);
    await select(a); await select(b);
    assert.doesNotMatch(await text('#toasts'), /SFTP|切换为 SSH/);
    console.log('PASS late directory response, one direct request, no switching notifications');

    for (const cancel of [false,true]) {
      await select(a); await mode('begin','hold');
      await p.evaluate(() => { window.job = RemoteFiles.upload(new File(['abc'],'a.bin')); });
      await held('begin');
      if (cancel) await press('#sp-cancel'); else await select(b);
      await release('begin'); await p.evaluate(() => window.job);
      const sent = await calls('upload'); assert.equal(sent.length,1);
      assert.equal(sent[0].query.token,'gen-'+a);assert.equal(sent[0].query.path,'/a.bin');
      if(cancel)assert.equal((await calls('cancel')).at(-1).query.token,'gen-'+a);
      else assert.doesNotMatch(await text('#toasts'), /a.bin/);
      assert.equal(await p.locator('#files-progress').isHidden(),true);
    }
    await mode('begin','fail'); await p.evaluate(() => RemoteFiles.upload(new File(['abc'],'b.bin')));
    assert.equal(await p.locator('#files-progress').isHidden(),true);
    await p.evaluate(() => {
      window.pywebview.api.pick_save_path = () => new Promise(resolve => window.save = resolve);
      document.querySelector('#files-list .file').click(); window.job = RemoteFiles.download();
    });
    await select(b); await p.evaluate(() => { window.save('test-only'); return window.job; });
    assert.equal((await calls('download-to')).length,0);
    console.log('PASS delayed upload, cancelled preparation, failed creation and delayed save dialog');

    await mode('begin','normal'); await mode('list','many'); await select(a);
    await press('#files-refresh');
    const clickName = (name, ...modifiers) => p.locator(`#files-list [data-name="${name}"]`).click({modifiers});
    const selected = () => p.locator('#files-list .selected').evaluateAll(rows=>rows.map(row=>row.dataset.name));
    await clickName('资料'); await clickName('file0.bin','Control');
    assert.deepEqual(await selected(),['资料','file0.bin']);
    await clickName('file0.bin','Control'); assert.deepEqual(await selected(),['资料']);
    await clickName('file1.bin'); await clickName(a+'.txt','Shift');
    assert.deepEqual(await selected(),[a+'.txt','file0.bin','file1.bin']);
    await clickName('资料','Control'); await clickName('file2.bin','Control','Shift');
    assert.equal((await selected()).length,5);
    await select(b); assert.equal((await selected()).length,0); await select(a);
    assert.equal((await selected()).length,5);
    await clickName('资料');
    await p.evaluate(()=>{document.getElementById('files-list').scrollTop=1e6;});
    await clickName('file184.bin','Shift');
    assert.match(await text('#files-foot'),/已选 187 项/);
    await p.evaluate(()=>{
      window.picks=0;
      window.pywebview.api.pick_directory=()=>{window.picks++;return 'mock-folder';};
    });
    await mode('download-to','hold'); await press('#files-down'); await held('download-to');
    await p.waitForFunction(()=>document.querySelector('#sp-info').textContent.includes('3 个文件'));
    assert.doesNotMatch(await text('#sp-info'),/%/);
    const batch = (await calls('download-to')).at(-1).body;
    assert.equal(batch.items.length,187); assert.equal(batch.token,'gen-'+a);
    assert.deepEqual(batch.items[0],{name:'资料',directory:true});
    assert.deepEqual(batch.items.at(-1),{name:'file184.bin',directory:false});
    assert.equal(batch.local_path,'mock-folder');assert.equal(await p.evaluate(()=>window.picks),1);
    assert.equal((await calls('progress')).at(-1).query.items,undefined);
    await select(b); assert.equal(await p.locator('#files-progress').isHidden(),true);
    await release('download-to'); await selectSession(p,a); await press('#tab-files');
    await p.waitForFunction(()=>document.querySelector('#files-progress').hidden);
    assert.equal(await p.locator('#files-recent,#sp-locate').count(),0);
    assert.doesNotMatch(await text('#toasts'),/跳过 2/);
    await p.evaluate(()=>{document.getElementById('files-list').scrollTop=0;});
    await clickName('资料'); await p.evaluate(()=>RemoteFiles.download());
    assert.deepEqual((await calls('download-to')).at(-1).body.items,[{name:'资料',directory:true}]);
    assert.match(await text('#toasts'),/跳过 2/);
    assert.doesNotMatch(await text('#body-files'),/fixture-folder/);
    await clickName(a+'.txt'); await clickName('file1.bin','Control');
    await p.evaluate(()=>RemoteFiles.download());
    assert.deepEqual((await calls('download-to')).at(-1).body.items.map(x=>x.name),[a+'.txt','file1.bin']);
    const beforePick = (await calls('begin')).length;
    await p.evaluate(()=>{window.pywebview.api.pick_directory=()=>null;return RemoteFiles.download();});
    const delayPick = () => p.evaluate(()=>{
      window.pywebview.api.pick_directory=()=>new Promise(resolve=>window.save=resolve);
      window.job=RemoteFiles.download();
    });
    const finishPick = () => p.evaluate(()=>{window.save('late-folder');return window.job;});
    // Each mock directory deliberately contains the same names. Neither selected
    // rows nor the Shift anchor may leak into a child, its parent or a typed path.
    await press('#files-refresh');await file(a);
    assert.deepEqual(await selected(),[a+'.txt','file1.bin']);
    await delayPick();
    await p.locator('#files-list [data-name="资料"]').dblclick();await file(a);
    assert.equal(await p.inputValue('#files-path'),'/资料');assert.deepEqual(await selected(),[]);
    await finishPick();await clickName('file2.bin','Shift');assert.deepEqual(await selected(),['file2.bin']);
    await clickName('资料','Control');await press('#files-updir');await file(a);
    assert.equal(await p.inputValue('#files-path'),'/');assert.deepEqual(await selected(),[]);
    await clickName('file2.bin','Shift');assert.deepEqual(await selected(),['file2.bin']);
    await clickName('资料','Control');await p.fill('#files-path','/elsewhere');await press('#files-goto');await file(a);
    assert.equal(await p.inputValue('#files-path'),'/elsewhere');assert.deepEqual(await selected(),[]);
    assert.doesNotMatch(await text('#files-foot'), /已选/);
    await clickName('file1.bin','Shift');assert.deepEqual(await selected(),['file1.bin']);
    await press('#files-updir');await file(a);assert.deepEqual(await selected(),[]);
    console.log('PASS path changes clear selection and Shift anchor; same-path refresh preserves current selection');
    await clickName('资料');await clickName('file1.bin','Control');
    await delayPick();await select(b);await select(a);await finishPick();
    await delayPick();await clickName('资料');await finishPick();
    await delayPick();await p.evaluate(()=>{window.__toolSessionInfo('fixture-a').toolToken='new-generation';RemoteFiles.open('fixture-a');});
    await finishPick();await file(a);assert.equal((await selected()).length,0);
    await clickName('资料');await delayPick();await p.evaluate(()=>RemoteFiles.drop('fixture-a'));await finishPick();
    assert.equal((await calls('begin')).length,beforePick);
    await mode('list','normal');await p.evaluate(()=>{window.__toolSessionInfo('fixture-a').toolToken='gen-fixture-a';RemoteFiles.open('fixture-a');});
    await file(a);
    console.log('PASS Ctrl toggle, Shift/combined virtual ranges, mixed downloads, progress, stale pickers and session isolation');

    await mode('begin','normal'); await mode('upload','lost'); await select(a);
    const beforeLost = (await calls('upload')).length;
    await p.evaluate(() => RemoteFiles.upload(new File(['abc'],'lost.bin'))); await file(a);
    assert.equal((await calls('upload')).length,beforeLost+1);
    assert.equal(await p.inputValue('#files-path'),'/');
    await mode('upload','normal');
    await p.evaluate(() => RemoteFiles.upload(new File(['abc'],'retry.bin'))); await file(a);
    assert.equal((await calls('upload')).at(-1).query.shell,undefined);
    await select(b);
    console.log('PASS no write replay, explicit retry over SSH');

    for (const kind of ['services','smart']) {
      await select(a); await mode(kind,'hold'); await press('#btn-'+kind); await press('#'+kind+'-check');
      await held(kind); await press('#'+kind+'-close'); await select(b); await press('#btn-'+kind);
      await release(kind); await mode(kind,'fail'); await press('#'+kind+'-check');
      await p.waitForFunction(k => !document.getElementById(k+'-check').disabled,kind);
      assert.doesNotMatch(await text('#'+kind+'-result'),/fixture-a|obsolete/);
      assert.match(await text('#'+kind+'-summary'),/检测失败/);
      await press('#'+kind+'-close');
    }
    await press('#btn-services');
    for (const value of ['success','partial','fail']) {
      await mode('services',value); await press('#services-check');
      await p.waitForFunction(() => !document.getElementById('services-check').disabled);
      if (value === 'partial') {
        assert.match(await text('#services-summary'),/未完成/);
        assert.doesNotMatch(await text('#services-result'),/一切正常/);
      } else assert.match(await text('#services-result'),/fixture-b.service/);
    }
    await press('#services-close');
    console.log('PASS service and SMART isolation, incomplete results preserve last complete scan');
    await press(row(a)+'.stop'); await p.locator(row(a)+'.reconn').waitFor({state:'attached'});
    await press(row(a)+'.reconn'); await p.locator(row(a)+'.stop').waitFor({state:'attached'});
    await press('#files-refresh'); await file(b);
    assert.equal((await calls('list')).at(-1).query.sid,b);
    const webs = () => f.evidence.sockets.filter(o=>o.sid===b).length;
    await p.evaluate(() => TermMgr.attach('fixture-b').ws.close());
    await p.waitForFunction(() => window.__toolSessionInfo('fixture-b').status==='connecting');
    await press(row(b)+'.stop'); await p.locator(row(b)+'.reconn').waitFor({state:'attached'});
    const before = webs(); await press(row(b)+'.reconn'); await press('#tab-files'); await file(b);
    await waitUntil(()=>webs()>before,'manual WebSocket absent'); await p.waitForTimeout(1700);
    assert.equal(webs()-before,1);
    await press(row(a)+'.close'); await p.locator(row(a)+'.name').waitFor({state:'detached'});
    await press('#tab-tool'); await press('[data-module="volscan"]');
    await p.route('**/api/volume/occupants?*',r=>r.fulfill({json:{ok:true,data:{mount:'/volume2',mounts:['/volume2'],total:1,services:[{unit:'only-b.service'}]}}}));
    await press('#tool-detect'); await p.locator('#volscan-mount').waitFor();
    await press(row(b)+'.close'); await p.locator(row(b)+'.name').waitFor({state:'detached'});
    assert.equal(await p.evaluate(()=>window.__currentSid),null);
    assert.equal(await p.locator('#volscan-mount,.files-row').count(),0);
    assert.doesNotMatch(await text('#tool-body'),/only-b/);
    assert.deepEqual(f.evidence.pageErrors,[]); assert.deepEqual(f.evidence.violations,[]);
    console.log('PASS background reconnect, cancelled old retry and last-session cleanup');
  } finally { await f?.close(); await browser.close(); }
})().catch(e=>{console.error(e);process.exitCode=1;});

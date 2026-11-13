'use strict';
// Exercise shipped sidebar code with isolated saved connections and recording APIs.
const fs = require('node:fs'), path = require('node:path'), Module = require('node:module');
const assert = require('node:assert/strict');
const harnessPath = path.join(__dirname, 'focus_workspace_ui.cjs');
const harness = new Module(harnessPath, module);
harness.filename = harnessPath; harness.paths = Module._nodeModulePaths(__dirname);
harness._compile(fs.readFileSync(harnessPath, 'utf8').replace(
  'main().catch(error => { console.error(error); process.exitCode = 1; });',
  'module.exports={fixture,chromium,output,setBrowser:b=>browser=b};'), harnessPath);
const { fixture, chromium, output, setBrowser } = harness.exports;
const report = { checks: [], layouts: [], errors: [], passed: false };
const pause = ms => new Promise(resolve => setTimeout(resolve, ms));
const until = async fn => { for (let n=0; n<200; n++) { if (await fn()) return; await pause(25); } assert.fail('Timed out waiting for fixture'); };
const segment = (n, active=false) => ({name:`20261113-1103${String(n).padStart(2,'0')}.snap`, start:'20261113-110300', size:138854, active});
const sample = [{dir:'工作 NAS-1234abcd',segs:[segment(1,true),segment(2)]}, {dir:'备份 NAS-abcd1234',segs:[segment(3)]}];
const themes = ['dark','light','carbonfox','kanagawa','rosepine','edge','obsidian','porcelain','linen','mist','sage'];
const check = async (name, fn) => { await fn(); report.checks.push(name); console.log('PASS '+name); };

(async () => {
  fs.mkdirSync(output, {recursive:true});
  const browser = await chromium.launch({headless:true, executablePath:process.env.EDGE_PATH || 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'});
  setBrowser(browser); let f;
  try {
    f = await fixture(); const p = f.page;
    let hosts = sample, failure = false, hold = false;
    const held = []; let requests = 0;
    await f.context.route('**/api/termsnap/list', route => {
      requests++;
      if (hold) { held.push(route); return; }
      return route.fulfill({json: failure ? {ok:false,message:'模拟读取失败'} : {ok:true,data:{hosts}}});
    });
    const refresh = () => p.evaluate(() => SnapMgr.refreshList());
    const badges = async (saved, records) => {
      assert.equal(await p.locator('#saved-count').innerText(), String(saved));
      assert.equal(await p.locator('#snap-total-count').innerText(), String(records));
    };
    await check('initial loading and failed read are distinct from zero; hidden record toolbar', async () => {
      hold = true; await p.reload({waitUntil:'load'}); await until(() => held.length);
      await p.waitForFunction(() => document.querySelector('#saved-count').textContent==='2');
      await badges(2,'…');
      assert(await p.locator('#saved-toolbar').isVisible());
      assert(!await p.locator('#snap-toolbar').isVisible());
      await held.shift().fulfill({json:{ok:false,message:'模拟首次失败'}}); hold=false;
      await p.waitForFunction(() => document.querySelector('#snap-total-count').textContent==='?');
      assert.match(await p.locator('#side-tab-snap').getAttribute('aria-label'), /加载失败/);
      await refresh(); await badges(2,3);
    });
    await check('independent totals, per-segment matching, clear and zero matches', async () => {
      await p.click('#side-tab-snap'); await p.locator('.snap-seg-card').first().waitFor();
      await badges(2,3); const before=requests;
      await p.fill('#snap-filter','工作');
      assert.equal(await p.locator('.snap-seg-card').count(),2);
      assert.equal(await p.locator('#snap-filter-summary').innerText(),'匹配 2 / 共 3 段记录');
      await badges(2,3);
      await p.fill('#snap-filter','not-present');
      assert.equal(await p.locator('.snap-seg-card').count(),0);
      assert.equal(await p.locator('#snap-filter-summary').innerText(),'匹配 0 / 共 3 段记录');
      await p.fill('#snap-filter',' NAS ');
      assert.equal(await p.locator('.snap-seg-card').count(),3);
      await p.fill('#snap-filter','');
      assert(!await p.locator('#snap-filter-summary').isVisible());
      assert.equal(requests,before,'Typing should filter the loaded list without a request per keystroke');
    });
    await check('saved search supports name, IP and username; filters survive switching', async () => {
      await p.fill('#snap-filter','工作'); await p.click('#side-tab-saved');
      for (const [q,count] of [['备份',1],['192.0.2.22',1],['ROOT',2],['missing',0]]) {
        await p.fill('#saved-filter',q); assert.equal(await p.locator('.saved-item').count(),count);
        assert.equal(await p.locator('#saved-filter-summary').innerText(),`匹配 ${count} / 共 2 个连接`);
        await badges(2,3);
      }
      await p.fill('#saved-filter','备份'); await p.click('#side-tab-snap');
      assert.equal(await p.inputValue('#snap-filter'),'工作'); assert.equal(await p.locator('.snap-seg-card').count(),2);
      await p.click('#side-tab-saved'); assert.equal(await p.inputValue('#saved-filter'),'备份');
      assert.equal(await p.locator('.saved-item').count(),1);
      await p.fill('#saved-filter',''); await p.click('#side-tab-snap'); await p.fill('#snap-filter','');
    });
    await check('keyboard tabs expose selection and retain visible focus', async () => {
      await p.locator('#side-tab-snap').focus(); await p.keyboard.press('Home');
      assert.equal(await p.locator('#side-tab-saved').getAttribute('aria-selected'),'true');
      assert.equal(await p.locator('#side-tab-snap').getAttribute('tabindex'),'-1');
      await p.keyboard.press('ArrowRight');
      assert.equal(await p.locator('#side-tab-snap').getAttribute('aria-selected'),'true');
      assert.equal(await p.evaluate(() => document.activeElement.id),'side-tab-snap');
    });
    await check('saving a connection while viewing records updates only its own badge', async () => {
      await p.click('#btn-new'); await p.fill('#f-name','测试新增 NAS'); await p.fill('#f-host','192.0.2.99');
      await p.fill('#f-user','fixture'); await p.fill('#f-pass','fixture-only'); await p.check('#f-save');
      await p.click('#conn-submit'); await p.locator('#save-modal.show').waitFor(); await p.click('#save-confirm');
      await p.locator('#save-modal').waitFor({state:'hidden'});
      await badges(3,3); assert(await p.evaluate(() => SnapMgr.isSnapViewOn()));
    });
    await check('filtered saved actions address the correct connection and update totals', async () => {
      await p.click('#side-tab-saved'); await p.fill('#saved-filter','192.0.2.99');
      let row=p.locator('.saved-item'); await row.hover(); await row.locator('.rename').click();
      await p.fill('#rename-input','重命名 NAS'); await p.click('#rename-confirm');
      await p.locator('#rename-modal').waitFor({state:'hidden'});
      assert.equal(f.saved.find(c=>c.host==='192.0.2.99').name,'重命名 NAS');
      await row.hover(); await row.locator('.del').click(); await p.click('#del-confirm');
      await p.locator('#del-modal').waitFor({state:'hidden'}); await badges(2,3);
      assert.equal(await p.locator('#saved-filter-summary').innerText(),'匹配 0 / 共 2 个连接');
      assert.equal(f.saved.some(c=>c.host==='192.0.2.99'),false); await p.fill('#saved-filter','');
    });
    await check('background refresh preserves last count on error and recovers', async () => {
      failure=true; await refresh(); await badges(2,3);
      assert.match(await p.locator('#side-tab-snap').getAttribute('title'),/刷新失败/);
      await p.click('#side-tab-snap'); await until(async()=> (await p.locator('#snap-filter-summary').innerText()).includes('刷新失败'));
      assert.equal(await p.locator('.snap-seg-card').count(),3);
      failure=false; hosts=[]; await refresh(); await badges(2,0);
      assert(!await p.locator('#snap-filter-summary').isVisible());
      assert.match(await p.locator('#snap-list').innerText(),/暂无记录/);
      hosts=sample; await refresh(); await badges(2,3);
    });
    await check('late responses cannot overwrite a newer count or list', async () => {
      hold=true; const older=refresh(); await until(()=>held.length===1); const newer=refresh(); await until(()=>held.length===2);
      const [oldRoute,newRoute]=held.splice(0);
      await newRoute.fulfill({json:{ok:true,data:{hosts:sample}}}); await newer; await badges(2,3);
      await oldRoute.fulfill({json:{ok:true,data:{hosts:[]}}}); await older; hold=false;
      await badges(2,3); assert.equal(await p.locator('.snap-seg-card').count(),3);
    });
    await check('record list scroll survives refresh, new segments and sidebar switches', async () => {
      hosts=[{dir:'滚动记录-1234abcd',segs:Array.from({length:50},(_,i)=>segment(i))}]; await refresh();
      await p.locator('#snap-list').evaluate(el=>el.scrollTop=450);
      const top=await p.locator('#snap-list').evaluate(el=>el.scrollTop); assert(top>400);
      await refresh(); assert.equal(await p.locator('#snap-list').evaluate(el=>el.scrollTop),top);
      hosts=[{...hosts[0],segs:[...hosts[0].segs,segment(51)]}]; await refresh();
      assert.equal(await p.locator('#snap-list').evaluate(el=>el.scrollTop),top);
      await p.click('#side-tab-saved'); await refresh(); await p.click('#side-tab-snap');
      assert.equal(await p.locator('#snap-list').evaluate(el=>el.scrollTop),top);
    });
    await check('large totals stay compact while exact totals remain accessible', async () => {
      f.saved.splice(0,f.saved.length,...Array.from({length:1001},(_,i)=>({name:'连接 '+i,host:'192.0.2.'+i,username:'root',port:22})));
      hosts=[{dir:'大量记录-1234abcd',segs:Array.from({length:1002},(_,i)=>segment(i))}];
      await p.reload({waitUntil:'load'}); await until(async()=>await p.locator('#saved-count').innerText()==='999+');
      await until(async()=>await p.locator('#snap-total-count').innerText()==='999+'); await badges('999+','999+');
      assert.match(await p.locator('#side-tab-saved').getAttribute('aria-label'),/1,001/);
      assert.match(await p.locator('#side-tab-snap').getAttribute('aria-label'),/1,002/);
    });
    await check('all eleven themes fit narrow and wide sidebars with readable badges', async () => {
      for (const theme of themes) {
        await p.selectOption('#theme-select',theme);
        for (const width of [220,280,360]) {
          await p.locator('#sidebar').evaluate((el,w)=>el.style.width=w+'px',width);
          for (const active of ['saved','snap']) {
            await p.click('#side-tab-'+active);
            const layout=await p.evaluate(() => {
              const canvas=document.createElement('canvas'),ctx=canvas.getContext('2d');
              function lum(color){ctx.fillStyle=color;ctx.fillRect(0,0,1,1);return [...ctx.getImageData(0,0,1,1).data].slice(0,3).map(v=>{v/=255;return v<=.04045?v/12.92:((v+.055)/1.055)**2.4;}).reduce((a,v,i)=>a+v*[.2126,.7152,.0722][i],0);}
              const controls=[...document.querySelectorAll('.side-tab,.side-tab-label,.side-tab-count')].map(el=>{
                const box=el.getBoundingClientRect(),parent=el.parentElement.getBoundingClientRect(),s=getComputedStyle(el);
                let ratio=null;if(el.classList.contains('side-tab-count')) {const a=lum(s.color),b=lum(s.backgroundColor);ratio=(Math.max(a,b)+.05)/(Math.min(a,b)+.05);}
                return {text:el.textContent,inside:box.left>=parent.left&&box.right<=parent.right+.5&&box.top>=parent.top&&box.bottom<=parent.bottom+.5,overflow:el.scrollWidth>el.clientWidth+1,ratio};
              });
              return {controls,overflow:document.documentElement.scrollWidth>innerWidth+1};
            });
            assert(!layout.overflow,`${theme}/${width}: viewport overflow`);
            for(const c of layout.controls){assert(c.inside&&!c.overflow,`${theme}/${width}: clipped ${c.text}`);if(c.ratio)assert(c.ratio>=4.5,`${theme}: badge contrast ${c.ratio}`);}
            report.layouts.push({theme,width,active,...layout});
          }
        }
      }
    });
    await check('zero totals are explicit and automatic polling updates hidden record view', async () => {
      f.saved.splice(0); hosts=[]; await p.reload({waitUntil:'load'});
      await until(async()=>await p.locator('#snap-total-count').innerText()==='0'); await badges(0,0);
      hosts=sample; await p.waitForFunction(()=>document.querySelector('#snap-total-count').textContent==='3',null,{timeout:8000});
      await badges(0,3); assert(!await p.locator('#snap-list').isVisible());
    });
    // User-facing screenshots use representative fixture records, not personal NAS data.
    f.sessions.splice(2);
    f.saved.push({name:'工作 NAS',host:'192.0.2.22',username:'root',port:22},{name:'备份 NAS',host:'192.0.2.38',username:'root',port:22});
    await p.reload({waitUntil:'load'}); await p.locator('.saved-item').first().waitFor();
    await p.selectOption('#theme-select','linen'); await p.locator('#sidebar').evaluate(el=>el.style.width='300px');
    await p.click('#side-tab-snap'); await p.locator('.snap-seg-card').first().waitFor();
    await p.waitForFunction(()=>!document.querySelector('#toasts .toast'),null,{timeout:22000});
    await p.locator('#sidebar').screenshot({path:path.join(output,'sidebar-badges-linen.png')});
    await p.fill('#snap-filter','工作');
    await p.locator('#sidebar').screenshot({path:path.join(output,'sidebar-badges-filter.png')});
    await p.click('#side-tab-saved'); await p.fill('#saved-filter','192.0.2.38');
    await p.locator('#sidebar').screenshot({path:path.join(output,'sidebar-badges-saved.png')});
    report.errors=f.evidence.pageErrors; assert.deepEqual(report.errors,[]); assert.deepEqual(f.evidence.violations,[]);
    report.passed=true; console.log(`PASS ${report.checks.length} sidebar scenarios and ${report.layouts.length} theme/width/view combinations`);
  } finally {
    if(f)await f.close(); await browser.close();
    fs.writeFileSync(path.join(output,'sidebar-badges-ui.json'),JSON.stringify(report,null,2));
  }
})().catch(error=>{console.error(error);process.exitCode=1;});

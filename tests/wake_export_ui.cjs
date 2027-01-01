'use strict';
const fs=require('node:fs'),path=require('node:path'),Module=require('node:module'),assert=require('node:assert/strict');
const harnessPath=path.join(__dirname,'focus_workspace_ui.cjs');
const h=new Module(harnessPath,module);h.filename=harnessPath;h.paths=Module._nodeModulePaths(__dirname);
h._compile(fs.readFileSync(harnessPath,'utf8').replace("sid: index ? 'fixture-b'", "toolToken:index?'B1':'A1', sid: index ? 'fixture-b'").replace('main().catch(error => { console.error(error); process.exitCode = 1; });','module.exports={fixture,chromium,output,setBrowser:b=>browser=b};'),harnessPath);
const {fixture,chromium,output,setBrowser}=h.exports;
(async()=>{
  fs.mkdirSync(output,{recursive:true});
  const browser=await chromium.launch({headless:true,executablePath:process.env.EDGE_PATH});setBrowser(browser);
  const f=await fixture(),p=f.page,click=selector=>p.locator(selector).click();
  const select=async id=>{await click(`.session-item[data-sid="fixture-${id}"] .name`);await click('#tab-tool');};
  const shot=async name=>{
    await p.mouse.move(10,10);await p.evaluate(()=>document.activeElement.blur());
    const pane=await p.locator('#files-pane').boundingBox();
    await p.screenshot({path:path.join(output,name+'.png'),clip:{...pane,height:Math.min(751,pane.height)},animations:'disabled'});
  };
  const setWidth=w=>p.locator('#files-pane').evaluate((el,width)=>el.style.cssText=`width:${width}px;max-width:${width}px;min-width:0;flex:0 0 ${width}px`,w);
  const button=p.locator('#wake-export'),status=p.locator('#wake-export-status');
  const percent=n=>p.waitForFunction(n=>document.querySelector('#wake-export-status strong')?.textContent===`${n}%`,n);
  const emit=(i,data)=>p.evaluate(([i,data])=>window.emitExport(i,data),[i,data]);
  const begin=async i=>{await click('#wake-export');await p.waitForFunction(i=>window.exportsSent.length===i+1,i);};
  const success={ok:true,count:2,name:'硬盘休眠唤醒日志_测试.zip',total:16777216};
  let total=16777216;
  try {
    await f.context.route('**/api/wake/info?**',r=>{
      const b=new URL(r.request().url()).searchParams.get('sid')==='fixture-b';
      return r.fulfill({json:{ok:true,data:{total,limit:1073741824,arch:b?'aarch64':'x86_64',running:!b,owned:!b,
        active_build:'2026.12.16.5',installed:!b,supported:true,state:b?'missing':'current',elapsed:5135,
        power:['sda','sdb','sdc'].map((name,i)=>({name,key:'a'.repeat(64),can_sleep:true,state:i===0?'sleep':i===1?'awake':'unknown',sample_ms:5000000,sleep_ms:1486000}))}}});
    });
    // Deliver chunks using a browser stream, including a split UTF-8 sequence.
    await p.evaluate(()=>{
      const fetch=window.fetch;
      window.exportsSent=[];
      window.fetch=async(url,opts)=>{
        if(!String(url).includes('/api/wake/export?'))return fetch(url,opts);
        const entry={url,method:opts.method,headers:opts.headers,signal:opts.signal};
        window.exportsSent.push(entry);
        const body=new ReadableStream({start(ctrl){entry.ctrl=ctrl;}});
        return new Response(body,{headers:{'Content-Type':'application/x-ndjson'}});
      };
      window.emitExport=(i,msg)=>{
        const data=new TextEncoder().encode(JSON.stringify(msg)+'\n'),stream=window.exportsSent[i].ctrl;
        const split=Math.max(1,data.findIndex(x=>x>127)+1);stream.enqueue(data.slice(0,split));stream.enqueue(data.slice(split));
        if(msg.cancelled || msg.ok!==undefined)stream.close();
      };
    });
    await p.setViewportSize({width:1540,height:930});await select('a');await click('[data-module=wake]');
    await p.locator('#wake-export:enabled').waitFor(); await setWidth(295);
    await p.selectOption('#theme-select','rosepine');
    assert(await button.evaluate(el=>el.previousElementSibling.matches('progress') && el.parentElement.querySelector('[data-meter=size]')!==null));
    await begin(0);await emit(0,{cancelled:true});await status.waitFor({state:'hidden'});
    await begin(1);await emit(1,{preparing:true});await emit(1,{done:10485760,total});await percent(62);
    assert(await button.isDisabled());assert.equal(await status.locator('progress').getAttribute('value'),'62');
    assert.match(await status.innerText(),/10.0 MiB \/ 16.0 MiB/);
    const palettes=new Set();
    for(const theme of ['rosepine','dark','carbonfox','kanagawa','obsidian','light','edge','porcelain','linen','mist','sage']){
      await p.selectOption('#theme-select',theme);await percent(62);
      const ui=await p.evaluate(()=>{
        const css=sel=>getComputedStyle(document.querySelector(sel));
        const dot=power=>getComputedStyle(document.querySelector(`[data-power=${power}]`),'::before').backgroundColor;
        return {surface:css('#body-tool').backgroundColor,card:css('.wake-box').backgroundColor,accent:css('#wake-export-status progress').accentColor,
          button:css('#wake-export').backgroundColor,active:css('#tab-tool').backgroundColor,icon:css('#wake-info svg').color,
          sleep:dot('sleep'),awake:dot('awake'),unknown:dot('unknown')};
      });
      assert.equal(ui.accent,ui.icon);assert.notEqual(ui.sleep,ui.awake);assert.equal(ui.unknown,ui.awake);
      palettes.add(ui.surface);
      if(['rosepine','carbonfox','sage','linen','porcelain','obsidian'].includes(theme))await shot('wake-export-'+theme);
    }
    assert.equal(palettes.size,11);
    for(const width of [220,264,295,340]){
      await setWidth(width);assert(await p.locator('#tool-body').evaluate(el=>el.scrollWidth<=el.clientWidth+1));
    }
    await click('#wake-info');await p.locator('#wake-info:enabled').waitFor();await percent(62);
    await select('b');await click('[data-module=wake]');await p.locator('#wake-export:enabled').waitFor();
    assert(await status.isHidden());await begin(2);await emit(2,{done:25,total:100});await percent(25);
    await emit(1,success);await percent(25);
    await select('a');await percent(100);assert.match(await status.innerText(),/已导出 2 份/);await p.locator('#wake-export:enabled').waitFor();
    await select('b');await percent(25);await emit(2,{ok:false,message:'临时文件写入失败'});await status.getByText('临时文件写入失败').waitFor();
    assert(await status.locator('progress').isHidden());assert(await button.isEnabled());
    await select('a');await begin(3);await emit(3,{done:7,total:10});await percent(70);
    await p.evaluate(()=>window.dispatchEvent(new CustomEvent('sessionreconnected',{detail:{sid:'fixture-a',data:{sid:'fixture-a',status:'connected',toolToken:'A2'}}})));
    await p.locator('#wake-export:enabled').waitFor();assert(await status.isHidden());await emit(3,success);
    await begin(4);await emit(4,{done:7,total:10});await percent(70);
    await select('b');await p.evaluate(()=>Tool.drop('fixture-a'));await emit(4,success);
    const requests=await p.evaluate(()=>window.exportsSent.map(x=>[x.url,x.method,x.headers['X-Wake-Export'],x.signal.aborted]));
    assert.deepEqual(requests.map(([url])=>url.split('token=')[1]),['A1','A1','B1','A1','A2']);
    assert(requests.every(([,method,h,aborted])=>method==='POST'&&h==='1'&&aborted));
    total=0;await click('#wake-info');await p.locator('#wake-info:enabled').waitFor();assert(await button.isDisabled());
    assert.deepEqual(f.evidence.pageErrors,[]);
    console.log('PASS export placement, picker cancellation, 11 live theme changes during progress, 4 widths, status refresh, independent simultaneous exports, success, failure, reconnect, removal, empty log');
  }finally{await f.close();await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});

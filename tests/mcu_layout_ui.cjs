'use strict';
const fs = require('node:fs'), path = require('node:path'), Module = require('node:module');
const assert = require('node:assert/strict');
const harnessPath=path.join(__dirname,'focus_workspace_ui.cjs');
const h=new Module(harnessPath,module); h.filename=harnessPath; h.paths=Module._nodeModulePaths(__dirname);
h._compile(fs.readFileSync(harnessPath,'utf8').replace(
  'main().catch(error => { console.error(error); process.exitCode = 1; });',
  'module.exports={fixture,chromium,output,setBrowser:b=>browser=b};'),harnessPath);
const {fixture,chromium,output,setBrowser}=h.exports;
const report={passed:false,scenarios:[],captures:[]};
const device={sn:'H43001-DEMO',uglink:'https://ug.link/demo',model:'DH4300 Plus',name:'DH4300 Plus',
  uname:'Linux 6.1.84',fw_version:'1.22.1.0022',mcu_version:13,cpu_model:'Cortex-A76',cpu_cores:4,cpu_threads:4,
  cpu_usage:3.4,mem_used:2.86*1024**3,mem_total:7.52*1024**3,ups_available:true,ups_connected:false};
(async()=>{
  const browser=await chromium.launch({headless:true,executablePath:process.env.EDGE_PATH});setBrowser(browser);
  let f;
  try{
    fs.mkdirSync(output,{recursive:true});f=await fixture();const p=f.page;
    f.setDevice(device);
    await p.locator('.session-item[data-sid="fixture-a"] .name').click();
    await p.getByRole('button',{name:'复制命令',exact:true}).waitFor();
    const layout=()=>p.locator('.mcu-upgrade-card').evaluate(card=>{
      const box=el=>{const r=el.getBoundingClientRect();return {x:r.x,y:r.y,w:r.width,h:r.height,right:r.right,bottom:r.bottom};};
      return {card:box(card),overview:box(card.previousElementSibling),next:box(card.nextElementSibling),
        parts:[...card.querySelectorAll('.mcu-upgrade-icon,.mcu-upgrade-details,.mcu-upgrade-versions,.mcu-upgrade-label,.mcu-upgrade-reminder,.mcu-upgrade-copy')].map(box),
        reminder:box(card.querySelector('.mcu-upgrade-reminder')),button:box(card.querySelector('.mcu-upgrade-copy')),
        scrollWidth:card.scrollWidth,clientWidth:card.clientWidth};
    });
    // Layout is driven by pane width, including manual pane resizing and small windows.
    for(const viewport of [900,1180,1600]){
      await p.setViewportSize({width:viewport,height:800});
      for(const theme of ['light','dark','carbonfox','kanagawa','rosepine','edge','obsidian','porcelain','linen','mist','sage']){
        await p.selectOption('#theme-select',theme);
        for(const width of [220,260,280,320,400]){
          await p.locator('#files-pane').evaluate((el,w)=>{el.style.width=w+'px';},width);
          const b=await layout();
          assert(b.overview.bottom<=b.card.y && b.card.bottom<=b.next.y,'Upgrade card stays between overview and resources');
          for(const part of b.parts){
            assert(part.x>=b.card.x && part.right<=b.card.right,JSON.stringify({viewport,theme,width,b}));
            assert(part.y>=b.card.y && part.bottom<=b.card.bottom,'Controls stay inside the card vertically');
          }
          assert(b.scrollWidth<=b.clientWidth+1,'MCU must not introduce horizontal scrolling');
          assert(b.button.h>=29 && b.button.w>=92,'Copy action remains usable');
          report.scenarios.push({viewport,theme,requestedPaneWidth:width,actualCardWidth:b.card.w,
            wrapped:b.button.y>b.reminder.bottom});
        }
      }
    }
    await p.setViewportSize({width:1400,height:816});
    await p.selectOption('#theme-select','light');
    await p.waitForFunction(()=>!document.querySelector('#toasts .toast'));
    for(const [name,width] of [['wide',400],['narrow',260]]){
      await p.locator('#files-pane').evaluate((el,w)=>{el.style.width=w+'px';},width);
      const b=await layout();
      if(name==='wide') assert(Math.abs(b.button.y+b.button.h/2-b.reminder.y-b.reminder.h/2)<1);
      else {
        assert(b.button.y>b.reminder.bottom,'Narrow pane gives the button its own line');
        assert(b.button.w>=b.card.w-28,'Narrow copy button fills the card content width');
      }
      const target=path.join(output,'mcu-layout-'+name+'.png');
      await p.locator('#files-pane').screenshot({path:target});report.captures.push({name,width,path:target});
    }
    await p.selectOption('#theme-select','carbonfox');
    await p.locator('#files-pane').screenshot({path:path.join(output,'mcu-layout-narrow-dark.png')});
    assert.deepEqual(f.evidence.pageErrors,[]);assert.deepEqual(f.evidence.violations,[]);
    report.passed=true;console.log(`PASS ${report.scenarios.length} responsive MCU layouts and wide/narrow captures`);
  }finally{
    if(f)await f.close();await browser.close();
    fs.writeFileSync(path.join(output,'mcu-layout-qa.json'),JSON.stringify(report,null,2));
  }
})().catch(e=>{console.error(e);process.exitCode=1;});

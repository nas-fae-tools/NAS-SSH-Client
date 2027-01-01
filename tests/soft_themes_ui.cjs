'use strict';
const fs=require('node:fs'),path=require('node:path'),Module=require('node:module'),assert=require('node:assert/strict');
const harnessPath=path.join(__dirname,'focus_workspace_ui.cjs');
const h=new Module(harnessPath,module);h.filename=harnessPath;h.paths=Module._nodeModulePaths(__dirname);
h._compile(fs.readFileSync(harnessPath,'utf8').replace('main().catch(error => { console.error(error); process.exitCode = 1; });','module.exports={fixture,chromium,output,setBrowser:b=>browser=b};'),harnessPath);
const {fixture,chromium,output,setBrowser}=h.exports;
const report={checks:[],errors:[],passed:false};
const rgb=s=>s.startsWith('#')?[1,3,5].map(i=>parseInt(s.slice(i,i+2),16)):s.match(/[\d.]+/g).slice(0,3).map(Number);
const luminance=s=>rgb(s).map(v=>{v/=255;return v<=.04045?v/12.92:((v+.055)/1.055)**2.4;}).reduce((a,v,i)=>a+v*[.2126,.7152,.0722][i],0);
const contrast=(a,b)=>{const x=luminance(a),y=luminance(b);return (Math.max(x,y)+.05)/(Math.min(x,y)+.05);};
(async()=>{
 const browser=await chromium.launch({headless:true,executablePath:process.env.EDGE_PATH || 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'});setBrowser(browser);let f;
 try {
  fs.mkdirSync(output,{recursive:true});f=await fixture();const p=f.page;
  const lines=Array.from({length:160},(_,i)=>i===10?'[11:03:10] ERROR disk check: volume1 needs review':`[11:03:${String(i%60).padStart(2,'0')}] systemd: NAS service running · 日志记录 ${i+1}`);
  await f.context.route('**/api/termsnap/**',r=>{const u=new URL(r.request().url());let data={hosts:[]};if(u.pathname.endsWith('/lines'))data={lines,total_lines:160,start:0};if(u.pathname.endsWith('/search'))data={matches:[{line:11,start:11,end:16}],match_total:1,total_lines:160,limited:false};return r.fulfill({json:{ok:true,data}});});
  await p.locator('.session-item[data-sid="fixture-a"] .name').click();
  await p.waitForFunction(()=>TermMgr.attach('fixture-a').receivedData);
  f.writeTerminal('fixture-a','\r\n\x1b[32mNAS service active\x1b[0m\r\n\x1b[33mVolume status warning\x1b[0m\r\n');
  await p.click('#tab-files');
  const file=p.locator('#files-list .file').first(), folder=p.locator('#files-list .dir').first();
  await file.waitFor();
  const themes=await p.locator('#theme-select option').evaluateAll(opts=>opts.map(o=>o.value));
  assert(themes.includes('dark') && themes.length>=11);
  report.selection=[];
  const sample=row=>row.evaluate(el=>{
   const ctx=document.createElement('canvas').getContext('2d');
   // Normalize color(srgb ...), hex and rgb() through the browser's sRGB renderer.
   const color=(...layers)=>{
    ctx.clearRect(0,0,1,1);
    for(const layer of layers){ctx.fillStyle=layer;ctx.fillRect(0,0,1,1);}
    return `rgb(${Array.from(ctx.getImageData(0,0,1,1).data).slice(0,3)})`;
   };
   const style=getComputedStyle(el),bar=style.boxShadow.match(/(?:color|rgb)a?\([^)]+\)/)?.[0];
   const layers=[];
   for(let parent=el;parent;parent=parent.parentElement)layers.unshift(getComputedStyle(parent).backgroundColor);
   return {bg:color(...layers),bar:bar&&color(bar),height:el.offsetHeight,
    ink:['.nm','.sz','.ic'].map(sel=>color(getComputedStyle(el.querySelector(sel)).color)),
    weight:Number(getComputedStyle(el.querySelector('.nm')).fontWeight)};
  });
  for (const theme of themes) {
   await p.selectOption('#theme-select',theme);
   await p.locator('#files-list').evaluate(el=>Promise.all(el.getAnimations().map(a=>a.finished)));
   await folder.click();await p.mouse.move(0,0);
   const normal=await sample(file),selectedDir=await sample(folder);
   await file.hover();const hover=await sample(file);
   await file.click();const selectedHover=await sample(file);
   await p.mouse.move(0,0);const selected=await sample(file);
   assert.equal(await p.locator('#files-list .selected').count(),1);
   assert.equal(await folder.evaluate(el=>el.classList.contains('selected')),false);
   assert.deepEqual(selectedHover,selected,theme);assert.deepEqual(selectedDir,selected,theme);
   assert(!normal.bar && !hover.bar && selected.bar && selected.weight>=600,theme);
   assert.equal(selected.height,38);assert.equal(normal.height,selected.height);
   const ratios={row:contrast(selected.bg,normal.bg),hover:contrast(selected.bg,hover.bg),
    bar:contrast(selected.bg,selected.bar),ink:Math.min(...selected.ink.map(c=>contrast(c,selected.bg)))};
   report.selection.push({theme,normal,hover,selected,ratios});
   await p.locator('#files-list').screenshot({path:path.join(output,`selection-${theme}.png`)});
   assert(ratios.ink>=4.5 && ratios.bar>=3 && ratios.row>=1.4 && ratios.hover>=1.15,`${theme}: ${JSON.stringify(ratios)}`);
  }
  await folder.click();await file.dispatchEvent('dragstart',{dataTransfer:await p.evaluateHandle(()=>new DataTransfer())});
  assert.equal(await p.locator('#files-list .selected.file').count(),1);
  await p.locator('.session-item[data-sid="fixture-b"] .name').click();await p.click('#tab-files');await file.waitFor();
  assert.equal(await p.locator('#files-list .selected').count(),0);
  await p.locator('.session-item[data-sid="fixture-a"] .name').click();await p.click('#tab-files');
  await p.locator('#files-list .selected.file').waitFor();
  console.log(`PASS file and folder selection in ${themes.length} themes, drag selection and session isolation`);
  for(const theme of ['linen','mist','sage']) {
   await p.selectOption('#theme-select',theme);
   assert.equal(await p.locator('html').getAttribute('data-theme'),theme);
   assert((await f.bridges()).some(x=>x.method==='set_theme'&&x.value===theme));
   const palette=await p.evaluate(()=>{const css=getComputedStyle(document.documentElement);const vals={};for(const k of ['bg','panel','panel-solid','panel-2','input-bg','term-bg','term-fg','text','muted','sel-bg'])vals[k]=css.getPropertyValue('--'+k).trim();return {vals,terminal:TermMgr.attach('fixture-a').term.options.theme,minimumContrast:TermMgr.attach('fixture-a').term.options.minimumContrastRatio};});
   assert.equal(palette.terminal.background,palette.vals['term-bg']);assert.equal(palette.terminal.foreground,palette.vals['term-fg']);assert.equal(palette.minimumContrast,4.5);
   for(const key of ['bg','panel','panel-solid','input-bg','term-bg'])assert(luminance(palette.vals[key])<.9,`${theme}/${key} is too close to white`);
   for(const bg of ['bg','panel','panel-solid','panel-2','sel-bg']) {
    assert(contrast(palette.vals.text,palette.vals[bg])>=4.5,`${theme}/text/${bg}`);
    assert(contrast(palette.vals.muted,palette.vals[bg])>=4.5,`${theme}/muted/${bg}`);
   }
   for(const width of [1400,900]) {
    await p.setViewportSize({width,height:816});
    await p.locator('.session-item[data-sid="fixture-a"] .name').click();await p.locator('#tab-tool').click();
    if(await p.locator('#tool-back').isVisible())await p.locator('#tool-back').click();
    const card=await p.locator('.tool-module-card').first().evaluate(el=>{const s=getComputedStyle(el);return {bg:s.backgroundColor,fg:s.color};});
    assert(contrast(card.fg,card.bg)>=4.5);assert(luminance(card.bg)<.9);
    await p.locator('[data-module="snapshot"]').click();assert(await p.locator('#tool-back').isVisible());
    await p.evaluate(()=>SnapMgr.open('theme-preview','20261113-110300.snap'));await p.waitForFunction(()=>SnapMgr.tabs[SnapMgr.currentKey()].loaded);
    await p.locator('#snap-q').fill('ERROR');await p.waitForFunction(()=>SnapMgr.tabs[SnapMgr.currentKey()].searched&&!SnapMgr.tabs[SnapMgr.currentKey()].loading);
    const record=await p.locator('.snap-replay:visible').evaluate(el=>{const s=getComputedStyle(el);const m=getComputedStyle(el.querySelector('mark'));return {bg:s.backgroundColor,fg:s.color,markBg:m.backgroundColor,markFg:m.color};});
    assert(luminance(record.bg)<.9);assert(contrast(record.fg,record.bg)>=4.5);assert(contrast(record.markFg,record.markBg)>=4.5);
    const badge=await p.locator('.session-item .snap-badge').first().evaluate(el=>{const s=getComputedStyle(el);return {bg:s.backgroundColor,fg:s.color};});
    // Modern WebView may serialize the mixed background in color(srgb ...).
    const badgeBackground=badge.bg.startsWith('color(srgb')?'rgb('+badge.bg.match(/[\d.]+/g).slice(0,3).map(v=>Number(v)*255).join(',')+')':badge.bg;
    assert(contrast(badge.fg,badgeBackground)>=4.5,`${theme}: record badge contrast`);
    assert(!await p.evaluate(()=>document.documentElement.scrollWidth>innerWidth+1));
    if(width===1400){await p.waitForFunction(()=>!document.querySelector('#toasts .toast'),null,{timeout:22000});await p.screenshot({path:path.join(output,`soft-theme-${theme}.png`)});}
    report.checks.push({theme,width,record,mainContrast:contrast(palette.vals.text,palette.vals.panel),mutedContrast:contrast(palette.vals.muted,palette.vals.panel)});
   }
  }
  report.errors=f.evidence.pageErrors;assert.deepEqual(report.errors,[]);report.passed=true;
  console.log(`PASS ${report.checks.length} soft theme layouts, colors, terminal sync and save bridge`);
 } finally {if(f)await f.close();await browser.close();fs.writeFileSync(path.join(output,'soft-themes-ui.json'),JSON.stringify(report,null,2));}
})().catch(e=>{console.error(e);process.exitCode=1;});

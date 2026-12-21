import puppeteer from '/Users/nugroho/.pi/agent/skills/browser-tools/node_modules/puppeteer-core/lib/puppeteer/puppeteer-core.js';
import assert from 'node:assert/strict';
const root=new URL('../',import.meta.url).pathname;
const reportRequests=[];
const base=process.env.TEST_URL;
assert.equal(base,'http://localhost:8096');
const browser=await puppeteer.connect({browserURL:'http://127.0.0.1:9223'}), context=await browser.createBrowserContext(), page=await context.newPage();
const errors=[];page.on('pageerror',e=>errors.push(e.message));page.on('dialog',d=>d.accept());
await page.setRequestInterception(true);
page.on('request',r=>{
 const url=new URL(r.url());
 if(url.pathname.endsWith('/production/report')) reportRequests.push(url.searchParams.get('view'));
 return url.origin===base ? r.continue() : r.abort();
});
async function set(id,value){await page.$eval('#'+id,(e,v)=>{e.value=v;e.dispatchEvent(new Event('input',{bubbles:true}));e.dispatchEvent(new Event('change',{bubbles:true}));},value);}
async function tap(selector){
 const section=await page.$eval(selector,e=>e.closest('[data-section-group="production"]')?.dataset.section);
 if(section && !await page.$eval(`.section-button[data-section-target="production:${section}"]`,e=>e.getAttribute('aria-pressed')==='true')) {
  await page.click(`.section-button[data-section-target="production:${section}"]`);
  await page.waitForFunction(s=>document.querySelector(`.section-button[data-section-target="production:${s}"]`).getAttribute('aria-pressed')==='true',{},section);
 }
 await page.$eval(selector,e=>e.scrollIntoView({block:'center'}));
 const r=await page.$eval(selector,e=>{const r=e.getBoundingClientRect(),x=r.x+r.width/2,y=r.y+r.height/2,hit=document.elementFromPoint(x,y);return {x,y,w:r.width,h:r.height,hit:e===hit||e.contains(hit)};});
 assert.ok(r.w>=44&&r.h>=44&&r.hit,JSON.stringify({selector,...r}));await page.touchscreen.tap(r.x,r.y);
 await new Promise(resolve=>setTimeout(resolve,100));
}
// "+ Tambah jadwal shift" is a collapsed editor; a real admin opens it before saving.
async function openShiftEditor(){if(!await page.$eval('#production-shift-editor',e=>e.open))await tap('#production-shift-editor > summary');}
async function login(user){await page.type('#username',user);await page.type('#password',process.env[user==='admin'?'TEST_ADMIN_PASSWORD':'TEST_VIEWER_PASSWORD']);await page.click('#login-form button');await page.waitForSelector('#app-screen:not([hidden])');await page.click('[data-page="production"]');await page.waitForFunction(()=>document.getElementById('production-table').children.length>0);}
async function filter(day) {
 await set('production-day',day);
 const loaded=page.waitForResponse(r=>r.url().includes('/production/report?')&&new URL(r.url()).searchParams.get('day')===day&&new URL(r.url()).searchParams.get('view')==='shift');
 await tap('#production-filter button');await loaded;
 await page.waitForFunction(()=>!document.getElementById('production-error').textContent);
}
try {
 await page.setViewport({width:390,height:844,isMobile:true,hasTouch:true});await page.goto(base+'/shelly/',{waitUntil:'networkidle0'});await login('admin');
 const day=await page.evaluate(()=>new Intl.DateTimeFormat('en-CA',{timeZone:'Asia/Jakarta',year:'numeric',month:'2-digit',day:'2-digit'}).format(new Date(Date.now()-2*86400000)));
 assert.equal(await page.$('#production-view'),null);
 await page.waitForFunction(()=>document.getElementById('production-table').textContent.includes('Belum ada jadwal shift'));
 assert.equal(await page.$eval('#production-save',e=>e.disabled),true);
 assert.equal(await page.$eval('#production-entry-hour',e=>e.options.length),1);
 await page.screenshot({path:root+'private/shift-only-empty-mobile.png',fullPage:true});
 await tap('#production-workers-panel > summary');await tap('#production-worker-editor > summary');await set('production-worker-name','Operator Shift');await tap('#production-worker-save');
 await page.waitForFunction(()=>document.getElementById('production-worker-list').textContent.includes('Operator Shift'));
 await tap('#production-shift-settings > summary');await openShiftEditor();
 assert.equal(await page.$eval('#production-shift-time',e=>e.value),'');
 await set('production-shift-time','06:30');await set('production-shift-day',day);
 assert.ok(await page.$eval('#production-shift-preview',e=>e.textContent.includes('18:30')&&e.textContent.includes('(+1 hari)')));
 for (const width of [320,390,1440]) {
  await page.setViewport({width,height:900,isMobile:true,hasTouch:true});
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false,`overflow ${width}`);
  await page.$eval('#production-shift-settings',e=>e.scrollIntoView({block:'start'}));await page.screenshot({path:root+`private/shift-settings-${width}.png`});
 }
 await page.setViewport({width:390,height:844,isMobile:true,hasTouch:true});
 await tap('#production-shift-save');await page.waitForFunction(()=>document.getElementById('production-shift-feedback').textContent.includes('Jadwal tersimpan'));
 await filter(day);await page.waitForFunction(()=>document.getElementById('production-report-title').textContent.includes('per shift'));
 await page.waitForFunction(()=>document.querySelectorAll('#production-table tr').length===2);
 await page.waitForSelector('#production-table [data-production-edit]');
 const recordStart=await page.$$eval('#production-table tr',els=>els.find(e=>e.textContent.includes('Shift 1')).querySelector('[data-production-edit]').dataset.productionEdit);
 await tap(`#production-table [data-production-edit="${recordStart}"]`);
 await page.select('#production-entry-operator',await page.$eval('#production-entry-operator',e=>e.options[1].value));
 await set('production-entry-kg','1000,5');await tap('#production-save');
 await page.waitForFunction(()=>document.getElementById('production-entry-feedback').textContent.includes('tersimpan'));
 assert.ok(await page.$eval('#production-count',e=>e.textContent.includes('1 shift')));
 const saved=await page.evaluate(async day=>(await(await fetch('/shelly/api/production/report?day='+day+'&view=shift')).json()).rows.find(r=>r.entry_count),day);
 assert.equal(saved.kg,1000.5);assert.equal(saved.end-saved.start,43200);assert.equal(saved.operator_name,'Operator Shift');
 // Riwayat rows open a detail dialog; correction/audit actions live inside it.
 await page.click('.section-button[data-section-target="production:history"]');await page.waitForSelector('[data-history-detail="entry-1"]');
 await tap('[data-history-detail="entry-1"]');await page.waitForSelector('#production-detail-dialog[open] [data-history-edit]');
 await tap('#production-detail-actions [data-history-edit]');assert.equal(await page.$eval('#production-entry-day',e=>e.disabled),false);assert.equal(await page.$eval('#production-entry-hour',e=>e.disabled),false);
 await set('production-entry-kg','900');await set('production-reason','Koreksi hasil timbangan');await tap('#production-save');
 await page.waitForFunction(()=>document.getElementById('production-entry-feedback').textContent.includes('tersimpan'));
 await page.click('.section-button[data-section-target="production:history"]');await page.waitForSelector('[data-history-detail="entry-1"]');
 await tap('[data-history-detail="entry-1"]');await page.waitForSelector('#production-detail-dialog[open] [data-history-audit]');
 await tap('#production-detail-actions [data-history-audit]');await page.waitForFunction(()=>document.getElementById('production-detail-versions').textContent.includes('Versi 2'));
 await tap('#production-detail-close');
 const csv=await page.evaluate(async()=>await(await fetch(document.getElementById('production-export').href)).text());assert.ok(csv.includes('jam_selesai_WIB')&&csv.includes('Operator Shift'));
 await page.setViewport({width:390,height:844,isMobile:true,hasTouch:true});await page.$eval('#production-entry-panel',e=>e.scrollIntoView({block:'start'}));await page.screenshot({path:root+'private/shift-report-mobile.png',fullPage:true});
 // No hourly selector/rows. Legacy API remains readable, not exposed as a UI mode.
 assert.equal(await page.$('#production-view'),null);
 assert.equal(await page.$$eval('#production-table tr',els=>els.every(e=>e.querySelector('th')?.textContent.includes('Shift'))),true);
 const hourly=await page.evaluate(async day=>(await(await fetch('/shelly/api/production/report?day='+day+'&view=hourly')).json()).rows,day);
 assert.ok(hourly.filter(r=>r.start>=Number(recordStart)).every(r=>r.kg===null&&!r.can_input));
 await filter(day);await page.waitForFunction(()=>document.getElementById('production-report-title').textContent.includes('per shift'));
 // Future schedule appends; current schedule history is preserved.
 const future=await page.evaluate(()=>new Intl.DateTimeFormat('en-CA',{timeZone:'Asia/Jakarta',year:'numeric',month:'2-digit',day:'2-digit'}).format(new Date(Date.now()+86400000)));
 if (!await page.$eval('#production-shift-settings',e=>e.open)) await tap('#production-shift-settings > summary');
 await openShiftEditor();await set('production-shift-day',future);await page.select('#production-shift-count','3');await set('production-shift-time','08:00');await tap('#production-shift-save');
 await page.waitForFunction(()=>document.getElementById('production-shift-feedback').textContent.includes('batas akhir'));
 await openShiftEditor();await set('production-shift-time','06:30');await tap('#production-shift-save');await page.waitForFunction(()=>document.getElementById('production-shift-list').textContent.includes('3 shift'));
 await page.focus('#production-shift-settings > summary');await page.keyboard.press('Enter');assert.equal(await page.$eval('#production-shift-settings',e=>e.open),false);
 await page.keyboard.press('Space');assert.equal(await page.$eval('#production-shift-settings',e=>e.open),true);
 for (const width of [320,390,1440]) {await page.setViewport({width,height:900,isMobile:true,hasTouch:true});assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);}
 await page.evaluate(()=>window.scrollTo(0,0));await page.click('#logout');await page.waitForSelector('#login-screen:not([hidden])');await login('viewer');
 assert.equal(await page.$$eval('[data-production-admin]',els=>els.every(e=>e.hidden)),true);
 assert.equal(await page.$$eval('[data-production-edit],[data-production-audit]',els=>els.length),0);
 assert.ok(reportRequests.every(view=>view==='shift'||view==='hourly')); // hourly is explicit legacy API probe above only.
 assert.equal(reportRequests.filter(view=>view==='hourly').length,1);
 assert.equal(await page.$('#production-view'),null);
 assert.deepEqual(errors,[]);console.log(JSON.stringify({passed:true,base,viewports:[320,390,1440],errors}));
} catch(e) { console.error('FAIL',e); console.error(await page.evaluate(()=>({day:document.getElementById('production-day').value,rows:document.getElementById('production-table').textContent,error:document.getElementById('production-error').textContent,feedback:document.getElementById('production-entry-feedback').textContent}))); throw e; } finally {await context.close();await browser.disconnect();}

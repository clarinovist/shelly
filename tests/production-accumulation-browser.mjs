import puppeteer from '/Users/nugroho/.pi/agent/skills/browser-tools/node_modules/puppeteer-core/lib/puppeteer/puppeteer-core.js';
import assert from 'node:assert/strict';
const base=process.env.TEST_URL;assert.equal(base,'http://localhost:8101');
const browser=await puppeteer.connect({browserURL:'http://127.0.0.1:9223'}),context=await browser.createBrowserContext(),page=await context.newPage();
const errors=[];page.on('pageerror',e=>errors.push(e.message));page.on('dialog',d=>d.accept());
await page.setRequestInterception(true);let simulateLostResponse=false;
page.on('request',async r=>{
 if(simulateLostResponse&&r.method()==='POST'&&new URL(r.url()).pathname.endsWith('/production/shifts/entries')){
  simulateLostResponse=false;
  const saved=await fetch(r.url(),{method:'POST',headers:r.headers(),body:r.postData()});assert.equal(saved.status,200);
  return r.abort('failed'); // Server committed; browser did not receive the receipt.
 }
 return new URL(r.url()).origin===base||r.url().startsWith('data:')?r.continue():r.abort();
});
async function set(selector,value){await page.$eval(selector,(e,v)=>{e.value=v;e.dispatchEvent(new Event('input',{bubbles:true}));e.dispatchEvent(new Event('change',{bubbles:true}));},value);}
async function click(selector){
 await page.$eval(selector,e=>e.scrollIntoView({block:'center'}));
 const b=await page.$eval(selector,e=>{const r=e.getBoundingClientRect(),x=r.x+r.width/2,y=r.y+r.height/2,h=document.elementFromPoint(x,y);return{x,y,hit:e===h||e.contains(h)};});
 assert.ok(b.hit,selector+' obstructed');
 if(page.viewport().hasTouch)await page.touchscreen.tap(b.x,b.y);else await page.mouse.click(b.x,b.y);
 await new Promise(r=>setTimeout(r,100));
}
async function section(name){await click(`.section-button[data-section-target="production:${name}"]`);}
async function history(){await section('history');await page.waitForFunction(()=>document.querySelectorAll('#production-history-list [data-history-detail]').length>=2);}
async function login(user){await page.type('#username',user);await page.type('#password',`isolated-${user}-password`);await click('#login-form button');await page.waitForSelector('#app-screen:not([hidden])');await click('[data-page="production"]');}
try{
 await page.setViewport({width:1440,height:1000});await page.goto(base+'/shelly/',{waitUntil:'networkidle0'});await login('admin');
 const day=process.env.TEST_DAY;
 await section('report');await set('#production-day',day);await click('#production-filter button');await page.waitForSelector('[data-production-edit]');
 for(const kg of ['100','150']){
  await click('#production-table [data-production-edit]');
  await page.select('#production-entry-operator','1');await page.select('[data-line-field="item_id"]','1');await set('[data-line-field="kg"]',kg);
  assert.equal(await page.$eval('#production-reason',e=>e.required),false);
  await click('#production-save');await page.waitForFunction(()=>document.getElementById('production-entry-feedback').textContent.includes('tersimpan'));
  await section('report');
 }
 const report=await page.evaluate(async d=>(await fetch('/shelly/api/production/report?view=shift&day='+d)).json(),day);
 assert.equal(report.rows[0].kg,250);assert.equal(report.rows[0].kwh,80);assert.equal(report.rows[0].entry_count,2);
 await history();assert.equal(await page.$$eval('#production-history-list [data-history-detail]',e=>e.length),2);
 await click('[data-history-detail="entry-1"]');await click('[data-history-edit="entry-1"]');
 assert.equal(await page.$eval('#production-entry-day',e=>e.disabled),false);assert.equal(await page.$eval('#production-entry-hour',e=>e.disabled),false);
 await set('[data-line-field="kg"]','80');await set('#production-reason','Koreksi timbangan');
 await click('#production-save');await page.waitForFunction(()=>document.getElementById('production-entry-feedback').textContent.includes('tersimpan'));
 await history();await click('[data-history-detail="entry-1"]');await click('[data-history-audit="entry-1"]');await page.waitForFunction(()=>document.getElementById('production-detail-versions').textContent.includes('Versi 2'));
 await click('#production-detail-close');await click('[data-history-detail="entry-2"]');await click('[data-history-cancel="entry-2"]');await set('#production-cancel-reason','Input kedua salah');await click('#production-cancel-submit');
 await page.waitForFunction(()=>!document.getElementById('production-cancel-dialog').open&&document.getElementById('production-history-list').textContent.includes('Dibatalkan'));
 await section('report');await page.waitForFunction(()=>document.getElementById('production-kg').textContent==='80,000');
 const result=await page.evaluate(async d=>(await fetch('/shelly/api/production/report?view=shift&day='+d)).json(),day);
 assert.equal(result.rows[0].kwh,80);assert.equal(result.rows[0].kg,80);assert.equal(result.rows[0].entry_count,1);
 const csv=await page.evaluate(async()=>(await fetch(document.getElementById('production-export').href)).text());assert.ok(csv.includes('jumlah_input_aktif'));
 for(const width of [320,375,768,1440]){
  await page.setViewport({width,height:900,isMobile:width<768,hasTouch:width<768});
  await page.waitForSelector('#app-screen:not([hidden])');await click('[data-page="production"]');
  for(const name of ['report','history','entry','manage']){await section(name);assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false,`${width}/${name}`);}
 }
 // Mobile actual additional submission, not just layout inspection.
 await page.setViewport({width:375,height:900,isMobile:true,hasTouch:true});await page.waitForSelector('#app-screen:not([hidden])');await click('[data-page="production"]');await section('report');await set('#production-day',day);await click('#production-filter button');await page.waitForFunction(d=>document.getElementById('production-kg').textContent==='80,000',{},day);await click('#production-table [data-production-edit]');
 await page.select('#production-entry-operator','1');await page.select('[data-line-field="item_id"]','1');await set('[data-line-field="kg"]','20');
 simulateLostResponse=true;await click('#production-save');
 await page.waitForFunction(()=>document.getElementById('production-entry-feedback').textContent.includes('periksa Riwayat dahulu'));
 await click('#production-save');await page.waitForFunction(()=>document.getElementById('production-entry-feedback').textContent.includes('tersimpan'));
 await section('report');await page.waitForFunction(()=>document.getElementById('production-kg').textContent==='100,000');
 await page.screenshot({path:'private/accumulation-report-375.png',fullPage:true});
 // Admin can correct the date/shift; identity stays the same and the move is audited.
 await history();await click('[data-history-detail="entry-3"]');await click('[data-history-edit="entry-3"]');
 const targetDay=await page.evaluate(d=>{const value=new Date(d+'T00:00:00+07:00');value.setDate(value.getDate()+1);return new Intl.DateTimeFormat('en-CA',{timeZone:'Asia/Jakarta',year:'numeric',month:'2-digit',day:'2-digit'}).format(value);},day);
 const targetPeriod=await page.evaluate(async d=>{const data=await(await fetch('/shelly/api/production/report?view=shift&day='+d)).json();return 'shift:'+data.rows.find(r=>r.can_input).start;},targetDay);
 await set('#production-entry-day',targetDay);await page.waitForFunction(v=>[...document.querySelectorAll('#production-entry-hour option')].some(o=>o.value===v),{},targetPeriod);await page.select('#production-entry-hour',targetPeriod);
 await set('#production-reason','Tanggal input sebelumnya salah');await click('#production-save');await page.waitForFunction(()=>document.getElementById('production-entry-feedback').textContent.includes('tersimpan'));
 const moved=await page.evaluate(async({day,targetDay,targetPeriod})=>({report:await(await fetch('/shelly/api/production/report?view=shift&day='+targetDay)).json(),audit:await(await fetch('/shelly/api/production/shifts/entries/3/audit')).json()}),{day,targetDay,targetPeriod});
 assert.equal(moved.report.summary.kg,20);const movedRow=moved.report.rows.find(r=>'shift:'+r.start===targetPeriod);assert.equal(movedRow.kg,20);assert.ok(moved.audit[0].before_period&&moved.audit[0].after_period);assert.notEqual(JSON.parse(moved.audit[0].before_period).day,JSON.parse(moved.audit[0].after_period).day);
 await history();await click('[data-history-detail="entry-3"]');await click('[data-history-audit="entry-3"]');await page.waitForFunction(()=>document.getElementById('production-detail-versions').textContent.includes('Periode:'));await click('#production-detail-close');
 await click('#logout');await page.waitForSelector('#login-screen:not([hidden])');await login('viewer');await history();
 assert.equal(await page.$('[data-history-edit]'),null);assert.equal(await page.$('[data-history-cancel]'),null);
 assert.deepEqual(errors,[]);console.log(JSON.stringify({passed:true,inputs:3,totalAfterCorrectionCancel:100,dateCorrection:true,energyOnce:80,lostResponseRetry:true,widths:[320,375,768,1440],errors}));
}catch(e){console.error(await page.evaluate(()=>({day:document.getElementById('production-day').value,kg:document.getElementById('production-kg').textContent,feedback:document.getElementById('production-entry-feedback').textContent})));await page.screenshot({path:'private/accumulation-browser-failure.png',fullPage:true});throw e;}finally{await context.close();await browser.disconnect();}

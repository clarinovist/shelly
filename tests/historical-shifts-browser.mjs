import puppeteer from '/Users/nugroho/.pi/agent/skills/browser-tools/node_modules/puppeteer-core/lib/puppeteer/puppeteer-core.js';
import assert from 'node:assert/strict';
const base=process.env.TEST_URL;assert.equal(base,'http://localhost:8102');
const browser=await puppeteer.connect({browserURL:'http://127.0.0.1:9223'}),context=await browser.createBrowserContext(),page=await context.newPage();
const errors=[],mutations=[];page.on('pageerror',e=>errors.push(e.message));page.on('dialog',d=>d.dismiss());
await page.setRequestInterception(true);page.on('request',r=>{
 const u=new URL(r.url());if(u.origin!==base&&!r.url().startsWith('data:'))return r.abort();
 if(!['GET','HEAD'].includes(r.method())&&!/\/api\/(login|logout)$/.test(u.pathname)){mutations.push(u.pathname);return r.abort();}
 return r.continue();
});
async function click(selector){
 await page.$eval(selector,e=>e.scrollIntoView({block:'center'}));
 const p=await page.$eval(selector,e=>{const r=e.getBoundingClientRect(),x=r.x+r.width/2,y=r.y+r.height/2,h=document.elementFromPoint(x,y);return{x,y,hit:e===h||e.contains(h)};});
 assert.ok(p.hit,selector+' obstructed');if(page.viewport().hasTouch)await page.touchscreen.tap(p.x,p.y);else await page.mouse.click(p.x,p.y);
 await new Promise(r=>setTimeout(r,150));
}
async function section(name){await click(`.section-button[data-section-target="production:${name}"]`);}
async function set(id,value){await page.$eval('#'+id,(e,v)=>{e.value=v;e.dispatchEvent(new Event('change',{bubbles:true}));},value);}
async function login(user){await page.type('#username',user);await page.type('#password',`isolated-${user}-password`);await click('#login-form button');await page.waitForSelector('#app-screen:not([hidden])');await click('[data-page="production"]');}
async function filter(){await section('report');await set('production-day',process.env.TEST_DAY);await click('#production-filter button');await page.waitForFunction(()=>document.getElementById('production-kg').textContent==='900,000');}
try{
 await page.setViewport({width:1440,height:1000});await page.goto(base+'/shelly/',{waitUntil:'networkidle0'});await login('admin');
 const before=await page.evaluate(async()=>({history:await(await fetch('/shelly/api/production/history')).json(),schedules:await(await fetch('/shelly/api/production/shifts/schedules')).json()}));
 for(const width of [320,375,768,1440]){
  await page.setViewport({width,height:900,isMobile:width<768,hasTouch:width<768});await page.waitForSelector('#app-screen:not([hidden])');await click('[data-page="production"]');await filter();
  assert.equal(await page.$$eval('#production-table tr',es=>es.length),2);
  assert.equal(await page.$$eval('#production-table .badge.neutral',es=>es.filter(e=>e.textContent==='Rekap historis').length),2);
  assert.equal(await page.$('#production-table [data-production-edit]'),null);
  if(await page.$eval('#production-calculation-help',e=>e.open))await click('#production-calculation-help > summary');
  assert.equal(await page.$eval('#production-historical-note',e=>e.checkVisibility()),false);
  await click('[data-historical-help]');
  assert.ok(await page.$eval('#production-historical-note',e=>e.checkVisibility()&&e.textContent.includes('bukan waktu kirim')));
  await click('#production-calculation-help > summary');
  assert.equal(await page.$eval('#production-audit-panel',e=>e.checkVisibility()),false);
  const bounds=await page.$$eval('#production-table tr',es=>es.map(row=>{
   const badge=row.querySelector('th .badge').getBoundingClientRect(),button=row.querySelector('.production-row-actions button').getBoundingClientRect(),cell=row.querySelector('th').getBoundingClientRect();
   return {badgeInside:badge.left>=cell.left&&badge.right<=cell.right,overlap:badge.left<button.right&&badge.right>button.left&&badge.top<button.bottom&&badge.bottom>button.top};
  }));assert.ok(bounds.every(r=>r.badgeInside&&!r.overlap),JSON.stringify(bounds));
  const report=await page.evaluate(async day=>(await fetch('/shelly/api/production/report?view=shift&day='+day)).json(),process.env.TEST_DAY);
  assert.deepEqual(report.rows.map(r=>r.kg),[200,700]);assert.deepEqual(report.rows.map(r=>r.kwh),[80,120]);
  assert.ok(report.rows.every(r=>r.historical&&!r.can_input));
  const csv=await page.evaluate(async()=>(await fetch(document.getElementById('production-export').href)).text());assert.ok(csv.includes('rekap_historis')&&csv.includes('legacy:'));
  await click('#production-table [data-section-target="production:history"]');await page.waitForFunction(()=>document.querySelectorAll('#production-history-list tr').length===4);
  assert.ok(await page.$$eval('#production-history-list th',es=>es.every(e=>!e.textContent.includes('WIB')&&!e.textContent.includes('Laporan lama')&&e.querySelector('small')?.textContent.includes('Per jam'))));
  await click('[data-history-detail]');
  assert.ok(await page.$eval('#production-detail-content',e=>e.textContent.includes('WIB')&&e.textContent.includes('Laporan lama')));
  assert.equal(await page.$('[data-history-edit]'),null);
  await click('#production-detail-close'); // No fake shift correction for legacy source.
  await section('entry');await set('production-entry-day',process.env.TEST_DAY);await page.waitForFunction(()=>document.getElementById('production-entry-hour').options.length===1&&document.getElementById('production-save').disabled);
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
  if(width===375){await filter();await page.$eval('#production-table-region',e=>e.scrollLeft=0);await page.evaluate(()=>window.scrollTo(0,0));await page.screenshot({path:'private/historical-shifts-mobile.png',fullPage:true});}
 }
 const after=await page.evaluate(async()=>({history:await(await fetch('/shelly/api/production/history')).json(),schedules:await(await fetch('/shelly/api/production/shifts/schedules')).json()}));assert.deepEqual(after,before);
 await click('#logout');await page.waitForSelector('#login-screen:not([hidden])');await login('viewer');await filter();
 assert.equal(await page.$('#production-table [data-production-edit]'),null);
 assert.equal(await page.$$eval('[data-production-admin]',es=>es.every(e=>!e.checkVisibility())),true);
 assert.deepEqual(errors,[]);assert.deepEqual(mutations,[]);
 console.log(JSON.stringify({passed:true,widths:[320,375,768,1440],kg:900,kwh:200,originalHistoryUnchanged:true,viewer:true,errors,mutations}));
}catch(e){console.error(await page.evaluate(()=>({feedback:document.getElementById('production-error').textContent,day:document.getElementById('production-day').value,kg:document.getElementById('production-kg').textContent})));throw e;}finally{await context.close();await browser.disconnect();}

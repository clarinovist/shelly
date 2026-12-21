import puppeteer from '/Users/nugroho/.pi/agent/skills/browser-tools/node_modules/puppeteer-core/lib/puppeteer/puppeteer-core.js';
import assert from 'node:assert/strict';
import {readFile,writeFile} from 'node:fs/promises';
const dir='private/list-workspaces-browser',base=process.env.TEST_URL;assert.equal(base,'http://localhost:8117');
const fixture=JSON.parse(await readFile(dir+'/fixture.json','utf8'));
const browser=await puppeteer.connect({browserURL:'http://127.0.0.1:9223'}),context=await browser.createBrowserContext(),page=await context.newPage();
const errors=[],external=[],mutations=[],checks=[];let delayNextHistory=false,failNextAlerts=false,failNextAudit=false;
page.on('pageerror',e=>errors.push(e.message));page.on('dialog',d=>d.dismiss());
await page.setRequestInterception(true);
page.on('request',async r=>{
 const u=new URL(r.url());if(u.protocol==='data:')return r.continue();if(u.origin!==base){external.push(u.origin);return r.abort();}
 if(!['GET','HEAD'].includes(r.method())&&!/\/api\/(login|logout)$/.test(u.pathname)){mutations.push(u.pathname);return r.abort();}
 if(failNextAlerts&&u.pathname.endsWith('/alerts/history')){failNextAlerts=false;return r.respond({status:503,contentType:'application/json',body:'{"detail":"Fixture unavailable"}'});}
 if(failNextAudit&&u.pathname.endsWith('/audit')){failNextAudit=false;return r.respond({status:503,contentType:'application/json',body:'{"detail":"Audit fixture unavailable"}'});}
 if(delayNextHistory&&u.pathname.endsWith('/production/history')){delayNextHistory=false;await new Promise(resolve=>setTimeout(resolve,650));}
 return r.continue();
});
const wait=()=>new Promise(r=>setTimeout(r,130));
async function click(s){await page.waitForSelector(s,{visible:true});await page.$eval(s,e=>e.scrollIntoView({block:'center',inline:'center'}));const p=await page.$eval(s,e=>{const r=e.getBoundingClientRect(),x=r.x+r.width/2,y=r.y+r.height/2,h=document.elementFromPoint(x,y);return{x,y,hit:h===e||e.contains(h)};});assert.ok(p.hit,`Obstructed ${s}`);if(page.viewport().hasTouch)await page.touchscreen.tap(p.x,p.y);else await page.mouse.click(p.x,p.y);await wait();}
async function set(s,v){await page.$eval(s,(e,v)=>{e.value=v;e.dispatchEvent(new Event('input',{bubbles:true}));},v);}
async function ready(){await page.waitForFunction(()=>!document.getElementById('refresh').disabled);}
async function go(name){await ready();await click(`[data-page="${name}"]`);await ready();}
async function section(name){await click(`.section-button[data-section-target="${name}"]`);}
async function open(id){if(!await page.$eval('#'+id,e=>e.open))await click('#'+id+' > summary');}
async function login(user){await page.type('#username',user);await page.type('#password',`isolated-${user}-password`);await click('#login-form button');await page.waitForSelector('#app-screen:not([hidden])');await ready();await click('#pause');}
async function historyReady(){await page.waitForFunction(()=>document.getElementById('production-history-list').getAttribute('aria-busy')==='false');}
async function alertsReady(){await page.waitForFunction(()=>document.getElementById('alert-list').getAttribute('aria-busy')==='false');}
async function snap(name,id){await page.$eval(id,e=>e.scrollIntoView({block:'start'}));await page.screenshot({path:`${dir}/${name}.png`});}
try{
 await page.setViewport({width:1440,height:900});await page.goto(base+'/shelly/',{waitUntil:'networkidle0'});await login('admin');
 await go('alerts');await alertsReady();
 assert.equal(await page.$$eval('#alert-list [data-ack]',es=>es.length),1);assert.match(await page.$eval('#alert-list td',e=>e.firstChild.textContent),/kejadian sintetis 1$/);
 await click('[data-alert-mode="all"]');await alertsReady();assert.equal(await page.$$eval('#alert-list tr',es=>es.length),25);
 await click('#alert-pages-top [data-next]');await alertsReady();assert.match(await page.$eval('#alert-pages-top',e=>e.textContent),/26–50 dari 125/);
 await page.select('#alert-pages-top-size','50');await alertsReady();assert.equal(await page.$$eval('#alert-list tr',es=>es.length),50);
 await open('alert-filters');await page.select('#alert-status','resolved');await click('#alert-filter [type="submit"]');await alertsReady();assert.match(await page.$eval('#alert-pages-top',e=>e.textContent),/124 kejadian/);
 await set('#alert-start','2099-01-01');await click('#alert-filter [type="submit"]');await alertsReady();assert.match(await page.$eval('#alert-list',e=>e.textContent),/Tidak ada/);
 await click('#alert-reset');await alertsReady();assert.match(await page.$eval('#alert-applied',e=>e.textContent),/Aktif/);
 failNextAlerts=true;await click('[data-alert-mode="all"]');await alertsReady();assert.match(await page.$eval('#alert-feedback',e=>e.textContent),/Fixture unavailable/);
 await click('[data-alert-mode="active"]');await alertsReady();
 checks.push('old active alarm, pagination, page size, filters, empty/error recovery');
 await go('production');await section('production:history');await historyReady();
 assert.equal(await page.$eval('#production-history-filters',e=>e.open),false);
 assert.equal(await page.$$eval('[data-history-detail]',es=>es.length),25);
 assert.match(await page.$eval('#production-history-pages-top',e=>e.textContent),/1–25 dari 1000/);
 await click('#production-history-pages-bottom [data-next]');await historyReady();assert.match(await page.$eval('#production-history-pages-top',e=>e.textContent),/26–50/);
 await page.select('#production-history-pages-top-size','50');await historyReady();assert.equal(await page.$$eval('[data-history-detail]',es=>es.length),50);
 await page.select('#production-history-pages-top-size','10');await historyReady();assert.equal(await page.$$eval('[data-history-detail]',es=>es.length),10);
 await click('[data-history-detail="entry-'+fixture.selectedAuditEntry+'"]');await click('[data-history-audit]');
 await page.waitForFunction(()=>document.querySelectorAll('#production-detail-versions > article').length===10);
 assert.match(await page.$eval('#production-detail-versions',e=>e.textContent),/Versi 40/);
 await click('#production-audit-pages [data-next]');await page.waitForFunction(()=>document.getElementById('production-detail-versions').textContent.includes('Versi 30'));
 assert.equal(await page.$$eval('#production-detail-versions > article',es=>es.length),10);
 failNextAudit=true;await click('#production-audit-pages [data-next]');await page.waitForFunction(()=>document.getElementById('production-detail-feedback').textContent.includes('Audit fixture unavailable'));
 assert.equal(await page.$$eval('#production-detail-versions > article',es=>es.length),0);
 await click('[data-history-audit]');await page.waitForFunction(()=>document.getElementById('production-detail-versions').textContent.includes('Versi 40'));
 await page.keyboard.press('Escape');await wait();assert.equal(await page.$eval('#production-detail-dialog',e=>e.open),false);
 assert.equal(await page.evaluate(()=>document.activeElement.dataset.historyDetail),'entry-'+fixture.selectedAuditEntry);
 await open('production-history-filters');await page.select('#production-history-status','cancelled');await click('#production-history-filter [type="submit"]');await historyReady();
 assert.match(await page.$eval('#production-history-pages-top',e=>e.textContent),/100 laporan/);
 const csv=await page.evaluate(async()=>(await fetch(document.getElementById('production-history-export').href)).text());assert.equal(csv.trim().split('\n').length,101);
 // Unsaved filters must not change export or applied summary.
 const href=await page.$eval('#production-history-export',e=>e.href);await page.select('#production-history-status','active');assert.equal(await page.$eval('#production-history-export',e=>e.href),href);
 delayNextHistory=true;await click('#production-history-filter [type="submit"]');await page.select('#production-history-status','all');await click('#production-history-filter [type="submit"]');await historyReady();await new Promise(r=>setTimeout(r,900));assert.match(await page.$eval('#production-history-pages-top',e=>e.textContent),/1000 laporan/);
 checks.push('1000 history entries, 10/25/50 page sizes, CSV all matches, audit 10/40 and error recovery, Escape/focus, stale response');
 for(const width of [320,390,768,1440]){
  await page.setViewport({width,height:900,isMobile:width<768,hasTouch:width<768});await page.waitForSelector('#app-screen:not([hidden])');
  await go('production');await section('production:history');await historyReady();
  if(await page.$eval('#production-history-filters',e=>e.open))await click('#production-history-filters > summary');
  await click(width<768?'#production-history-pages-bottom [data-next]':'#production-history-pages-top [data-next]');await historyReady();
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
  const table='#production-history-table';await page.$eval(table,e=>e.parentElement.scrollIntoView({block:'center'}));
   if(width<768){
    const phone=await page.evaluate(()=>{const region=document.getElementById('production-history-table').parentElement,row=document.querySelector('#production-history-list tr');const inside=label=>{const r=row.querySelector('[data-label="'+label+'"]').getBoundingClientRect();return r.left>=0&&r.right<=innerWidth;};return{fits:region.scrollWidth<=region.clientWidth+1,values:['Operator','Total kg','Status'].every(inside)};});
    assert.ok(phone.fits&&phone.values,'riwayat ponsel: tanpa geser dan operator, kg, status harus terlihat: '+JSON.stringify(phone));
   }
  await click('[data-history-detail]');assert.equal(await page.$eval('#production-detail-dialog',e=>e.open),true);await page.keyboard.press('Escape');await wait();
  if(width===390)await snap('history-390','#production-history-applied');
  await section('production:manage');await open('production-shift-settings');
  assert.equal(await page.$eval('#production-shift-list',e=>!!e.closest('form')),false);
  assert.equal(await page.$$eval('#production-shift-list tbody th',es=>es.length),10);
  assert.match(await page.$eval('#production-shift-current',e=>e.textContent),/Saat ini: 2 shift/);
  await click('#production-shift-list-next');assert.match(await page.$eval('#production-shift-list-count',e=>e.textContent),/11–20 dari 30/);await click('#production-shift-list-prev');
  await open('production-shift-editor');await set('#production-shift-time','08:00');await section('production:report');await section('production:manage');assert.equal(await page.$eval('#production-shift-time',e=>e.value),'08:00');await click('#production-shift-editor > summary');
  await open('production-settings');
  assert.ok(await page.evaluate(()=>!!(document.getElementById('production-reporter-list').compareDocumentPosition(document.getElementById('production-receiver-panel'))&Node.DOCUMENT_POSITION_FOLLOWING)));
  assert.equal(await page.$eval('#production-receiver-panel',e=>e.open),false);
  await go('settings');await section('settings:telegram');
  assert.ok(await page.evaluate(()=>!!(document.getElementById('owners-panel').compareDocumentPosition(document.getElementById('settings-telegram'))&Node.DOCUMENT_POSITION_FOLLOWING)));
  assert.equal(await page.$eval('#settings-telegram-connection',e=>e.open),false);
  await open('settings-telegram-connection');await set('#telegram_token','unsaved draft');await section('settings:energy');await section('settings:telegram');assert.equal(await page.$eval('#telegram_token',e=>e.value),'unsaved draft');await set('#telegram_token','');await click('#settings-telegram-connection > summary');
  if(width===390)await snap('owners-390','#owners-panel');
  await go('history');assert.ok(await page.evaluate(()=>!!(document.getElementById('history-table').compareDocumentPosition(document.getElementById('daily-chart'))&Node.DOCUMENT_POSITION_FOLLOWING)));
  if(width<768){
   assert.equal(await page.$eval('[data-page="alerts"]',e=>e.checkVisibility()),false);
   // The nav entry is desktop-only; still verify the underlying responsive alarm view.
   await page.evaluate(()=>goPage('alerts'));await alertsReady();
  }else{await go('alerts');await alertsReady();}
  assert.match(await page.$eval('#alert-list td',e=>e.firstChild.textContent),/kejadian sintetis 1$/);
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
  if(width===390)await snap('alerts-390','#alert-pages-top');
 }
 // Delay in-flight request, then logout: no late private data repopulation.
 await go('production');await section('production:history');await historyReady();delayNextHistory=true;await click('#production-history-pages-top [data-next]');await click('#logout');await page.waitForSelector('#login-screen:not([hidden])');await new Promise(r=>setTimeout(r,900));
 assert.equal(await page.$eval('#production-history-list',e=>e.textContent),'');await login('viewer');await go('production');await section('production:history');await historyReady();await click('[data-history-detail]');assert.equal(await page.$$eval('#production-detail-actions button',es=>es.length),0);await click('#production-detail-close');await go('alerts');await alertsReady();assert.equal(await page.$('[data-ack]'),null);
 assert.deepEqual(errors,[]);assert.deepEqual(external,[]);assert.deepEqual(mutations,[]);
 checks.push('320/390/768/1440 touch+keyboard, shifts 10/30, list-first owners/reporters, drafts, logout stale guard, viewer');
 console.log(JSON.stringify({passed:true,checks,errors,external,mutations}));
 await writeFile(dir+'/result.json',JSON.stringify({passed:true,checks,errors,external,mutations},null,2));
}catch(e){console.error(JSON.stringify({errors,external,mutations,state:await page.evaluate(()=>({page:state.page,busy:state.busy,refreshDisabled:document.getElementById('refresh').disabled,error:document.getElementById('global-error').textContent,ready:document.readyState}))}));await page.screenshot({path:dir+'/failure.png'});throw e;}finally{await context.close();await browser.disconnect();}

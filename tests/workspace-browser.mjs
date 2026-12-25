import puppeteer from 'puppeteer-core';
import assert from 'node:assert/strict';
import {reimburseChecks} from './reimburse-browser-checks.mjs';
const base = process.env.TEST_URL;
assert.equal(base, 'http://localhost:8097', 'Disposable local server only');
const browser = await puppeteer.connect({browserURL: 'http://127.0.0.1:9223'});
const context = await browser.createBrowserContext(), page = await context.newPage();
const errors = [], external = [], mutations = [], apiLog = [];
let stub = null;
page.on('pageerror', e => errors.push(e.message));
const dialogs = []; page.on('dialog', dialog => { dialogs.push(dialog.type()); dialog.accept(); });
await page.setRequestInterception(true);
page.on('request', async request => {
  const url = new URL(request.url());
  if (url.protocol === 'data:') return request.continue();
  if (url.origin !== base) { external.push(url.origin); return request.abort(); }
  if (!['GET','HEAD'].includes(request.method())) mutations.push(url.pathname);
  if (url.pathname.endsWith('/test')) return request.abort();
  const apiPath = url.pathname.split('/shelly/api/')[1];
  if (apiPath) apiLog.push(apiPath + url.search);
  const reply = apiPath ? await stub?.(apiPath, url) : null;
  if (reply) return request.respond(reply);
  request.continue();
});
const visible = selector => page.$eval(selector, e => e.checkVisibility());
async function set(id, value) {
  await page.$eval('#'+id, (e,v) => { e.value=v; e.dispatchEvent(new Event('input',{bubbles:true})); e.dispatchEvent(new Event('change',{bubbles:true})); }, value);
}
async function click(selector) {
  await page.$eval(selector, e => e.scrollIntoView({block:'center'}));
  const box = await page.$eval(selector, e => {
    const r=e.getBoundingClientRect(), x=r.x+r.width/2, y=r.y+r.height/2, hit=document.elementFromPoint(x,y);
    return {x,y,w:r.width,h:r.height,hit:hit===e||e.contains(hit)};
  });
  assert.ok(box.hit && box.h >= 44, JSON.stringify({selector,...box}));
  if (page.viewport().hasTouch) await page.touchscreen.tap(box.x,box.y);
  else await page.mouse.click(box.x,box.y);
  // CDP touchEnd can resolve before Chrome dispatches the compatibility click.
  await new Promise(resolve => setTimeout(resolve,100));
}
async function section(group,name) {
  const selector = `.section-button[data-section-target="${group}:${name}"]`;
  await click(selector);
  await page.waitForFunction(s=>document.querySelector(s).getAttribute('aria-pressed')==='true',{},selector);
}
async function navigate(name) {
  await click(`[data-page="${name}"]`);
  await page.waitForFunction(n=>!document.getElementById('page-'+n).hidden,{},name);
  if(name==='settings') await page.waitForFunction(()=>!document.getElementById('save-settings').disabled);
  if(name==='production') await page.waitForFunction(()=>document.getElementById('production-table').children.length>0);
}
async function login(user) {
  await page.type('#username',user); await page.type('#password',`isolated-${user}-password`);
  await click('#login-form button'); await page.waitForSelector('#app-screen:not([hidden])');
}
const changedTabs = () => page.$$eval('.section-button[data-section-target^="settings:"]', buttons => buttons.filter(b => b.classList.contains('has-changes')).map(b => b.dataset.sectionTarget.split(':')[1]));
async function saveSettings() {
  await click('#save-settings');
  await page.waitForFunction(()=>document.getElementById('settings-feedback').textContent.includes('berhasil'));
  await page.waitForFunction(()=>!document.getElementById('save-settings').disabled);
}
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
const jsonReply = body => ({status:200, contentType:'application/json', body:JSON.stringify(body)});
const readApi = path => page.evaluate(async p => (await fetch('/shelly/api/'+p)).json(), path);
// A second meter and a slow dashboard, so a choice can be made while a refresh is still running.
async function choiceDuringRefresh() {
  const real = await readApi('dashboard');
  stub = async (path, url) => {
    if (path !== 'dashboard') return null;
    await sleep(400);
    const id = url.searchParams.get('device') || real.sample.id;
    return jsonReply({...real, devices:[...real.devices, {id:'meter2', model:'Uji'}], sample:{...real.sample, id}});
  };
  await page.click('#refresh'); await page.waitForFunction(()=>!document.getElementById('device-select').disabled);
  await page.waitForFunction(()=>!document.getElementById('refresh').disabled);
  apiLog.length = 0;
  await page.click('#refresh'); await page.click('[data-period="30d"]'); await sleep(1500);
  assert.ok(apiLog.some(path => path.startsWith('history') && path.includes('period=30d')), 'period chosen during a refresh is applied: '+apiLog);
  apiLog.length = 0;
  await page.click('#refresh'); await page.select('#device-select','meter2'); await sleep(1800);
  assert.equal(await page.$eval('#device-select', e => e.value), 'meter2', 'an old response must not revert the chosen meter');
  assert.ok(apiLog.some(path => path.startsWith('dashboard') && path.includes('device=meter2')), String(apiLog));
  // Back to the real meter before the fake second one disappears.
  await page.select('#device-select','meter1'); await sleep(1200);
  stub = null;
}
async function readableGatewayError() {
  stub = path => path === 'dashboard' ? {status:502, contentType:'text/html', body:'<html><body>502 Bad Gateway</body></html>'} : null;
  await page.click('#refresh'); await page.waitForFunction(()=>document.getElementById('global-error').textContent.startsWith('Pembaruan gagal'));
  const banner = await page.$eval('#global-error', e => e.textContent);
  assert.ok(banner.includes('HTTP 502') && !banner.includes('Unexpected token'), banner);
  stub = null;
}
async function openDetailSurvivesPoll() {
  await navigate('production'); await section('production','report');
  await page.$eval('#production-table .production-row-detail', e => { e.open = true; });
  const reloaded = page.waitForResponse(r => r.url().includes('/production/report'));
  await page.click('#refresh'); await reloaded; await sleep(300);
  assert.equal(await page.$eval('#production-table .production-row-detail', e => e.open), true, 'Detail shift stays open');
}
async function failedBotMessagesWarned() {
  const config = await readApi('production/config');
  const shown = () => page.$eval('#production-bot-failed', e => e.hidden ? '' : e.textContent);
  await navigate('overview'); await navigate('production');
  assert.equal(await shown(), '');
  stub = path => path === 'production/config' ? jsonReply({...config, outbox_failed:3}) : null;
  await navigate('overview'); await navigate('production');
  await page.waitForFunction(()=>!document.getElementById('production-bot-failed').hidden);
  assert.ok((await shown()).includes('3 pesan bot gagal terkirim'));
  stub = null;
}
async function inventoryRoleSeesReport() {
  await click('#logout'); await page.waitForSelector('#login-screen:not([hidden])'); await login('inventory-control');
  apiLog.length = 0;
  await navigate('production');
  assert.ok(await page.$$eval('#production-table tr', es => es.length) > 0, 'inventory role gets the shift report');
  assert.ok(apiLog.some(path => path.startsWith('production/report')));
  assert.ok(!apiLog.some(path => path.startsWith('dashboard') || path.startsWith('history')), String(apiLog));
}
try {
  await page.setViewport({width:1440,height:1000});
  await page.goto(base+'/shelly/',{waitUntil:'networkidle0'}); await login('admin');
  await navigate('settings');
  assert.equal(await visible('#settings-energy'),true);
  assert.equal(await visible('#settings-alarms'),false);
  assert.equal(await visible('.device-strip'),false);
  await set('site_name','Workspace fixture');
  await section('settings','alarms'); await set('power_limit_kw','90');
  await section('settings','telegram');
  assert.equal(await page.$eval('#site_name',e=>e.value),'Workspace fixture');
  await saveSettings();
  const settings = await page.evaluate(async()=> (await fetch('/shelly/api/settings')).json());
  assert.equal(settings.site_name,'Workspace fixture'); assert.equal(settings.power_limit_kw,90);
  await section('settings','alarms'); await set('voltage_min','250'); await set('voltage_max','200');
  await section('settings','telegram'); await click('#save-settings');
  await page.waitForFunction(()=>document.getElementById('settings-feedback').textContent.includes('minimum'));
  assert.equal(await visible('#settings-feedback'),true);
  await section('settings','alarms'); assert.equal(await page.$eval('#voltage_min',e=>e.value),'250');
  await set('voltage_min',''); await set('voltage_max','');
  // Invalid fields in another category are revealed before native validation/focus.
  await section('settings','energy'); await page.select('#tariff_mode','tou');
  await section('settings','telegram'); await click('#save-settings');
  assert.equal(await visible('#settings-energy'),true);
  assert.equal(await page.evaluate(()=>document.activeElement.id),'tariff_lwbp');
  await set('tariff_lwbp','1500'); await set('tariff_wbp','2000'); await set('wbp_start','18:00'); await set('wbp_end','22:00');
  await section('settings','alarms'); await saveSettings();
  // Owner form remains independently saved; edit reveals its collapsed editor.
  await section('settings','telegram'); await click('#owner-editor > summary');
  await set('owner-name','Owner fixture'); await click('#owner-save');
  await page.waitForFunction(()=>document.getElementById('owners-list').textContent.includes('Owner fixture'));
  assert.equal(await page.$eval('#owner-editor',e=>e.open),false);
  await click('[data-owner-edit]'); assert.equal(await visible('#owner-name'),true);
  await set('owner-name','Owner renamed'); await click('#owner-save');
  await page.waitForFunction(()=>document.getElementById('owners-list').textContent.includes('Owner renamed'));
  await section('settings','account'); assert.equal(await visible('#save-settings'),false);
  assert.equal(await visible('#password-form'),true);
  await navigate('production');
  assert.equal(await visible('#production-filter'),true); assert.equal(await visible('#production-entry'),false);
  await page.setViewport({width:375,height:812,isMobile:true,hasTouch:true});
  await page.waitForSelector('#app-screen:not([hidden])'); await navigate('production');
  await click('#production-table [data-open-disclosure]');
  assert.equal(await visible('#production-shift-editor > summary'),true);
  await click('#production-shift-editor > summary');
  assert.equal(await visible('#production-shift-time'),true);
  await page.setViewport({width:1440,height:1000,isMobile:false,hasTouch:false});
  await page.waitForSelector('#app-screen:not([hidden])'); await navigate('production'); await section('production','manage');
  assert.equal(await page.$eval('#production-shift-time',e=>e.value),'');
  await click('#production-workers-panel > summary'); await click('#production-worker-editor > summary'); await set('production-worker-name','Operator fixture');
  await click('#production-worker-save');
  await page.waitForFunction(()=>document.getElementById('production-worker-list').textContent.includes('Operator fixture'));
  const day=await page.evaluate(()=>new Intl.DateTimeFormat('en-CA',{timeZone:'Asia/Jakarta',year:'numeric',month:'2-digit',day:'2-digit'}).format(new Date(Date.now()-86400000)));
  if(!await page.$eval('#production-shift-settings',e=>e.open)) await click('#production-shift-settings > summary');
  if(!await page.$eval('#production-shift-editor',e=>e.open)) await click('#production-shift-editor > summary');
  await set('production-shift-time','00:00'); await set('production-shift-day',day); await click('#production-shift-save');
  await page.waitForFunction(()=>document.getElementById('production-shift-feedback').textContent.includes('Jadwal tersimpan'));
  await section('production','report'); await set('production-day',day); await click('#production-filter button');
  await page.waitForSelector('#production-table [data-production-edit]'); await click('#production-table [data-production-edit]');
  assert.equal(await visible('#production-entry-kg'),true);
  const worker=await page.$eval('#production-entry-operator',e=>e.options[1].value);
  await page.select('#production-entry-operator',worker); await set('production-entry-kg','1000,5');
  await section('production','manage'); await section('production','entry');
  assert.equal(await page.$eval('#production-entry-kg',e=>e.value),'1000,5');
  await click('#production-save'); await page.waitForFunction(()=>document.getElementById('production-entry-feedback').textContent.includes('tersimpan'));
  await section('production','history');await page.waitForSelector('[data-history-detail]');await click('[data-history-detail]');await click('[data-history-edit]');
  await set('production-entry-kg','900'); await set('production-reason','Koreksi hasil timbang'); await click('#production-save');
  await page.waitForFunction(()=>document.getElementById('production-entry-feedback').textContent.includes('tersimpan'));
  await section('production','history');await page.waitForSelector('[data-history-detail]');await click('[data-history-detail]');await click('[data-history-audit]');
  await page.waitForFunction(()=>document.getElementById('production-detail-versions').textContent.includes('Versi 2'));
  await click('#production-detail-close');
  const csv=await page.evaluate(async()=> (await fetch(document.getElementById('production-export').href)).text());
  assert.ok(csv.includes('Operator fixture')); assert.ok(!csv.includes(',hourly,'));
  // A visible category navigation is keyboard-operable using ordinary buttons.
  await page.focus('.section-button[data-section-target="production:entry"]'); await page.keyboard.press('Enter');
  assert.equal(await visible('#production-entry'),true);
  await page.focus('.section-button[data-section-target="production:report"]'); await page.keyboard.press('Space');
  assert.equal(await visible('#production-filter'),true);
  // Responsive checks include every category, not just the default screen.
  for (const width of [320,375,768,1024,1440]) {
    await page.setViewport({width,height:900,isMobile:width<768,hasTouch:width<768});
    await page.waitForSelector('#app-screen:not([hidden])');
    for(const [group,names] of [['settings',['energy','alarms','telegram','account']],['production',['report','entry','manage']]]) {
      await navigate(group);
      for(const name of names) {
        await section(group,name);
        assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false,`${width}/${group}/${name} overflow`);
        const small = await page.$$eval(`#page-${group} input:not([type="hidden"]),#page-${group} select`,es=>es.filter(e=>e.checkVisibility()&&e.type!=='checkbox'&&parseFloat(getComputedStyle(e).fontSize)<16).map(e=>e.id));
        if(width<768) assert.deepEqual(small,[]);
        if([375,1440].includes(width)) {
          await page.evaluate(()=>window.scrollTo(0,0));
          await page.screenshot({path:`private/workspace-${group}-${name}-${width}.png`,fullPage:true});
          await page.screenshot({path:`private/workspace-${group}-${name}-${width}-viewport.png`});
        }
      }
    }
  }
  // Owner list precedes the separately saved connection form; no overlapping targets.
  await page.setViewport({width:375,height:600,isMobile:true,hasTouch:true});
  await navigate('settings'); await section('settings','telegram');
  if(!await page.$eval('#settings-telegram-connection',e=>e.open)) await click('#settings-telegram-connection > summary');
  if(!await page.$eval('#settings-telegram-connection .workspace-help',e=>e.open)) await click('#settings-telegram-connection .workspace-help > summary');
  await click('#telegram_chat_id');
  assert.equal(await page.evaluate(()=>document.activeElement.id),'telegram_chat_id');
  const saveBeforeOwners = await page.evaluate(()=>{
    const save=document.querySelector('#settings-form .save-bar').getBoundingClientRect();
    const owners=document.getElementById('owners-panel').getBoundingClientRect();
    return owners.bottom<=save.top;
  });
  assert.equal(saveBeforeOwners,true);
  await section('settings','energy');
  await click('#tariff_lwbp');
  assert.equal(await page.evaluate(()=>document.activeElement.id),'tariff_lwbp');
  await page.select('#tariff_mode','flat'); await saveSettings();
  // UX Plan C: markers compare with saved values, Batalkan restores them, and leaving asks only when dirty.
  await section('settings','telegram');
  assert.equal(await page.evaluate(()=>!!(document.getElementById('settings-telegram-connection').compareDocumentPosition(document.querySelector('#settings-form .save-bar'))&Node.DOCUMENT_POSITION_FOLLOWING)),true,'Save bar follows the Telegram connection');
  await section('settings','energy');
  const savedTariff=await page.$eval('#tariff',e=>e.value);
  await set('tariff','1600');
  assert.deepEqual(await changedTabs(),['energy']);
  assert.equal(await page.$eval('#settings-form .save-bar',e=>e.classList.contains('is-dirty')),true);
  assert.equal(await page.$eval('#settings-bar-title',e=>e.textContent),'Ada perubahan yang belum disimpan.','Dirty save bar names the unsaved state');
  assert.match(await page.$eval('.section-button[data-section-target="settings:energy"]',e=>e.getAttribute('aria-label')),/ada perubahan/);
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true,'Dirty save bar fits the phone viewport');
  await set('tariff',savedTariff);
  assert.deepEqual(await changedTabs(),[]);
  assert.equal(await page.$eval('#settings-form .save-bar',e=>e.classList.contains('is-dirty')),false);
  assert.equal(await page.$eval('#settings-bar-title',e=>e.textContent),'Pengaturan sistem');
  await set('tariff','1700'); await click('#settings-reset');
  await page.waitForFunction(v=>document.getElementById('tariff').value===v,{},savedTariff);
  assert.deepEqual(await changedTabs(),[]);
  await set('tariff','1800'); const asked=dialogs.length;
  await click('[data-page="history"]');
  await page.waitForFunction(()=>!document.getElementById('page-history').hidden);
  assert.deepEqual(dialogs.slice(asked),['confirm']);
  await navigate('settings');
  assert.equal(await page.$eval('#tariff',e=>e.value),savedTariff,'Accepted leave restores saved values');
  const quiet=dialogs.length;
  await navigate('history'); assert.equal(dialogs.length,quiet,'Clean form leaves without a dialog');
  await navigate('settings'); await section('settings','energy');
  await set('tariff','1900'); await saveSettings(); await set('tariff',savedTariff); await saveSettings();
  const afterSave=dialogs.length; await navigate('history'); assert.equal(dialogs.length,afterSave,'Saved form leaves without a dialog');
  await navigate('settings'); await section('settings','energy');
  // UX Plan B1: production shift table is cards at <=767px. Contract: no horizontal overflow; kg, kWh and Rp/kg stay in the viewport.
  await navigate('production'); await section('production','report');
  await page.$eval('#production-table-region',e=>e.scrollIntoView({block:'center'}));
  const phoneCards=await page.evaluate(()=>{
    const region=document.getElementById('production-table-region'), row=document.querySelector('#production-table tr');
    const inView=label=>{const r=row?.querySelector(`td[data-label="${label}"]`)?.getBoundingClientRect();return !!r&&r.left>=0&&r.right<=innerWidth;};
    return {rows:document.querySelectorAll('#production-table tr').length, fits:region.scrollWidth<=region.clientWidth+1, values:['Produk jadi','kWh pabrik','Rp/kg listrik'].every(inView)};
  });
  assert.ok(phoneCards.rows>0&&phoneCards.fits&&phoneCards.values, 'Kartu shift di ponsel: '+JSON.stringify(phoneCards));
  await navigate('overview'); assert.equal(await visible('.device-strip'),true);
  const powerLines = await page.evaluate(() => ({
    lines: Chart.getChart(document.getElementById('power-chart'))?.data.datasets.map(dataset => ({ interpolation: dataset.cubicInterpolationMode, cap: dataset.borderCapStyle, join: dataset.borderJoinStyle, spansGaps: dataset.spanGaps })),
    smooth: smoothPowerPoints([{ts:0,power:0},{ts:1,power:90},{ts:2,power:0},{ts:10,power:50}],1,3).map(point => point.power),
  }));
  assert.equal(powerLines.lines?.length,4);
  assert.ok(powerLines.lines.every(line => line.interpolation==='monotone' && line.cap==='round' && line.join==='round' && line.spansGaps===false));
  assert.deepEqual(powerLines.smooth,[45,30,45,50]);
  await click('#logout'); await page.waitForSelector('#login-screen:not([hidden])'); await login('viewer');
  await click('[data-page="settings"]'); await page.waitForFunction(()=>!document.getElementById('page-settings').hidden);
  assert.equal(await visible('#password-form'),true); assert.equal(await visible('#save-settings'),false);
  assert.equal(await page.$$eval('[data-settings-admin]',es=>es.every(e=>!e.checkVisibility())),true);
  await navigate('production');
  assert.equal(await page.$$eval('[data-production-admin]',es=>es.every(e=>!e.checkVisibility())),true);
  assert.equal(await page.$('[data-production-edit]'),null);
  await page.setViewport({width:1440,height:1000,isMobile:false,hasTouch:false});
  await page.waitForSelector('#app-screen:not([hidden])');
  await click('#logout'); await page.waitForSelector('#login-screen:not([hidden])'); await login('admin');
  await navigate('overview');
  await choiceDuringRefresh();
  await readableGatewayError();
  await openDetailSurvivesPoll();
  await failedBotMessagesWarned();
  await inventoryRoleSeesReport();
  await reimburseChecks({browser, base, page, errors, click, navigate, section, login});
  assert.deepEqual(errors,[]); assert.deepEqual(external,[]);
  assert.ok(!mutations.some(path=>path.endsWith('/test')));
  console.log(JSON.stringify({passed:true,viewports:[320,375,768,1024,1440],errors,external,mutations}));
} catch(error) {
  await page.screenshot({path:'private/workspace-failure.png',fullPage:true});
  throw error;
} finally { await context.close(); await browser.disconnect(); }

import puppeteer from 'puppeteer-core';
import assert from 'node:assert/strict';
const base=process.env.TEST_URL;assert.equal(base,'http://localhost:8098');
const browser=await puppeteer.connect({browserURL:'http://127.0.0.1:9223'}),context=await browser.createBrowserContext(),page=await context.newPage();
const errors=[],external=[];page.on('pageerror',e=>errors.push(e.message));
await page.setRequestInterception(true);page.on('request',r=>{if(new URL(r.url()).origin===base||r.url().startsWith('data:'))r.continue();else{external.push(r.url());r.abort();}});
async function click(selector){
 await page.$eval(selector,e=>e.scrollIntoView({block:'center'}));
 const p=await page.$eval(selector,e=>{const r=e.getBoundingClientRect(),x=r.x+r.width/2,y=r.y+r.height/2,hit=document.elementFromPoint(x,y);return {x,y,h:r.height,hit:hit===e||e.contains(hit)};});
 assert.ok(p.hit&&p.h>=44,JSON.stringify({selector,...p}));
 if(page.viewport().hasTouch)await page.touchscreen.tap(p.x,p.y);else await page.mouse.click(p.x,p.y);
 await new Promise(r=>setTimeout(r,150));
}
async function ready(){await page.waitForFunction(()=>!document.getElementById('refresh').disabled);}
async function login(user){await page.type('#username',user);await page.type('#password',`isolated-${user}-password`);await click('#login-form button');await page.waitForSelector('#app-screen:not([hidden])');await ready();}
async function nav(name){await ready();await click(`[data-page="${name}"]`);await ready();}
async function select(device){await ready();await page.select('#device-select',device);await ready();}
async function set(id,value){await page.$eval('#'+id,(e,v)=>{e.value=v;e.dispatchEvent(new Event('change',{bubbles:true}));},value);}
async function dashboard(){return page.evaluate(async()=>(await fetch('/shelly/api/dashboard?device=meter1')).json());}
async function moneyMatches(id,value){assert.equal(await page.$eval('#'+id,e=>e.textContent),await page.evaluate(v=>v==null?'—':new Intl.NumberFormat('id-ID',{style:'currency',currency:'IDR',maximumFractionDigits:0}).format(v),value));}
try{
 await page.setViewport({width:1440,height:1000});await page.goto(base+'/shelly/',{waitUntil:'networkidle0'});await login('admin');
 const d=await dashboard();assert.equal(d.daily_summary.average_kwh,16);assert.equal(d.daily_summary.average_cost,16000);
 // Peringatan Telegram hanya muncul selama notifikasi belum aktif.
 await nav('alerts');assert.equal(await page.$eval('#telegram-status',e=>e.checkVisibility()),true);
 await page.evaluate(()=>renderDashboard({...state.dashboard,telegram_enabled:true}));
 assert.equal(await page.$eval('#telegram-status',e=>e.checkVisibility()),false);
 for(const width of [320,375,768,1024,1440]){
  await page.setViewport({width,height:900,isMobile:width<768,hasTouch:width<768});await page.waitForSelector('#app-screen:not([hidden])');await ready();await nav('overview');await select('meter1');
  // Rata-rata harian hanya ada di Histori; kartu Ringkasan mengisi penuh setiap baris.
  await moneyMatches('today-cost-value',d.daily_summary.today_cost);
  assert.equal(await page.$$eval('#page-overview [id^="daily-average"]',all=>all.length),0);
  const gaps=await page.$eval('.overview-metrics',grid=>{const right=grid.getBoundingClientRect().right,rows=new Map();
   for(const card of grid.children){const r=card.getBoundingClientRect(),top=Math.round(r.top);rows.set(top,Math.max(rows.get(top)??0,r.right));}
   return [...rows.values()].map(end=>Math.round(right-end));});
  assert.ok(gaps.every(gap=>gap<=1),`orphan overview card at ${width}: ${gaps}`);
  if(width===375||width===768||width===1440)await page.screenshot({path:`private/overview-${width}.png`,fullPage:true});
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
  await click('#daily-history-link');await ready();await page.waitForFunction(()=>document.getElementById('history-table').children.length>0);
  assert.equal(await page.$eval('#page-history',e=>e.checkVisibility()),true);
  assert.equal(await page.$eval('#history-average-energy',e=>e.textContent),'16,00');await moneyMatches('history-average-cost',16000);await moneyMatches('history-total-cost',d.daily_summary.total_cost);
  assert.ok(await page.$eval('#history-average-note',e=>e.textContent.includes('3 hari selesai')&&e.textContent.includes('1 hari lampau parsial')));
  assert.ok(await page.$eval('#history-table',e=>e.textContent.includes('Lengkap · 24 jam')&&e.textContent.includes('Hari parsial')&&e.textContent.includes('Tanpa cakupan')));
  assert.equal(await page.evaluate(()=>Chart.getChart(document.getElementById('daily-chart')).data.datasets[0].data[0]),null);
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
  // Table may overflow locally; swipe/keyboard never stretches the document.
  const region='#page-history .table-scroll';await page.$eval(region,e=>e.scrollIntoView({block:'center'}));await page.focus(region);await page.keyboard.press('ArrowRight');
  if(width===375){await page.$eval('#page-history .daily-energy-summary',e=>e.scrollIntoView({block:'start'}));await page.screenshot({path:'private/daily-energy-375.png'});}
 }
 await nav('overview');await select('meter2');
 for(const id of ['today-value','today-cost-value'])assert.equal(await page.$eval('#'+id,e=>e.textContent),'—');
 await click('#daily-history-link');await ready();
 for(const id of ['history-total-energy','history-total-cost','history-average-energy','history-average-cost'])assert.equal(await page.$eval('#'+id,e=>e.textContent),'—');
 assert.ok(await page.$eval('#history-table',e=>e.textContent.includes('Tidak ada data contoh')));
 await nav('overview');await select('meter1');await nav('settings');
 await click('.section-button[data-section-target="settings:energy"]');
 await set('tariff_mode','tou');await set('tariff_lwbp','1000');await set('tariff_wbp','2000');await set('wbp_start','17:00');await set('wbp_end','22:00');
 const saved=page.waitForResponse(r=>r.request().method()==='PUT'&&r.url().endsWith('/api/settings'));await click('#save-settings');assert.equal((await saved).status(),200);await ready();
 await nav('overview');await moneyMatches('today-cost-value',(await dashboard()).daily_summary.today_cost);
 await click('#daily-history-link');await ready();await moneyMatches('history-average-cost',58000/3);
 assert.equal(await page.$eval('#history-average-energy',e=>e.textContent),'16,00');
 assert.ok(await page.$eval('#history-table',e=>e.textContent.includes('29.000')));
 await click('#logout');await page.waitForSelector('#login-screen:not([hidden])');await login('viewer');await select('meter1');
 await moneyMatches('today-cost-value',(await dashboard()).daily_summary.today_cost);await click('#daily-history-link');await ready();await moneyMatches('history-average-cost',58000/3);
 assert.deepEqual(errors,[]);assert.deepEqual(external,[]);console.log(JSON.stringify({passed:true,widths:[320,375,768,1024,1440],flatAndTou:true,emptyAndZero:true,averageDenominator:3,meterIsolation:true,viewer:true,errors,external}));
}finally{await context.close();await browser.disconnect();}

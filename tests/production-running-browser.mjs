import puppeteer from '/Users/nugroho/.pi/agent/skills/browser-tools/node_modules/puppeteer-core/lib/puppeteer/puppeteer-core.js';
import assert from 'node:assert/strict';
import fs from 'node:fs';
const base=process.env.TEST_URL;assert.equal(base,'http://localhost:8112');
const browser=await puppeteer.launch({executablePath:'/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',headless:true});
const page=await browser.newPage(),errors=[];
page.on('pageerror',e=>errors.push(e.message));page.on('dialog',d=>d.accept());
await page.setRequestInterception(true);
page.on('request',r=>new URL(r.url()).origin===base||r.url().startsWith('data:')?r.continue():r.abort());
const pause=()=>new Promise(r=>setTimeout(r,100));
async function click(s){await page.waitForSelector(s,{visible:true});await page.$eval(s,e=>e.scrollIntoView({block:'center'}));await pause();const p=await page.$eval(s,e=>{const r=e.getBoundingClientRect(),x=r.x+r.width/2,y=r.y+r.height/2;return{x,y,hit:e.contains(document.elementFromPoint(x,y))};});assert.ok(p.hit,s+' obstructed');if(page.viewport().hasTouch)await page.touchscreen.tap(p.x,p.y);else await page.mouse.click(p.x,p.y);await pause();}
async function set(s,v){await page.$eval(s,(e,v)=>{e.value=v;e.dispatchEvent(new Event('input',{bubbles:true}));e.dispatchEvent(new Event('change',{bubbles:true}));},v);}
async function section(s){await click(`[data-section-target="production:${s}"]`);}
async function filter(day){await section('report');await set('#production-day',day);const loaded=page.waitForResponse(r=>r.url().includes('/production/report?')&&new URL(r.url()).searchParams.get('day')===day);await click('#production-filter button');await loaded;await pause();}
async function login(user){await page.type('#username',user);await page.type('#password',`isolated-${user}-password`);await click('#login-form button');await page.waitForSelector('#app-screen:not([hidden])');await click('[data-page="production"]');}
const day=process.env.TEST_DAY,start=process.env.TEST_START,future=process.env.TEST_FUTURE_START;
try{
 await page.setViewport({width:1440,height:1000});await page.goto(base+'/shelly/',{waitUntil:'networkidle0'});await login('admin');
 for(const [width,kg] of [[1440,'12.5'],[375,'7.5']]){
  await page.setViewport({width,height:950,isMobile:width<768,hasTouch:width<768});
  await page.waitForSelector('#app-screen:not([hidden])');await click('[data-page="production"]');
  await filter(day);await click(`[data-production-edit="${start}"]`);
  assert.equal(await page.$eval('#production-entry-hour',e=>e.value),'shift:'+start);
  assert.ok(await page.$eval('#production-entry-context',e=>e.textContent.includes('sementara')));
  assert.equal(await page.$eval('#production-save',e=>e.disabled),false);
  await page.select('#production-entry-operator','1');await page.select('[data-line-field="item_id"]','1');await set('[data-line-field="kg"]',kg);
  await click('#production-save');await page.waitForFunction(()=>document.getElementById('production-entry-feedback').textContent.includes('tersimpan'));
  await section('report');await page.waitForFunction(()=>document.getElementById('production-count').textContent.includes('sementara'));
 }
 const report=await page.evaluate(async day=>(await fetch('/shelly/api/production/report?view=shift&day='+day)).json(),day);
 const row=report.rows.find(r=>r.start===Number(start));assert.equal(row.kg,20);assert.equal(row.entry_count,2);assert.equal(row.kwh,10);assert.equal(row.kwh_per_kg,null);assert.equal(row.rp_per_kg,null);assert.ok(row.in_progress);
 const csv=await page.evaluate(async()=>(await fetch(document.getElementById('production-export').href)).text());assert.ok(csv.includes('berjalan_sementara'));
 await section('history');await page.waitForSelector('[data-history-detail="entry-1"]');
 await click('[data-history-detail="entry-1"]');await click('[data-history-edit="entry-1"]');
 await set('[data-line-field="kg"]','10');await set('#production-reason','Koreksi fixture berjalan');await click('#production-save');
 await page.waitForFunction(()=>document.getElementById('production-entry-feedback').textContent.includes('tersimpan'));
 // Future periods remain visible for context but cannot be submitted.
 await filter(process.env.TEST_FUTURE_DAY);assert.equal(await page.$(`[data-production-edit="${future}"]`),null);
 await section('entry');await click('#production-reset');await set('#production-entry-day',process.env.TEST_FUTURE_DAY);
 await page.waitForFunction(v=>[...document.getElementById('production-entry-hour').options].some(o=>o.value===v),{},'shift:'+future);
 await page.select('#production-entry-hour','shift:'+future);
 assert.equal(await page.$eval('#production-save',e=>e.disabled),true);
 assert.ok(await page.$eval('#production-entry-context',e=>e.textContent.includes('belum dimulai')));
 for(const width of [320,375,768,1440]){
  await page.setViewport({width,height:950,isMobile:width<768,hasTouch:width<768});
  await page.waitForSelector('#app-screen:not([hidden])');await click('[data-page="production"]');
  await filter(day);assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
 }
 await click('#logout');await page.waitForSelector('#login-screen:not([hidden])');await login('viewer');await filter(day);
 assert.equal(await page.$('[data-production-edit]'),null);assert.deepEqual(errors,[]);
 const result={passed:true,runningAdditions:2,correction:true,futureBlocked:true,energyOnce:true,provisionalCsv:true,widths:[320,375,768,1440],errors};
 fs.mkdirSync('private/running-shifts-release',{recursive:true});fs.writeFileSync('private/running-shifts-release/browser.json',JSON.stringify(result,null,2));console.log(JSON.stringify(result));
}finally{await browser.close();}

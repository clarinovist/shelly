import puppeteer from '/Users/nugroho/.pi/agent/skills/browser-tools/node_modules/puppeteer-core/lib/puppeteer/puppeteer-core.js';
import assert from 'node:assert/strict';
const browser=await puppeteer.connect({browserURL:'http://127.0.0.1:9223'}),context=await browser.createBrowserContext(),page=await context.newPage();
await page.setViewport({width:1440,height:1000});
const errors=[];page.on('pageerror',e=>errors.push(e.message));page.on('dialog',d=>d.accept());
await page.setRequestInterception(true);page.on('request',r=>new URL(r.url()).origin==='http://localhost:8096'?r.continue():r.abort());
async function set(id,value){await page.$eval('#'+id,(e,v)=>{e.value=v;e.dispatchEvent(new Event('change',{bubbles:true}));},value);}
try{
 await page.goto('http://localhost:8096/shelly/',{waitUntil:'networkidle0'});
 await page.type('#username','admin');await page.type('#password','isolated-admin-password');await page.click('#login-form button');await page.waitForSelector('#app-screen:not([hidden])');await page.click('[data-page="production"]');
 await page.waitForFunction(()=>document.querySelector('#production-table').children.length>0);
 const day=await page.evaluate(()=>new Intl.DateTimeFormat('en-CA',{timeZone:'Asia/Jakarta',year:'numeric',month:'2-digit',day:'2-digit'}).format(new Date(Date.now()-86400000)));
 assert.equal(await page.$('#production-view'),null);
 // Main report stays today; entry requests a past day's existing SHIFT report.
 await page.click('.section-button[data-section-target="production:entry"]');
 await set('production-entry-day',day);
 await page.waitForFunction(d=>document.getElementById('production-entry-context').textContent.includes(d),{},day);
 const saved=await page.evaluate(async day=>(await(await fetch('/shelly/api/production/report?day='+day+'&view=shift')).json()).rows.find(r=>r.version),day);
 await page.select('#production-entry-hour','shift:'+saved.start);
 await page.click('.section-button[data-section-target="production:history"]');
 await page.waitForSelector(`[data-history-edit="${saved.start}"]`);
 await page.click(`[data-history-edit="${saved.start}"]`);
 assert.equal(await page.$eval('#production-save',e=>e.textContent),'Simpan koreksi');assert.ok(await page.$eval('#production-entry-day',e=>e.disabled));
 await set('production-entry-kg','3');await set('production-reason','Koreksi fixture per shift');await page.click('#production-save');
 await page.waitForFunction(()=>document.getElementById('production-entry-feedback').textContent.includes('tersimpan'));
 const after=await page.evaluate(async day=>(await(await fetch('/shelly/api/production/report?day='+day+'&view=shift')).json()).rows.find(r=>r.version),day);
 assert.equal(after.kg,3);assert.equal(after.version,2);
 // Selected shift and typed kg remain unchanged on refresh, never become an hour.
 await page.click('#production-reset');await set('production-entry-day',day);
 await page.waitForFunction(()=>document.querySelector('#production-entry-hour').options.length===3);
 await page.select('#production-entry-hour','shift:'+saved.start);await set('production-entry-kg','123');
 await page.evaluate(()=>window.productionPage.refresh());
 assert.equal(await page.$eval('#production-entry-hour',e=>e.value),'shift:'+saved.start);
 assert.equal(await page.$eval('#production-entry-kg',e=>e.value),'123');
 // Legacy preserved by API but not leaked into table/summary/options/CSV.
 const legacy=await page.evaluate(async day=>(await(await fetch('/shelly/api/production/report?day='+day+'&view=hourly')).json()).rows.find(r=>r.version),day);
 assert.equal(legacy.kg,1);assert.equal(legacy.version,1);
 const csv=await page.evaluate(async()=>await(await fetch(document.getElementById('production-export').href)).text());
 assert.ok(!csv.includes(',hourly,'));
 await page.click('#production-reset');
 const earlier=await page.evaluate(()=>new Intl.DateTimeFormat('en-CA',{timeZone:'Asia/Jakarta',year:'numeric',month:'2-digit',day:'2-digit'}).format(new Date(Date.now()-2*86400000)));
 await set('production-entry-day',earlier);
 await page.waitForFunction(()=>document.getElementById('production-entry-context').textContent.includes('Belum ada jadwal shift'));
 assert.equal(await page.$eval('#production-save',e=>e.disabled),true);assert.equal(await page.$eval('#production-entry-hour',e=>e.options.length),1);
 assert.deepEqual(errors,[]);console.log(JSON.stringify({passed:true,contextCorrection:true,draftPreserved:true,legacyRetained:true,shiftOnly:true}));
}finally{await context.close();await browser.disconnect();}

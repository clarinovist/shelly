import puppeteer from '/Users/nugroho/.pi/agent/skills/browser-tools/node_modules/puppeteer-core/lib/puppeteer/puppeteer-core.js';
import fs from 'node:fs';
import assert from 'node:assert/strict';
const root=new URL('../',import.meta.url).pathname;
const base=process.env.TEST_URL||'http://localhost:8093';const local=base==='http://localhost:8093';
const env=Object.fromEntries(fs.readFileSync(root+'.env','utf8').trim().split('\n').map(l=>{const i=l.indexOf('=');return [l.slice(0,i),l.slice(i+1)];}));
const browser=await puppeteer.connect({browserURL:'http://127.0.0.1:9223'});
const context=await browser.createBrowserContext();const page=await context.newPage();
const errors=[],mutations=[];page.on('pageerror',e=>errors.push(e.message));
page.on('request',r=>{if(!['GET','HEAD'].includes(r.method())&&!/\/api\/(login|logout)$/.test(new URL(r.url()).pathname))mutations.push(new URL(r.url()).pathname);});
async function set(id,value){await page.$eval('#'+id,(e,v)=>{e.value=v;e.dispatchEvent(new Event('input',{bubbles:true}));},value);}
async function nav(name){await page.waitForSelector('#app-screen:not([hidden])');await page.click(`[data-page="${name}"]`);await page.waitForFunction(n=>!document.getElementById('page-'+n).hidden,{},name);}
try{
 await page.setViewport({width:390,height:844,isMobile:true,hasTouch:true});
 await page.goto(base+'/shelly/',{waitUntil:'networkidle0'});
 await page.type('#username','admin');await page.type('#password',env.ADMIN_PASSWORD);await page.tap('#login-form button');await page.waitForSelector('#app-screen:not([hidden])');
 await nav('settings');await page.waitForFunction(()=>!document.getElementById('save-settings').disabled);
 const originalMode=await page.$eval('#tariff_mode',e=>e.value);
 await page.select('#tariff_mode','tou');
 assert.equal(await page.$eval('#tou-tariff-fields',e=>e.hidden),false);
 assert.equal(await page.$eval('#tariff',e=>e.disabled),true);
 if(local){
  await set('tariff_lwbp','1000');await set('tariff_wbp','2000');await set('wbp_start','17:00');await set('wbp_end','17:00');
  await page.click('#save-settings');await page.waitForFunction(()=>document.getElementById('settings-feedback').textContent.includes('berbeda'));
  await set('wbp_end','22:00');await page.click('#save-settings');await page.waitForFunction(()=>document.getElementById('settings-feedback').textContent.includes('berhasil'));
  await page.reload({waitUntil:'networkidle0'});await nav('settings');await page.waitForFunction(()=>!document.getElementById('save-settings').disabled);
  assert.equal(await page.$eval('#tariff_mode',e=>e.value),'tou');
  assert.equal(await page.$eval('#wbp_start',e=>e.value),'17:00');
  await nav('overview');await page.waitForFunction(()=>!document.getElementById('tou-summary').hidden);
  await nav('history');await page.waitForFunction(()=>document.getElementById('history-table').textContent.includes('58.000'));
  const data=await page.evaluate(async()=>{const r=await fetch('/shelly/api/history?period=30d');return r.json();});
  assert.ok(data.daily.some(d=>d.cost===58000&&d.lwbp_kwh===38&&d.wbp_kwh===10));
  const csv=await page.evaluate(async()=>await(await fetch('/shelly/api/export')).text());assert.ok(csv.includes('LWBP_kWh'));
  await nav('settings');
 }
 for(const width of [320,375,430,768,1440]){
  await page.setViewport({width,height:900,isMobile:width<768,hasTouch:width<768});
  await nav('settings');await page.waitForFunction(()=>!document.getElementById('save-settings').disabled);
  await page.select('#tariff_mode','tou');
  const sizes=await page.evaluate(()=>({overflow:document.documentElement.scrollWidth>innerWidth,fields:['tariff_lwbp','tariff_wbp','wbp_start','wbp_end'].map(id=>{const e=document.getElementById(id);const r=e.getBoundingClientRect();return {id,width:r.width,font:parseFloat(getComputedStyle(e).fontSize)};})}));
  assert.equal(sizes.overflow,false,`overflow ${width}`);assert.ok(sizes.fields.every(f=>f.width>100));
  if(width<768)assert.ok(sizes.fields.every(f=>f.font>=16));
  if(width===375){await page.$eval('#tariff_mode',e=>e.scrollIntoView({block:'start'}));await page.screenshot({path:root+`private/tariff-${local?'local':'live'}-375.png`});}
 }
 if(local){
  await page.select('#tariff_mode','flat');await set('tariff','1500');await page.click('#save-settings');await page.waitForFunction(()=>document.getElementById('settings-feedback').textContent.includes('berhasil'));
  assert.equal(await page.$eval('#wbp_start',e=>e.value),'17:00');
  await nav('history');await page.waitForFunction(()=>document.getElementById('history-table').textContent.includes('72.000'));
 }else{
  // Only unsaved UI selection to inspect newly added fields; never alter production tariffs.
  await page.select('#tariff_mode',originalMode);
 }
 await page.evaluate(()=>window.scrollTo(0,0));await page.click('#logout');
 assert.deepEqual(errors,[]);if(!local)assert.deepEqual(mutations,[]);
 console.log(JSON.stringify({base,passed:true,originalMode,widths:[320,375,430,768,1440],mutations,errors}));
}finally{await context.close();await browser.disconnect();}

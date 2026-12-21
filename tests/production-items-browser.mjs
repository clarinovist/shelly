import puppeteer from '/Users/nugroho/.pi/agent/skills/browser-tools/node_modules/puppeteer-core/lib/puppeteer/puppeteer-core.js';
import assert from 'node:assert/strict';
import {verifyMasterDeletion} from './production-delete-browser.mjs';
const base=process.env.TEST_URL;assert.equal(base,'http://localhost:8097');
const browser=await puppeteer.connect({browserURL:'http://127.0.0.1:9223'}),context=await browser.createBrowserContext(),page=await context.newPage();
const errors=[];page.on('pageerror',e=>errors.push(e.message));const acceptDialog=d=>d.accept();page.on('dialog',acceptDialog);
await page.setRequestInterception(true);page.on('request',r=>new URL(r.url()).origin===base||r.url().startsWith('data:')?r.continue():r.abort());
async function set(id,value){await page.$eval('#'+id,(e,v)=>{e.value=v;e.dispatchEvent(new Event('input',{bubbles:true}));e.dispatchEvent(new Event('change',{bubbles:true}));},value);}
async function click(selector){
 await page.$eval(selector,e=>e.scrollIntoView({block:'center'}));
 const box=await page.$eval(selector,e=>{const r=e.getBoundingClientRect(),x=r.x+r.width/2,y=r.y+r.height/2,hit=document.elementFromPoint(x,y);return {x,y,w:r.width,h:r.height,hit:e===hit||e.contains(hit)};});
 assert.ok(box.hit&&box.h>=44,JSON.stringify({selector,...box}));
 if(page.viewport().hasTouch)await page.touchscreen.tap(box.x,box.y);else await page.mouse.click(box.x,box.y);
 await new Promise(r=>setTimeout(r,120));
}
async function section(name){
 await click(`.section-button[data-section-target="production:${name}"]`);
 await page.waitForFunction(n=>document.querySelector(`.section-button[data-section-target="production:${n}"]`).getAttribute('aria-pressed')==='true',{},name);
}
async function login(user){await page.type('#username',user);await page.type('#password',`isolated-${user}-password`);await click('#login-form button');await page.waitForSelector('#app-screen:not([hidden])');await click('[data-page="production"]');await page.waitForFunction(()=>document.getElementById('production-table').children.length);}
async function line(index,item,kg){await page.select(`[data-line-index="${index}"][data-line-field="item_id"]`,String(item));await page.$eval(`[data-line-index="${index}"][data-line-field="kg"]`,(e,v)=>{e.value=v;e.dispatchEvent(new Event('input',{bubbles:true}));},kg);}
async function history(){await section('history');await page.waitForFunction(()=>document.querySelector('#production-history-list [data-history-detail]')?.checkVisibility());}
try{
 await page.setViewport({width:1440,height:1000});await page.goto(base+'/shelly/',{waitUntil:'networkidle0'});await login('admin');
 await section('manage');await click('#production-workers-panel > summary');await click('#production-worker-editor > summary');await set('production-worker-name','Yola fixture');await click('#production-worker-save');await page.waitForFunction(()=>document.getElementById('production-worker-list').textContent.includes('Yola fixture'));
 await click('[data-goods-catalog]');await page.waitForFunction(()=>!document.getElementById('wf-body').hidden);
 for(const name of ['Pelet A','Pelet B']){await click('#wf-article-create');await set('wf-article-kind','product');await set('wf-article-name',name);await click('#wf-article-save');await page.waitForFunction(n=>document.getElementById('wf-catalog-list').textContent.includes(n),{},name);}
 await click('[data-page="production"]');await section('manage');
 const catalog=await page.evaluate(async()=>(await fetch('/shelly/api/production/items')).json());
 const legacy=await page.evaluate(async()=>{
  const me=await(await fetch('/shelly/api/me')).json();
  const day=new Intl.DateTimeFormat('en-CA',{timeZone:'Asia/Jakarta',year:'numeric',month:'2-digit',day:'2-digit'}).format(new Date(Date.now()-2*86400000));
  const response=await fetch('/shelly/api/production/records',{method:'POST',headers:{'Content-Type':'application/json','X-CSRF-Token':me.csrf},body:JSON.stringify({day,hour:5,operator_id:1,items:[{item_id:1,kg:'5'}]})});
  return {ok:response.ok,record:await response.json()};
 });
 assert.equal(legacy.ok,true);
 const day=await page.evaluate(()=>new Intl.DateTimeFormat('en-CA',{timeZone:'Asia/Jakarta',year:'numeric',month:'2-digit',day:'2-digit'}).format(new Date(Date.now()-86400000)));
 await click('#production-shift-settings > summary');await click('#production-shift-editor > summary');await set('production-shift-time','00:00');await set('production-shift-day',day);await click('#production-shift-save');await page.waitForFunction(()=>document.getElementById('production-shift-feedback').textContent.includes('Jadwal tersimpan'));
 await section('report');await set('production-day',day);await click('#production-filter button');await page.waitForSelector('#production-table [data-production-edit]');await click('#production-table [data-production-edit]');
 await page.select('#production-entry-operator',await page.$eval('#production-entry-operator',e=>e.options[1].value));
 await line(0,catalog[0].id,'800,125');await click('#production-line-add');await line(1,catalog[1].id,'450');
 assert.equal(await page.$eval('#production-entry-kg',e=>e.value),'1250.125');assert.equal(await page.$eval('#production-entry-kg',e=>e.readOnly),true);
 await section('history');await section('entry');assert.equal(await page.$eval('[data-line-index="0"][data-line-field="kg"]',e=>e.value),'800,125');
 await click('#production-save');await page.waitForFunction(()=>document.getElementById('production-entry-feedback').textContent.includes('tersimpan'));
 await history();await click('[data-history-detail]');await click('[data-history-edit]');
 assert.equal(await page.$$eval('.production-item-line',es=>es.length),2);
 await line(0,catalog[0].id,'700');await set('production-reason','Koreksi item A saja');await click('#production-save');await page.waitForFunction(()=>document.getElementById('production-entry-feedback').textContent.includes('tersimpan'));
 await history();await click('[data-history-detail]');assert.ok(await page.$eval('#production-detail-content',e=>e.textContent.includes('Pelet A: 700,000 kg')&&e.textContent.includes('Pelet B: 450,000 kg')));await click('#production-detail-close');
 assert.ok(await page.$eval('#production-history-list',e=>e.textContent.includes('Per jam')));
 await click('#production-history-filters > summary');await page.select('#production-history-item',String(catalog[1].id));await click('#production-history-filter [type="submit"]');
 await page.waitForFunction(()=>document.querySelectorAll('#production-history-list [data-history-detail]').length===1);
 await click('[data-history-detail]');await click('[data-history-audit]');await page.waitForFunction(()=>document.getElementById('production-detail-versions').textContent.includes('Versi 2'));
 const before=await page.evaluate(async()=>(await fetch('/shelly/api/production/config')).json());
 await click('[data-history-cancel]');assert.equal(await page.$eval('#production-cancel-dialog',e=>e.open),true);
 await page.keyboard.press('Escape');assert.equal(await page.$eval('#production-cancel-dialog',e=>e.open),false);
 await click('[data-history-detail]');await click('[data-history-cancel]');await set('production-cancel-reason','Pembatalan fixture yang disetujui');await click('#production-cancel-submit');
 await page.waitForFunction(()=>!document.getElementById('production-cancel-dialog').open&&document.getElementById('production-history-list').textContent.includes('Dibatalkan'));
 // Dialog close-event cleanup may run after the refreshed list has rendered.
 await page.waitForFunction(()=>!document.querySelector('[data-history-cancel]'));
 assert.equal(await page.$('[data-history-cancel]'),null);
 const after=await page.evaluate(async()=>(await fetch('/shelly/api/production/config')).json());assert.deepEqual(before.workers,after.workers);assert.deepEqual(before.reporters,after.reporters);
 const csv=await page.evaluate(async()=>(await fetch(document.getElementById('production-history-export').href)).text());assert.ok(csv.includes('cancelled')&&csv.includes('Pelet A')&&csv.includes('1150'));
 await section('report');assert.equal(await page.$eval('#production-kg',e=>e.textContent),'—');assert.ok(await page.$eval('#production-count',e=>e.textContent.includes('1 dibatalkan')));
 for(const width of [320,375,768,1440]){
  await page.setViewport({width,height:900,isMobile:width<768,hasTouch:width<768});await page.waitForSelector('#app-screen:not([hidden])');await click('[data-page="production"]');
  for(const name of ['report','history','entry','manage']){
   await section(name);assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false,`${width}/${name}`);
   if(name==='manage')assert.equal(await page.$eval('[data-goods-catalog]',e=>e.checkVisibility()),true);
   if(width===375){await page.evaluate(()=>scrollTo(0,0));await page.screenshot({path:`private/items-${name}-375.png`});}
  }
 }
 page.off('dialog',acceptDialog);
 await verifyMasterDeletion({page,click,set,section});
 await click('#logout');await page.waitForSelector('#login-screen:not([hidden])');await login('viewer');await history();
 assert.equal(await page.$$eval('[data-delete-worker], [data-delete-item]',es=>es.some(e=>e.checkVisibility())),false);
 assert.equal(await page.$('[data-history-cancel]'),null);assert.equal(await page.$('[data-history-audit]'),null);
 assert.equal(await page.$$eval('[data-production-admin]',es=>es.every(e=>!e.checkVisibility())),true);
 assert.deepEqual(errors,[]);console.log(JSON.stringify({passed:true,multiItem:true,cancellation:true,audit:true,viewer:true,widths:[320,375,768,1440],errors}));
}catch(error){await page.screenshot({path:'private/items-browser-failure.png',fullPage:true});throw error;}finally{await context.close();await browser.disconnect();}

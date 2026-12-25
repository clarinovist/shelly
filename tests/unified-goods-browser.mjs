import puppeteer from 'puppeteer-core';
import assert from 'node:assert/strict';
import {mkdir} from 'node:fs/promises';
const base=process.env.TEST_URL;assert.equal(base,'http://localhost:8113');
const browser=await puppeteer.launch({executablePath:(process.env.CHROME_PATH || '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'),headless:true});
const page=await browser.newPage(),errors=[];page.on('pageerror',e=>errors.push(e.message));let accept=true;
page.on('dialog',d=>accept?d.accept():d.dismiss());await page.setRequestInterception(true);
page.on('request',r=>new URL(r.url()).origin===base||r.url().startsWith('data:')?r.continue():r.abort());
async function click(s){await page.$eval(s,e=>e.scrollIntoView({block:'center',inline:'center'}));const p=await page.$eval(s,e=>{const r=e.getBoundingClientRect(),x=r.x+r.width/2,y=r.y+r.height/2;return{x,y,hit:e.contains(document.elementFromPoint(x,y))};});assert.ok(p.hit,s);if(page.viewport().hasTouch)await page.touchscreen.tap(p.x,p.y);else await page.mouse.click(p.x,p.y);await new Promise(r=>setTimeout(r,150));}
async function set(s,v){await page.$eval(s,(e,v)=>{e.value=v;e.dispatchEvent(new Event('input',{bubbles:true}));e.dispatchEvent(new Event('change',{bubbles:true}));},v);}
async function api(path,method='GET',body){return page.evaluate(async({path,method,body})=>{const r=await fetch('/shelly/api/'+path,{method,headers:{'Content-Type':'application/json','X-CSRF-Token':state.user.csrf},...(body?{body:JSON.stringify(body)}:{})});return {status:r.status,data:await r.json()};},{path,method,body});}
async function catalog(){await click('[data-page="inventory"]');await page.waitForFunction(()=>!state.busy&&!document.getElementById('wf-refresh').disabled);await click('[data-wf-tab="stock"]');}
const kindColumnShown=()=>page.$eval('#wf-catalog-list thead th:nth-child(3)',e=>e.checkVisibility());
const overflows=()=>page.evaluate(width=>document.documentElement.scrollWidth>width,page.viewport().width);
async function login(user){await page.type('#username',user);await page.type('#password',process.env[user==='admin'?'ADMIN_PASSWORD':'VIEWER_PASSWORD']);await click('#login-form button');await page.waitForSelector('#app-screen:not([hidden])');await page.waitForFunction(()=>!state.busy);}
async function save(){await click('#wf-article-save');await page.waitForFunction(()=>document.getElementById('wf-article-editor').hidden&&!document.getElementById('wf-refresh').disabled);}
try{
 await page.setViewport({width:1440,height:1000});await page.goto(base+'/shelly/',{waitUntil:'networkidle0'});await login('admin');await catalog();
 const before=(await api('production/history')).data;
 let old=(await api('production/items')).data[0];
 assert.ok(await page.$(`[data-wf-article="item:${old.id}"]`));assert.equal((await api('production/workflow/articles')).data.length,0,'GET does not backfill');
 await click(`[data-wf-article="item:${old.id}"]`);assert.equal(await page.$eval('#wf-article-name',e=>e.value),old.name);assert.equal(await page.$eval('#wf-article-name',e=>e.disabled),true);
 assert.equal(await page.evaluate(()=>document.activeElement.id),'wf-article-save');
 assert.equal(await page.$eval('#wf-article-code',e=>e.readOnly&&!e.required&&e.value===''),true);
 await click('#wf-article-close');await click('[data-page="history"]');await catalog();await click('#wf-article-resume');assert.equal(await page.$eval('#wf-article-code',e=>e.value),'');await save();
 assert.match(await page.$eval('#wf-article-feedback',e=>e.textContent),/BRG-000001/);
 let linked=(await api('production/workflow/catalog')).data.find(r=>r.code==='BRG-000001');assert.equal(linked.production_item_id,old.id);assert.equal((await api('production/items')).data.length,1);assert.equal((await api('production/workflow/stock')).data[0].balance,null);
 assert.deepEqual((await api('production/history')).data,before);
 await click('#wf-article-create');assert.equal(await page.evaluate(()=>document.activeElement.id),'wf-article-name');assert.equal(await page.$eval('#wf-article-kind',e=>e.value),'product');assert.equal(await kindColumnShown(),false,'one kind of goods needs no kind column');
 await set('#wf-article-kind','product');await page.type('#wf-article-name','Pelet baru');await click('#wf-article-code');await page.keyboard.type('MANUAL');assert.equal(await page.$eval('#wf-article-code',e=>e.value),'');await save();
 let fresh=(await api('production/workflow/catalog')).data.find(r=>r.code==='BRG-000002');assert.notEqual(fresh.production_item_id,old.id);
 await click('[data-page="production"]');await page.waitForFunction(()=>!state.busy);await click('[data-section-target="production:entry"]');
 assert.ok(await page.$$eval('[data-line-field="item_id"] option',(es,id)=>es.some(e=>e.value===String(id)),fresh.production_item_id));
 await set('[data-line-field="item_id"]',String(fresh.production_item_id));await set('[data-line-field="kg"]','15');
 await click('[data-section-target="production:manage"]');await click('[data-goods-catalog]');await page.waitForFunction(()=>!state.busy);assert.equal(await page.$eval('[data-wf-tab="stock"]',e=>e.getAttribute('aria-pressed')),'true');
 await click(`[data-wf-article="${fresh.catalog_key}"]`);assert.equal(await page.$eval('#wf-article-code',e=>e.value),fresh.code);await set('#wf-article-name','Pelet baru diperbarui');await save();
 assert.equal((await api('production/workflow/catalog')).data.find(r=>r.id===fresh.id).code,fresh.code);
 await click('[data-page="production"]');await page.waitForFunction(()=>!state.busy);await click('[data-section-target="production:entry"]');assert.equal(await page.$eval('[data-line-field="kg"]',e=>e.value),'15');assert.equal(await page.$eval('[data-line-field="item_id"]',e=>e.value),String(fresh.production_item_id));
 assert.ok(await page.$eval('[data-line-field="item_id"]',e=>e.textContent.includes('Pelet baru diperbarui')));
 // Explicit attachment of a separate legacy item uses the selected version, not a later refresh.
 const legacy=(await api('production/items','PUT',{name:'Item terlambat',active:true})).data;
 await catalog();await click('#wf-article-create');await set('#wf-article-kind','product');await set('#wf-article-link',String(legacy.id));
 await api('production/items','PUT',{id:legacy.id,name:'Item berubah',active:true});await click('#wf-refresh');await page.waitForFunction(()=>!document.getElementById('wf-refresh').disabled);
 await click('#wf-article-save');await page.waitForFunction(()=>document.getElementById('wf-article-feedback').textContent.includes('berubah'));
 assert.equal(await page.$eval('#wf-article-name',e=>e.value),'Item terlambat');assert.equal((await api('production/workflow/articles')).data.length,2);
 await click('#wf-article-create');await set('#wf-article-kind','product');await set('#wf-article-link',String(legacy.id));await save();
 assert.equal((await api('production/items')).data.length,3);
 // The old item table's search/status/paging coverage now belongs to this unified table.
 for(let i=0;i<20;i++)assert.equal((await api('production/items','PUT',{name:`Barang lama ${String(i).padStart(2,'0')}`,active:i%2===0})).status,200);
 await catalog();assert.equal(await page.$$eval('#wf-catalog-list tbody th',es=>es.length),10);
 await click('#wf-catalog-list-next');assert.equal(await page.$$eval('#wf-catalog-list tbody th',es=>es.length),10);
 await click('#wf-catalog-list-next');assert.equal(await page.$$eval('#wf-catalog-list tbody th',es=>es.length),3);
 await set('#wf-catalog-list-search','Tidak cocok');assert.equal(await page.$$eval('#wf-catalog-list tbody th',es=>es.length),0);
 await click('#wf-catalog-list-clear');await page.select('#wf-catalog-list-filter','inactive');assert.equal(await page.$$eval('#wf-catalog-list tbody th',es=>es.length),10);
 await click('#wf-catalog-list-clear');
 for(const width of [320,390,768,1440]){
  await page.setViewport({width,height:950,isMobile:width<768,hasTouch:width<768});await page.waitForSelector('#app-screen:not([hidden])');await page.waitForFunction(()=>!state.busy);await catalog();
  if(width<768){const tableLayout=await page.$eval('#wf-catalog-list',root=>{const region=root.querySelector('.admin-list-scroll'),table=region.querySelector('table'),head=table.tHead.rows[0],headers=[...head.cells];return{clientWidth:region.clientWidth,scrollWidth:region.scrollWidth,tableWidth:table.getBoundingClientRect().width,headerHeight:head.getBoundingClientRect().height,headersNowrap:headers.every(cell=>getComputedStyle(cell).whiteSpace==='nowrap')};});assert.ok(tableLayout.scrollWidth>tableLayout.clientWidth,JSON.stringify({width,tableLayout}));assert.ok(tableLayout.tableWidth>=800,JSON.stringify({width,tableLayout}));assert.ok(tableLayout.headerHeight<80,JSON.stringify({width,tableLayout}));assert.equal(tableLayout.headersNowrap,true,JSON.stringify({width,tableLayout}));}
  await set('#wf-catalog-list-search','Pelet');assert.equal(await overflows(),false);
  await click('#wf-catalog-list-clear');await click(`[data-wf-article="${linked.catalog_key}"]`);await set('#wf-article-name','Isian tidak disimpan');await click('#wf-article-close');
  accept=false;await click('#wf-article-create');accept=true;assert.equal(await page.$eval('#wf-article-name',e=>e.value),'Isian tidak disimpan');
  await click('#wf-article-resume');await set('#wf-article-name',old.name);await click('#wf-article-close');
  await click('#wf-article-create');assert.equal(await page.$eval('#wf-article-code',e=>e.readOnly&&e.value===''),true);assert.equal(await overflows(),false);
  await mkdir('private/unified-goods-evidence',{recursive:true});await page.screenshot({path:`private/unified-goods-evidence/auto-code-editor-${width}.png`});await click('#wf-article-close');
  await mkdir('private/unified-goods-evidence',{recursive:true});await page.evaluate(()=>scrollTo(0,0));await page.screenshot({path:`private/unified-goods-evidence/catalog-${width}.png`});
 }
 assert.deepEqual((await api('production/history')).data,before);assert.equal((await api('production/workflow/documents')).data.total,0);
 // Raw material registered later shows up in the same list, and then the kind column appears.
 await catalog();await click('#wf-article-create');await set('#wf-article-kind','material');await page.type('#wf-article-name','Bahan serbuk');await save();
 await set('#wf-catalog-list-search','Bahan serbuk');assert.equal(await page.$$eval('#wf-catalog-list tbody th',es=>es.length),1);assert.equal(await kindColumnShown(),true);
 await click('#logout');await page.waitForSelector('#login-screen:not([hidden])');await login('viewer');await catalog();assert.equal(await page.$eval('#wf-article-create',e=>e.hidden),true);assert.equal(await page.$('[data-wf-article]'),null);assert.equal(await page.$('[data-wf-delete]'),null);
 assert.deepEqual(errors,[]);console.log(JSON.stringify({passed:true,legacyIdentityPreserved:true,singleRegistration:true,automaticReadOnlyCode:true,productionDraftPreserved:true,staleAttachmentGuard:true,historyUnchanged:true,noStockOrKgCreated:true,viewer:true,widths:[320,390,768,1440]}));
}catch(e){await mkdir('private/unified-goods-evidence',{recursive:true});await page.screenshot({path:'private/unified-goods-evidence/failure.png'});console.error(JSON.stringify({errors}));throw e;}finally{await browser.close();}

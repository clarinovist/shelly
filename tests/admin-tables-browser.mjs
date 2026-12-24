import puppeteer from 'puppeteer-core';
import assert from 'node:assert/strict';
const base=process.env.TEST_URL;assert.equal(base,'http://localhost:8099');
const browser=await puppeteer.connect({browserURL:'http://127.0.0.1:9223'}),context=await browser.createBrowserContext(),page=await context.newPage();
const errors=[],external=[],mutations=[],testMessages=[];let accept=false;
page.on('pageerror',e=>errors.push(e.message));page.on('dialog',d=>accept?d.accept():d.dismiss());
await page.setRequestInterception(true);
page.on('request',r=>{
 const u=new URL(r.url());if(u.protocol==='data:')return r.continue();
 if(u.origin!==base){external.push(u.origin);return r.abort();}
 if(/\/owners\/\d+\/test$/.test(u.pathname)){testMessages.push(u.pathname);return r.respond({status:200,contentType:'application/json',body:'{"ok":true}'});}
 if(!['GET','HEAD'].includes(r.method())&&!/\/api\/(login|logout)$/.test(u.pathname))mutations.push(u.pathname);
 r.continue();
});
// Event terakhir dicatat agar kegagalan di CI membedakan "ketukan tidak menjadi klik" dari "klik diabaikan aplikasi".
await page.evaluateOnNewDocument(()=>{
 window.__events=[];
 for(const name of ['touchstart','touchend','touchcancel','pointercancel','click','scrollend'])document.addEventListener(name,event=>{
  const target=event.target,label=target.closest?.('[data-page]')?.dataset.page||target.id||target.className||target.nodeName;
  window.__events=[...window.__events,`${Math.round(performance.now())} ${name} ${label}`].slice(-12);
 },true);
});
// Guliran sentuh berlanjut sesudah jari diangkat; tunggu posisinya diam sebelum mengetuk lagi.
async function waitScrollSettled(selector){
 await page.$eval(selector,element=>new Promise((resolve,reject)=>{
  const started=performance.now();let last=element.scrollLeft,since=started;
  const check=()=>{const now=performance.now();
   if(element.scrollLeft!==last){last=element.scrollLeft;since=now;}
   if(now-since>=250)return resolve();
   if(now-started>5000)return reject(new Error('Guliran tidak berhenti'));
   requestAnimationFrame(check);};
  check();
 }));
}
async function click(selector){
 await page.$eval(selector,e=>e.scrollIntoView({block:'center',inline:'center'}));
 const p=await page.$eval(selector,e=>{const r=e.getBoundingClientRect(),x=r.x+r.width/2,y=r.y+r.height/2,h=document.elementFromPoint(x,y);return{x,y,h:r.height,hit:e===h||e.contains(h)};});
 assert.ok(p.hit&&p.h>=44,JSON.stringify({selector,...p}));
 if(page.viewport().hasTouch)await page.touchscreen.tap(p.x,p.y);else await page.mouse.click(p.x,p.y);
 await new Promise(r=>setTimeout(r,130));
}
async function waitVisible(selector){
 try{await page.waitForSelector(selector,{visible:true,timeout:10000});}
 catch(error){
  const state=await page.evaluate(s=>{const b=document.querySelector(s);return{width:innerWidth,openPages:[...document.querySelectorAll('[id^="page-"]')].filter(p=>!p.hidden).map(p=>p.id),
   button:b&&{hidden:b.hidden,display:getComputedStyle(b).display,hiddenAncestor:b.parentElement.closest('[hidden]')?.id||null},events:window.__events};},selector);
  throw new Error(selector+' tidak tampil: '+JSON.stringify(state));
 }
}
async function set(id,value){await page.$eval('#'+id,(e,v)=>{e.value=v;e.dispatchEvent(new Event('input',{bubbles:true}));},value);}
async function login(user){await page.type('#username',user);await page.type('#password',`isolated-${user}-password`);await click('#login-form button');await page.waitForSelector('#app-screen:not([hidden])');}
async function production(){await page.waitForSelector('#app-screen:not([hidden])');await click('[data-page="production"]');await waitVisible('[data-section-target="production:manage"]');await click('[data-section-target="production:manage"]');for(const id of ['production-workers-panel','production-settings'])if(!await page.$eval('#'+id,e=>e.open))await click('#'+id+' > summary');await page.waitForFunction(()=>document.querySelector('#production-worker-list tbody th'));}
async function owners(){await page.waitForSelector('#app-screen:not([hidden])');await click('[data-page="settings"]');await waitVisible('[data-section-target="settings:telegram"]');await click('[data-section-target="settings:telegram"]');await page.waitForFunction(()=>document.querySelector('#owners-list tbody th'));}
async function count(id,n){assert.equal(await page.$$eval('#'+id+' tbody th',e=>e.length),n);}
async function search(id,text){await set(id+'-search',text);}
async function listing(id){return page.$eval('#'+id+' tbody',e=>e.textContent);}
const lists=['production-worker-list','production-reporter-list','owners-list'];
try{
 await page.setViewport({width:1440,height:1000});await page.goto(base+'/shelly/',{waitUntil:'networkidle0'});await login('admin');await production();
 for(const editor of ['production-worker-editor','production-reporter-editor'])assert.equal(await page.$eval('#'+editor,e=>e.open),false);
 const semantics=await page.evaluate(()=>{
  const ids=[...document.querySelectorAll('[id]')].map(e=>e.id);
  return {unique:ids.length===new Set(ids).size,labels:[...document.querySelectorAll('.admin-list input,.admin-list select')].every(e=>e.labels.length>0),captions:[...document.querySelectorAll('.admin-list table')].every(e=>!!e.caption),headers:[...document.querySelectorAll('.admin-list thead th')].every(e=>e.scope==='col'),nestedForms:!!document.querySelector('form form')};
 });
 assert.deepEqual(semantics,{unique:true,labels:true,captions:true,headers:true,nestedForms:false});
 for(const id of lists.slice(0,2)){
  await count(id,10);await click('#'+id+'-next');await count(id,10);await click('#'+id+'-next');await count(id,1);
  assert.equal(await page.$eval('#'+id+'-next',e=>e.disabled),true);
  await search(id,'not found');await count(id,0);assert.ok((await listing(id)).includes('Tidak ada hasil'));
  await click('#'+id+'-clear');await page.select('#'+id+'-filter','inactive');await count(id,7);
  await click('#'+id+'-clear');await count(id,10);
 }
 // Draft, hidden ID and mapping survive filters, page changes and navigation.
 await search('production-worker-list','Operator 21');await click('[data-worker="21"]');await set('production-worker-name','Draft untouched');
 await click('#production-worker-list-clear');await click('#production-worker-list-next');assert.equal(await page.$eval('#production-worker-name',e=>e.value),'Draft untouched');
 await click('#production-worker-reset');assert.equal(await page.$eval('#production-worker-editor',e=>e.open),false);assert.equal(await page.$eval('#production-worker-id',e=>e.value),'');
 await search('production-worker-list','<img');assert.equal(await page.$('#production-worker-list img'),null);assert.ok((await listing('production-worker-list')).includes('<img src=x'));
 // Delete the only row on last page: page clamps instead of showing an empty page.
 await click('#production-worker-list-clear');await click('#production-worker-list-next');await click('#production-worker-list-next');
 const target=await page.$eval('#production-worker-list [data-delete-worker]',e=>e.dataset.deleteWorker);accept=true;await click(`#production-worker-list [data-delete-worker="${target}"]`);accept=false;
 await page.waitForFunction(()=>document.getElementById('production-worker-feedback').textContent.includes('dihapus'));await count('production-worker-list',10);
 assert.ok(await page.$eval('#production-worker-list-count',e=>e.textContent.includes('Halaman 2/2')));
 // Add and server validation failure: errors keep editor open; success closes it.
 await click('#production-worker-editor > summary');await set('production-worker-name','Operator 01');await click('#production-worker-save');
 await page.waitForFunction(()=>document.getElementById('production-worker-feedback').textContent.includes('sudah ada'));assert.equal(await page.$eval('#production-worker-editor',e=>e.open),true);
 await set('production-worker-name','Operator created');await click('#production-worker-save');await page.waitForFunction(()=>!document.getElementById('production-worker-editor').open);
 await search('production-reporter-list','100001');await count('production-reporter-list',1);await click('[data-reporter="100001"]');assert.equal(await page.$eval('#production-reporter-worker',e=>e.value),'1');
 await page.select('#production-reporter-worker','2');await search('production-reporter-list','Operator 02');assert.equal(await page.$eval('#production-reporter-worker',e=>e.value),'2');
 await click('#production-reporter-form [type="submit"]');await page.waitForFunction(()=>!document.getElementById('production-reporter-editor').open);
 await search('production-reporter-list','100001');assert.ok((await listing('production-reporter-list')).includes('Operator 02'));
 // Owners have distinct ready/draft/unverified states and guarded real-message action.
 await owners();assert.equal(await page.$eval('#owner-editor',e=>e.open),false);await count('owners-list',10);
 await click('#owners-list-next');await click('#owners-list-next');await count('owners-list',1);await click('#owners-list-clear');
 for(const [status,n] of [['active',6],['inactive',5],['draft',5],['unverified',5]]){await page.select('#owners-list-filter',status);await count('owners-list',n);}
 await page.select('#owners-list-filter','active');await click('[data-owner-test]');assert.equal(testMessages.length,0,'Dismiss does not send');
 accept=true;await click('[data-owner-test]');accept=false;assert.equal(testMessages.length,1,'Mock only, never server/network Telegram');
 await click('#owners-list-clear');await search('owners-list','owner_02');await click('[data-owner-edit="2"]');await set('owner-name','Owner draft edited');
 await click('#owners-refresh');assert.equal(await page.$eval('#owner-name',e=>e.value),'Owner draft edited');
 await page.select('#owner-candidate','777777');assert.equal(await page.$eval('#owner-confirm',e=>e.checked),false);assert.equal(await page.$eval('#owner-username',e=>e.value),'owner_02');
 await click('#owner-save');await page.waitForFunction(()=>document.getElementById('owner-feedback').textContent.includes('konfirmasi identitas'));
 assert.equal(await page.$eval('#owner-editor',e=>e.open),true);await click('#owner-reset');
 await click('#owner-editor > summary');await set('owner-name','New draft owner');await click('#owner-save');await page.waitForFunction(()=>!document.getElementById('owner-editor').open);
 await search('owners-list','New draft');await count('owners-list',1);assert.ok((await listing('owners-list')).includes('Draf'));
 // Keyboard access to native editor and preserved draft across settings categories.
 await page.focus('#owner-editor > summary');await page.keyboard.press('Enter');await page.waitForFunction(()=>document.getElementById('owner-editor').open);
 await set('owner-name','Unsaved owner');await click('[data-section-target="settings:energy"]');await click('[data-section-target="settings:telegram"]');assert.equal(await page.$eval('#owner-name',e=>e.value),'Unsaved owner');await click('#owner-reset');
 for(const width of [320,390,768,1440]){
  await page.setViewport({width,height:900,isMobile:width<768,hasTouch:width<768});await production();
  for(const id of lists.slice(0,2)){
   await click('#'+id+'-clear');await count(id,10);await click('#'+id+'-next');
   assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false,`${width}/${id}`);
   const region='#'+id+' .admin-list-scroll';await page.$eval(region,e=>e.scrollIntoView({block:'center'}));
   if(width<768){
    // ArrowRight scrolls horizontally; End scrolls vertically in Chrome.
    await page.focus(region);await page.keyboard.press('ArrowRight');
    await page.waitForFunction(s=>document.querySelector(s).scrollLeft>0,{},region);
    await page.$eval(region,e=>{e.scrollLeft=0;e.scrollIntoView({block:'center'});});
    const box=await page.$eval(region,e=>{const r=e.getBoundingClientRect();return {x:r.right-24,y:Math.max(120,r.top+30)};});
    const cdp=await page.createCDPSession();await cdp.send('Input.dispatchTouchEvent',{type:'touchStart',touchPoints:[box]});
    for(let i=1;i<=6;i++){await cdp.send('Input.dispatchTouchEvent',{type:'touchMove',touchPoints:[{x:box.x-i*15,y:box.y}]});await new Promise(r=>setTimeout(r,20));}
    await cdp.send('Input.dispatchTouchEvent',{type:'touchEnd',touchPoints:[]});await cdp.detach();
    await page.waitForFunction(s=>document.querySelector(s).scrollLeft>0,{},region);
    await waitScrollSettled(region);
   }
  }
  await owners();await click('#owners-list-clear');await count('owners-list',10);
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false,`${width}/owners`);
  if(width===390||width===1440){
   await page.$eval('#owners-panel',e=>e.scrollIntoView({block:'start'}));
   await (await page.$('#owners-panel')).screenshot({path:`private/admin-tables-owners-${width}.png`});
   await production();await click('#production-reporter-list-clear');
   await (await page.$('#production-settings')).screenshot({path:`private/admin-tables-reporters-${width}.png`});
   await owners();
  }
 }
 await search('owners-list','Owner');await click('#logout');await page.waitForSelector('#login-screen:not([hidden])');await login('viewer');await click('[data-page="settings"]');
 assert.equal(await page.$eval('#owners-panel',e=>e.checkVisibility()),false);assert.equal(await page.$eval('#owners-list-search',e=>e.value),'');await count('owners-list',0);
 await click('[data-page="production"]');assert.equal(await page.$$eval('[data-production-admin]',es=>es.every(e=>!e.checkVisibility())),true);
 for(const id of lists.slice(0,2)){assert.equal(await page.$eval('#'+id+'-search',e=>e.value),'');await count(id,0);}
 assert.deepEqual(errors,[]);assert.deepEqual(external,[]);
 console.log(JSON.stringify({passed:true,rosters:3,pageSize:10,widths:[320,390,768,1440],search:true,status:true,editDraft:true,ownerConfirmation:true,testMessagesMocked:testMessages.length,viewer:true,errors,mutations}));
}catch(e){await page.screenshot({path:'private/admin-tables-failure.png',fullPage:true});throw e;}finally{await context.close();await browser.disconnect();}

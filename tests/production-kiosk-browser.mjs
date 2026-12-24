import puppeteer from 'puppeteer-core';
import assert from 'node:assert/strict';

const base=process.env.TEST_URL;assert.equal(base,'http://localhost:8114');
const browser=await puppeteer.launch({executablePath:(process.env.CHROME_PATH || '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'),headless:true});
const page=await browser.newPage(),errors=[],external=[],apiLog=[];let lose=false,stub=null;
page.on('pageerror',error=>errors.push(error.message));
await page.setRequestInterception(true);
// Isi respons fetch harus dibaca; bila tidak, Node menahan koneksinya dan suite baru selesai sesudah 5 menit.
page.on('request',async request=>{
 const url=new URL(request.url());
 if(url.origin!==base&&!request.url().startsWith('data:')){external.push(request.url());return request.abort();}
 const apiPath=url.pathname.split('/shelly/api/')[1];
 if(apiPath)apiLog.push({method:request.method(),path:apiPath,body:request.postData()});
 const reply=apiPath?await stub?.(request,apiPath):null;
 if(reply==='abort')return request.abort('failed');
 if(reply)return request.respond(reply);
 if(lose&&request.method()==='POST'&&url.pathname.endsWith('/production/kiosk/entries')){
  lose=false;const saved=await fetch(request.url(),{method:'POST',headers:request.headers(),body:request.postData()});assert.equal(saved.status,200);await saved.arrayBuffer();return request.abort('failed');
 }
 return request.continue();
});
const pause=()=>new Promise(resolve=>setTimeout(resolve,100));
async function click(selector){await page.waitForSelector(selector,{visible:true});await page.$eval(selector,node=>node.scrollIntoView({block:'center'}));await pause();const point=await page.$eval(selector,node=>{const r=node.getBoundingClientRect(),x=r.x+r.width/2,y=r.y+r.height/2;return{x,y,hit:node.contains(document.elementFromPoint(x,y)),w:r.width,h:r.height};});assert.ok(point.hit,selector+' obstructed');assert.ok(point.h>=44,selector+' touch target too short');if(page.viewport().hasTouch)await page.touchscreen.tap(point.x,point.y);else await page.mouse.click(point.x,point.y);await pause();}
async function set(selector,value){await page.$eval(selector,(node,next)=>{node.value=next;node.dispatchEvent(new Event('input',{bubbles:true}));node.dispatchEvent(new Event('change',{bubbles:true}));},value);}
async function login(user='operator-produksi'){const passwords={viewer:'isolated-viewer-password','operator-produksi':'isolated-kiosk-password'};await set('#kiosk-username',user);await set('#kiosk-password',passwords[user]);await click('#kiosk-login-form button');}
async function choose(worker,item,value){await click(`#kiosk-workers [data-choice="${worker}"]`);await click(`#kiosk-items [data-choice="${item}"]`);await set('#kiosk-kg',value);await click('#kiosk-review');await page.waitForSelector('#kiosk-review-panel:not([hidden])');}
const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
const jsonReply=(status,body)=>({status,contentType:'application/json',body:JSON.stringify(body)});
const LOCKED='Kiosk terkunci. Silakan masuk kembali.';
const text=selector=>page.$eval(selector,node=>node.textContent);
const hidden=selector=>page.$eval(selector,node=>node.hidden);
const focused=()=>page.evaluate(()=>document.activeElement.id);
const stateReads=()=>apiLog.filter(row=>row.path==='production/kiosk/state').length;
const entryPosts=()=>apiLog.filter(row=>row.method==='POST'&&row.path==='production/kiosk/entries');
const readApi=path=>page.evaluate(async path=>await (await fetch('/shelly/api/'+path)).json(),path);
const onState=reply=>(request,path)=>request.method()==='GET'&&path==='production/kiosk/state'?reply:null;
const waitSuccess=()=>page.waitForSelector('#kiosk-success:not([hidden])',{timeout:5000});
const waitLogin=()=>page.waitForSelector('#kiosk-login:not([hidden])',{timeout:5000});
const reopen=async()=>{await page.goto(base+'/shelly/kiosk/',{waitUntil:'networkidle0'});await page.waitForSelector('#kiosk-app:not([hidden])');};
const wake=async()=>{await page.evaluate(()=>window.dispatchEvent(new Event('online')));await sleep(400);};
// Item 1: simpanan yang berhasil tetap berhasil walau muat ulang sesudahnya gagal.
async function savedEvenWhenReloadFails(){
 await reopen();await choose(1,1,'1');stub=onState('abort');await click('#kiosk-save');await waitSuccess();
 await page.waitForFunction(()=>!document.getElementById('success-note').hidden,{timeout:5000});
 assert.ok((await text('#success-title')).includes('1 kg'));assert.ok((await text('#success-note')).includes('belum dimuat ulang'));assert.equal(await text('#kiosk-save-error'),'');
 stub=null;await click('#kiosk-next');assert.equal(await text('#kiosk-save'),'Konfirmasi & simpan');
}
async function savedEvenWhenReloadIsLocked(){
 await choose(1,1,'1');stub=onState(jsonReply(401,{detail:LOCKED}));await click('#kiosk-save');await waitSuccess();
 await page.waitForFunction(()=>!document.getElementById('success-note').hidden,{timeout:5000});
 assert.equal(await hidden('#kiosk-login'),true);assert.ok((await text('#success-title')).includes('1 kg'));
 await click('#kiosk-next');await waitLogin();assert.equal(await text('#kiosk-login-error'),LOCKED);assert.equal(await focused(),'kiosk-username');
 stub=null;await login();await page.waitForSelector('#kiosk-app:not([hidden])');
}
// Item 2 dan 3: hasil tidak pasti dikirim ulang dengan isi yang sama persis; 4xx membuka kunci.
async function uncertainRetryResendsSameBody(){
 await reopen();const before=(await readApi('production/kiosk/state')).period.total_grams;
 await choose(1,1,'2');let committed=false;
 stub=async(request,path)=>{
  if(committed||request.method()!=='POST'||path!=='production/kiosk/entries')return null;
  committed=true;const saved=await fetch(request.url(),{method:'POST',headers:request.headers(),body:request.postData()});assert.equal(saved.status,200);await saved.arrayBuffer();
  return{status:502,contentType:'text/html',body:'<html><body>502 Bad Gateway</body></html>'};
 };
 const first=entryPosts().length;await click('#kiosk-save');await page.waitForFunction(()=>document.getElementById('kiosk-save-error').textContent.includes('Jangan ubah data'));
 assert.ok((await text('#kiosk-save-error')).includes('HTTP 502'));assert.ok(!(await text('#kiosk-save-error')).includes('Unexpected token'));
 assert.equal(await page.$eval('#kiosk-back',node=>node.disabled),true);
 const reads=stateReads();await wake();assert.equal(stateReads(),reads,'no self refresh while uncertain');
 await click('#kiosk-save');await waitSuccess();const bodies=entryPosts().slice(first).map(row=>row.body);
 assert.equal(bodies.length,2);assert.equal(bodies[0],bodies[1],'retry must resend the frozen body');
 assert.equal((await readApi('production/kiosk/state')).period.total_grams,before+2000);await click('#kiosk-next');
}
async function definiteRejectionUnlocks(){
 await choose(1,1,'3');let replies=['abort',jsonReply(409,{detail:'Ditolak uji.'})];
 stub=(request,path)=>request.method()==='POST'&&path==='production/kiosk/entries'?replies.shift():null;
 await click('#kiosk-save');await page.waitForFunction(()=>document.getElementById('kiosk-save-error').textContent.includes('Jangan ubah data'));
 assert.equal(await page.$eval('#kiosk-back',node=>node.disabled),true);
 await click('#kiosk-save');await page.waitForFunction(()=>document.getElementById('kiosk-save-error').textContent==='Ditolak uji.');
 assert.equal(await page.$eval('#kiosk-back',node=>node.disabled),false);assert.equal(await text('#kiosk-save'),'Konfirmasi & simpan');
 stub=null;await click('#kiosk-back');await set('#kiosk-kg','');
}
// Item 4: sesi habis saat dialog koreksi terbuka.
async function expiryClosesCorrection(){
 await reopen();await click('#kiosk-history-open');await click('[data-correct-entry]');await page.waitForSelector('#kiosk-correction[open]');
 await set('#kiosk-correction-reason','Salah baca timbangan');
 stub=(request,path)=>request.method()==='PUT'?jsonReply(401,{detail:LOCKED}):null;
 await click('#kiosk-correction-save');await waitLogin();
 assert.equal(await page.$eval('#kiosk-correction',node=>node.open),false);assert.equal(await text('#kiosk-login-error'),LOCKED);assert.equal(await focused(),'kiosk-username');
 stub=null;await login();await page.waitForSelector('#kiosk-app:not([hidden])');
}
// Koreksi yang sudah tersimpan tidak dilaporkan gagal bila muat ulang sesudahnya gagal.
async function correctionSavedEvenWhenReloadFails(){
 await reopen();await click('#kiosk-history-open');await click('[data-correct-entry]');await page.waitForSelector('#kiosk-correction[open]');
 await set('#kiosk-correction-reason','Salah baca timbangan');stub=onState('abort');await click('#kiosk-correction-save');
 await page.waitForFunction(()=>document.getElementById('kiosk-history-feedback').textContent.includes('Koreksi tersimpan'),{timeout:5000});
 assert.equal(await page.$eval('#kiosk-correction',node=>node.open),false);assert.ok((await text('#kiosk-history-feedback')).includes('belum dimuat ulang'));
 stub=null;await click('#kiosk-history-close');
}
// Sesi habis saat simpanan belum pasti: operator diingatkan sebelum mengetik ulang.
async function expiryWhileUncertainWarns(){
 await reopen();await choose(1,1,'2');const replies=['abort',jsonReply(401,{detail:LOCKED})];
 stub=(request,path)=>request.method()==='POST'&&path==='production/kiosk/entries'?replies.shift():null;
 await click('#kiosk-save');await page.waitForFunction(()=>document.getElementById('kiosk-save-error').textContent.includes('Jangan ubah data'));
 await click('#kiosk-save');await waitLogin();assert.ok((await text('#kiosk-login-error')).includes('belum terkonfirmasi'));
 stub=null;await login();await page.waitForSelector('#kiosk-app:not([hidden])');assert.equal(await hidden('#kiosk-review-panel'),true);
}
// Item 5: pergantian shift tidak memindahkan draf diam-diam.
async function shiftChangeKeepsDraft(){
 await reopen();const real=await readApi('production/kiosk/state'),old=real.period;
 const fresh={...old,start:old.start+43200,end:old.end+43200,shift_number:old.shift_number===1?2:1,total_grams:0};
 const serve=periods=>onState(jsonReply(200,{...real,period:periods[0],periods}));
 await click(`#kiosk-workers [data-choice="2"]`);await click(`#kiosk-items [data-choice="2"]`);await set('#kiosk-kg','4');const label=await text('#kiosk-shift');
 stub=serve([fresh,{...old,late_entry:true}]);await click('#kiosk-refresh');await sleep(400);
 assert.equal(await text('#kiosk-shift'),label,'draft stays on its period');assert.equal(await hidden('#kiosk-late-warning'),false);assert.equal(await hidden('#kiosk-period-notice'),true);
 stub=serve([fresh]);await click('#kiosk-refresh');await sleep(400);
 assert.notEqual(await text('#kiosk-shift'),label);assert.equal(await hidden('#kiosk-period-notice'),false);assert.equal(await page.$eval('#kiosk-kg',node=>node.value),'4');
 stub=null;await reopen();await click(`#kiosk-workers [data-choice="2"]`);stub=serve([fresh]);await click('#kiosk-refresh');await sleep(400);
 assert.notEqual(await text('#kiosk-shift'),label,'without a draft the current shift is followed');assert.equal(await hidden('#kiosk-period-notice'),true);stub=null;
}
// Item 6: muat sendiri hanya di panel input, tanpa mengganggu pilihan.
async function refreshesByItself(){
 await reopen();await click(`#kiosk-workers [data-choice="2"]`);await set('#kiosk-kg','6');
 await page.$eval('#kiosk-workers [data-choice="2"]',node=>{node.dataset.marker='tetap';});
 let reads=stateReads();await wake();assert.equal(stateReads(),reads+1,'online refreshes');
 reads=stateReads();await page.evaluate(()=>window.__kioskTick());await sleep(400);assert.equal(stateReads(),reads+1,'timer refreshes');
 reads=stateReads();await page.evaluate(()=>document.dispatchEvent(new Event('visibilitychange')));await sleep(400);assert.equal(stateReads(),reads+1,'return to the tab refreshes');
 assert.equal(await page.$eval('#kiosk-workers [data-choice="2"]',node=>node.dataset.marker),'tetap','unchanged choices are not rebuilt');
 assert.equal(await page.$eval('#kiosk-workers [data-choice="2"]',node=>node.getAttribute('aria-pressed')),'true');assert.equal(await page.$eval('#kiosk-kg',node=>node.value),'6');
 await click(`#kiosk-items [data-choice="2"]`);await click('#kiosk-review');reads=stateReads();await wake();assert.equal(stateReads(),reads,'not during review');await click('#kiosk-back');
 await click('#kiosk-history-open');reads=stateReads();await wake();assert.equal(stateReads(),reads,'not during history');await click('#kiosk-history-close');await set('#kiosk-kg','');
}
// Item 7: ketuk ganda "Muat berikutnya".
async function loadMoreOnce(){
 let id=0;const row=()=>({id:++id,grams:1000,operator_name:'Budi',items:[{item_name:'Pelet A'}],start:1782000000,period_end:1782043200,shift_number:1,status:'active',version:1});
 stub=async(request,path)=>{if(!path.startsWith('production/kiosk/history'))return null;await sleep(300);return jsonReply(200,{rows:[row()],total:60});};
 await click('#kiosk-history-open');await page.waitForSelector('#kiosk-history-more:not([hidden])');
 await page.$eval('#kiosk-history-more',node=>{node.click();node.click();});await sleep(900);
 assert.equal(await page.$$eval('.room-history-row',nodes=>nodes.length),2);assert.equal(id,2);
 stub=null;await click('#kiosk-history-close');
}
try{
 await page.evaluateOnNewDocument(()=>{const real=window.setInterval.bind(window);window.setInterval=(fn,ms)=>{if(ms===60000)window.__kioskTick=fn;return real(fn,ms);};});
 await page.setViewport({width:1024,height:900});await page.goto(base+'/shelly/kiosk/',{waitUntil:'networkidle0'});
 assert.ok(await page.$eval('#kiosk-login',node=>!node.hidden));await login('viewer');await page.waitForFunction(()=>document.getElementById('kiosk-login-error').textContent.includes('salah'));
 await login();await page.waitForSelector('#kiosk-app:not([hidden])');
 assert.ok(await page.$eval('#kiosk-shift',node=>node.textContent.includes('Shift 2')));assert.equal(await page.$$eval('[data-period-start]',nodes=>nodes.length),2);
 assert.equal(await page.$$eval('#kiosk-workers [data-choice]',nodes=>nodes.length),4);assert.equal(await page.$$eval('#kiosk-items [data-choice]',nodes=>nodes.length),6);
 assert.ok(await page.$eval('.channel-warning:not(#kiosk-late-warning)',node=>node.textContent.includes('Telegram')));
 await click('#kiosk-periods [data-period-start]:last-child');assert.ok(await page.$eval('#kiosk-late-warning',node=>!node.hidden&&node.textContent.includes('shift sebelumnya')));
 await choose(1,1,'12,5');assert.ok(await page.$eval('#review-period',node=>node.textContent.includes('Shift 1')));assert.ok(await page.$eval('#review-late-warning',node=>!node.hidden&&node.textContent.includes('shift sebelumnya')));assert.ok(await page.$eval('#kiosk-periods [data-period-start]:last-child',node=>node.disabled));assert.equal(await page.$eval('#review-operator',node=>node.textContent),'Budi');assert.equal(await page.$eval('#review-item',node=>node.textContent),'Pelet A');assert.equal(await page.$eval('#review-kg',node=>node.textContent),'12,5 kg');
 await click('#kiosk-save');try{await page.waitForSelector('#kiosk-success:not([hidden])',{timeout:5000});}catch(error){console.error(await page.evaluate(()=>({saveError:document.getElementById('kiosk-save-error').textContent,entryError:document.getElementById('kiosk-entry-error').textContent,stateError:document.getElementById('kiosk-state-error').textContent,reviewHidden:document.getElementById('kiosk-review-panel').hidden,successHidden:document.getElementById('kiosk-success').hidden})));throw error;}assert.ok(await page.$eval('#success-title',node=>node.textContent.includes('12,5 kg')));
 await click('#kiosk-next');await click('#kiosk-history-open');await page.waitForSelector('#kiosk-history:not([hidden])');assert.equal(await page.$eval('#kiosk-history .eyebrow',node=>node.textContent),'RUANG-PRODUKSI-01');assert.equal(await page.$$eval('[data-correct-entry]',nodes=>nodes.length),1);await click('[data-correct-entry]');await page.waitForSelector('#kiosk-correction[open]');await set('#kiosk-correction-kg','10');await set('#kiosk-correction-reason','Koreksi timbangan kiosk');await click('#kiosk-correction-save');await page.waitForFunction(()=>document.getElementById('kiosk-history-feedback').textContent.includes('tersimpan'));assert.ok(await page.$eval('#kiosk-history-list',node=>node.textContent.includes('10 kg')));await click('#kiosk-history-close');
 await click('#kiosk-periods [data-period-start]:first-child');assert.ok(await page.$eval('#kiosk-late-warning',node=>node.hidden));
 await choose(2,2,'7.5');assert.ok(await page.$eval('#review-late-warning',node=>node.hidden));lose=true;await click('#kiosk-save');await page.waitForFunction(()=>document.getElementById('kiosk-save-error').textContent.includes('Jangan ubah data'));
 assert.equal(await page.$eval('#review-kg',node=>node.textContent),'7,5 kg');assert.equal(await page.$eval('#kiosk-save',node=>node.textContent),'Coba simpan kembali');
 await click('#kiosk-save');await page.waitForSelector('#kiosk-success:not([hidden])');assert.ok(await page.$eval('#success-title',node=>node.textContent.includes('#2')));
 const recent=await page.evaluate(async()=>await (await fetch('/shelly/api/production/kiosk/recent')).json());assert.equal(recent.rows.length,2);assert.equal(new Set(recent.rows.map(row=>row.id)).size,2);
 const state=await page.evaluate(async()=>await (await fetch('/shelly/api/production/kiosk/state')).json());assert.equal(state.period.total_grams,7500);assert.equal(state.periods[1].total_grams,10000);assert.equal(state.periods[1].late_entry,true);
 const viewports=[[320,900],[375,900],[768,900],[1024,768],[1180,820],[1366,820],[1440,900]];
 for(const [width,height] of viewports){await page.setViewport({width,height,isMobile:width<768,hasTouch:width<768});await page.goto(base+'/shelly/kiosk/',{waitUntil:'networkidle0'});await page.waitForSelector('#kiosk-app:not([hidden])');const layout=await page.evaluate(()=>{const input=document.getElementById('kiosk-kg').getBoundingClientRect(),action=document.getElementById('kiosk-review').getBoundingClientRect(),card=document.querySelector('.entry-card').getBoundingClientRect();return{horizontal:document.documentElement.scrollWidth>innerWidth,inputVisible:input.bottom<=innerHeight,actionVisible:action.bottom<=innerHeight,cardBottom:card.bottom,viewport:innerHeight};});assert.equal(layout.horizontal,false);if(width>=1024&&height>=768){assert.equal(layout.inputVisible,true,JSON.stringify({width,height,layout}));assert.equal(layout.actionVisible,true,JSON.stringify({width,height,layout}));}}
 await page.setViewport({width:1024,height:900,isMobile:false,hasTouch:false});
 for(const check of [savedEvenWhenReloadFails,savedEvenWhenReloadIsLocked,uncertainRetryResendsSameBody,definiteRejectionUnlocks,expiryClosesCorrection,correctionSavedEvenWhenReloadFails,expiryWhileUncertainWarns,shiftChangeKeepsDraft,refreshesByItself,loadMoreOnce]){console.log('check '+check.name);await check();}
 await click('#kiosk-logout');await page.waitForSelector('#kiosk-login:not([hidden])');
 await page.reload({waitUntil:'networkidle0'});await waitLogin();assert.equal(await text('#kiosk-login-error'),'','no error on first load without a session');
 assert.deepEqual(errors,[]);assert.deepEqual(external,[]);
 console.log(JSON.stringify({passed:true,inputs:2,currentShiftKg:7.5,previousShiftLateEntryKg:10,roomId:'RUANG-PRODUKSI-01',lateEntryChoice:true,reviewPeriodLocked:true,inKioskHistoryCorrection:true,lostResponseRetry:true,viewerDenied:true,saveSurvivesReloadFailure:true,frozenRetryBody:true,shiftChangeKeepsDraft:true,selfRefresh:true,viewports,tabletLandscapeOneScreen:true,errors,external}));
}finally{await browser.close();}

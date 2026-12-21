import puppeteer from '/Users/nugroho/.pi/agent/skills/browser-tools/node_modules/puppeteer-core/lib/puppeteer/puppeteer-core.js';
import assert from 'node:assert/strict';

const base=process.env.TEST_URL;assert.equal(base,'http://localhost:8114');
const browser=await puppeteer.launch({executablePath:'/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',headless:true});
const page=await browser.newPage(),errors=[],external=[];let lose=false;
page.on('pageerror',error=>errors.push(error.message));
await page.setRequestInterception(true);
page.on('request',async request=>{
 const url=new URL(request.url());
 if(url.origin!==base&&!request.url().startsWith('data:')){external.push(request.url());return request.abort();}
 if(lose&&request.method()==='POST'&&url.pathname.endsWith('/production/kiosk/entries')){
  lose=false;const saved=await fetch(request.url(),{method:'POST',headers:request.headers(),body:request.postData()});assert.equal(saved.status,200);return request.abort('failed');
 }
 return request.continue();
});
const pause=()=>new Promise(resolve=>setTimeout(resolve,100));
async function click(selector){await page.waitForSelector(selector,{visible:true});await page.$eval(selector,node=>node.scrollIntoView({block:'center'}));await pause();const point=await page.$eval(selector,node=>{const r=node.getBoundingClientRect(),x=r.x+r.width/2,y=r.y+r.height/2;return{x,y,hit:node.contains(document.elementFromPoint(x,y)),w:r.width,h:r.height};});assert.ok(point.hit,selector+' obstructed');assert.ok(point.h>=44,selector+' touch target too short');if(page.viewport().hasTouch)await page.touchscreen.tap(point.x,point.y);else await page.mouse.click(point.x,point.y);await pause();}
async function set(selector,value){await page.$eval(selector,(node,next)=>{node.value=next;node.dispatchEvent(new Event('input',{bubbles:true}));node.dispatchEvent(new Event('change',{bubbles:true}));},value);}
async function login(user='operator-produksi'){const passwords={viewer:'isolated-viewer-password','operator-produksi':'isolated-kiosk-password'};await set('#kiosk-username',user);await set('#kiosk-password',passwords[user]);await click('#kiosk-login-form button');}
async function choose(worker,item,value){await click(`#kiosk-workers [data-choice="${worker}"]`);await click(`#kiosk-items [data-choice="${item}"]`);await set('#kiosk-kg',value);await click('#kiosk-review');await page.waitForSelector('#kiosk-review-panel:not([hidden])');}
try{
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
 await click('#kiosk-logout');await page.waitForSelector('#kiosk-login:not([hidden])');assert.deepEqual(errors,[]);assert.deepEqual(external,[]);
 console.log(JSON.stringify({passed:true,inputs:2,currentShiftKg:7.5,previousShiftLateEntryKg:10,roomId:'RUANG-PRODUKSI-01',lateEntryChoice:true,reviewPeriodLocked:true,inKioskHistoryCorrection:true,lostResponseRetry:true,viewerDenied:true,viewports,tabletLandscapeOneScreen:true,errors,external}));
}finally{await browser.close();}

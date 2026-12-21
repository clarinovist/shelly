import puppeteer from '/Users/nugroho/.pi/agent/skills/browser-tools/node_modules/puppeteer-core/lib/puppeteer/puppeteer-core.js';
import assert from 'node:assert/strict';
const base=process.env.TEST_URL;
assert.equal(base,'http://localhost:8098','Disposable local server only');
const browser=await puppeteer.connect({browserURL:'http://127.0.0.1:9223'}),context=await browser.createBrowserContext(),page=await context.newPage();
const errors=[],external=[];
page.on('pageerror',e=>errors.push(e.message));
page.on('dialog',d=>d.accept());
await page.setRequestInterception(true);
page.on('request',r=>{if(new URL(r.url()).origin===base||r.url().startsWith('data:'))r.continue();else{external.push(r.url());r.abort();}});
async function click(selector){
 await page.$eval(selector,e=>e.scrollIntoView({block:'center'}));
 const box=await page.$eval(selector,e=>{const r=e.getBoundingClientRect(),x=r.x+r.width/2,y=r.y+r.height/2,h=document.elementFromPoint(x,y);return{x,y,height:r.height,hit:e===h||e.contains(h)};});
 assert.ok(box.hit&&box.height>=44,JSON.stringify({selector,...box}));
 if(page.viewport().hasTouch)await page.touchscreen.tap(box.x,box.y);else await page.mouse.click(box.x,box.y);
 await new Promise(r=>setTimeout(r,100));
}
async function set(id,value){await page.$eval('#'+id,(e,v)=>{e.value=v;e.dispatchEvent(new Event('input',{bubbles:true}));e.dispatchEvent(new Event('change',{bubbles:true}));},value);}
async function login(user){await page.type('#username',user);await page.type('#password',`isolated-${user}-password`);await click('#login-form button');await page.waitForSelector('#app-screen:not([hidden])');}
async function config(){return page.evaluate(async()=>(await fetch('/shelly/api/production/config')).json());}
async function save(){await click('#production-reporter-form [type="submit"]');await page.waitForFunction(()=>document.getElementById('production-reporter-feedback').textContent.includes('tersimpan'));}
try{
 await page.setViewport({width:390,height:900,isMobile:true,hasTouch:true});await page.goto(base+'/shelly/',{waitUntil:'networkidle0'});await login('admin');
 await click('[data-page="production"]');await click('[data-section-target="production:manage"]');await click('#production-settings > summary');
 assert.equal(await page.$eval('#production-reporter-worker',e=>e.value),'');
 assert.equal(await page.$eval('#production-reporter-worker',e=>e.labels[0].textContent),'Operator produksi tetap');
 await click('#production-reporter-editor > summary');
 await set('production-reporter-id','123456');await set('production-reporter-name','Reporter fixture');
 await click('#production-reporter-worker');await page.select('#production-reporter-worker','1');await save();
 assert.equal((await config()).reporters[0].operator_id,1);
 assert.ok(await page.$eval('#production-reporter-list',e=>e.textContent.includes('Budi fixture')));
 assert.equal(await page.$eval('#production-reporter-worker',e=>e.value),'','Save resets identity selection');
 await click('[data-reporter="123456"]');assert.equal(await page.$eval('#production-reporter-worker',e=>e.value),'1');
 await click('#production-reporter-reset');assert.equal(await page.$eval('#production-reporter-worker',e=>e.value),'');assert.equal(await page.$eval('#production-reporter-id',e=>e.value),'');
 await click('[data-reporter="123456"]');await page.focus('#production-reporter-worker');await page.keyboard.press('ArrowDown');await page.keyboard.press('Enter');
 assert.equal(await page.$eval('#production-reporter-worker',e=>e.value),'2','Keyboard selects another linked operator');await save();
 assert.equal((await config()).reporters[0].operator_id,2);
 // A master update must preserve the stored relation and show its blocked status.
 await click('#production-workers-panel > summary');await click('[data-worker="2"]');await click('#production-worker-form .check-label');await click('#production-worker-save');
 await page.waitForFunction(()=>document.getElementById('production-reporter-list').textContent.includes('Nonaktif / dihapus'));
 await click('[data-reporter="123456"]');assert.equal(await page.$eval('#production-reporter-worker',e=>e.value),'2');
 await set('production-reporter-name','Reporter renamed');await save();assert.equal((await config()).reporters[0].operator_id,2,'Unrelated edit preserves inactive identity');
 await click('[data-reporter="123456"]');await page.select('#production-reporter-worker','');await save();assert.equal((await config()).reporters[0].operator_id,null);
 await click('[data-reporter="123456"]');await page.select('#production-reporter-worker','1');await save();
 for(const width of [320,390,768,1440]){
  await page.setViewport({width,height:900,isMobile:width<768,hasTouch:width<768});
  await page.waitForSelector('#app-screen:not([hidden])');await click('[data-page="production"]');await click('[data-section-target="production:manage"]');
  if(!await page.$eval('#production-settings',e=>e.open))await click('#production-settings > summary');
  await page.waitForSelector('[data-reporter="123456"]');await click('[data-reporter="123456"]');
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false,`Overflow ${width}`);
  await click('#production-reporter-worker');assert.equal(await page.$eval('#production-reporter-worker',e=>e.value),'1');
  await page.keyboard.press('Escape');
  if(width===390){await page.$eval('#production-reporter-form',e=>e.scrollIntoView({block:'center'}));await page.screenshot({path:'private/telegram-identity-mobile.png'});}
 }
 await click('#logout');await page.waitForSelector('#login-screen:not([hidden])');await login('viewer');await click('[data-page="production"]');
 assert.equal(await page.$eval('#production-reporter-form',e=>e.checkVisibility()),false);
 assert.equal(await page.evaluate(async()=>(await fetch('/shelly/api/production/config')).status),403);
 assert.deepEqual(errors,[]);assert.deepEqual(external,[]);
 console.log(JSON.stringify({passed:true,widths:[320,390,768,1440],link:true,edit:true,reset:true,unlink:true,inactive:true,keyboard:true,viewer:true,errors}));
}catch(e){await page.screenshot({path:'private/telegram-identity-browser-failure.png',fullPage:true});throw e;}finally{await context.close();await browser.disconnect();}

import puppeteer from '/Users/nugroho/.pi/agent/skills/browser-tools/node_modules/puppeteer-core/lib/puppeteer/puppeteer-core.js';
import fs from 'node:fs';import assert from 'node:assert/strict';
const root=new URL('../',import.meta.url).pathname,base=process.env.TEST_URL||'http://localhost:8093',local=base==='http://localhost:8093';
const env=Object.fromEntries(fs.readFileSync(root+'.env','utf8').trim().split('\n').map(l=>{const i=l.indexOf('=');return [l.slice(0,i),l.slice(i+1)];}));
const b=await puppeteer.connect({browserURL:'http://127.0.0.1:9223'}),context=await b.createBrowserContext(),p=await context.newPage();const errors=[],mutations=[];
p.on('pageerror',e=>errors.push(e.message));p.on('request',r=>{if(!['GET','HEAD'].includes(r.method())&&!/\/api\/(login|logout)$/.test(new URL(r.url()).pathname))mutations.push(new URL(r.url()).pathname);});
async function login(user){await p.type('#username',user);await p.type('#password',env[user==='admin'?'ADMIN_PASSWORD':'VIEWER_PASSWORD']);await p.click('#login-form button');await p.waitForSelector('#app-screen:not([hidden])');}
async function settings(){await p.waitForSelector('#app-screen:not([hidden])');await p.click('[data-page="settings"]');await p.waitForFunction(()=>!document.getElementById('page-settings').hidden);}
try{
 await p.setViewport({width:375,height:812,isMobile:true,hasTouch:true});await p.goto(base+'/shelly/',{waitUntil:'networkidle0'});await login('admin');await settings();await p.waitForFunction(()=>document.getElementById('owners-list').textContent.includes('Doni'));
 const owners=await p.evaluate(async()=>await(await fetch('/shelly/api/owners')).json());const doni=owners.owners.find(o=>o.username==='donidarmono');assert.ok(doni);
 if(local){
  await p.click(`[data-owner-edit="${doni.id}"]`);await p.click('#owner-active');await p.click('#owner-save');await p.waitForFunction(()=>document.getElementById('owner-feedback').textContent.includes('nonaktif'));
  await p.click('#owner-active');await p.click('#owner-save');await p.waitForFunction(()=>document.getElementById('owner-feedback').textContent.includes('tersimpan'));
 }
 for(const width of [320,375,430,768,1440]){
  await p.setViewport({width,height:900,isMobile:width<768,hasTouch:width<768});await settings();await p.waitForSelector('#owners-panel:not([hidden])');
  assert.ok(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),`overflow ${width}`);
  await p.$eval('#owner-telegram-id',e=>e.scrollIntoView({block:'center'}));
  assert.ok(await p.$eval('#owner-telegram-id',e=>{const r=e.getBoundingClientRect();return document.elementFromPoint(r.x+r.width/2,r.y+r.height/2)===e;}));
  if(width===375){await p.$eval('#owners-panel',e=>e.scrollIntoView({block:'start'}));await p.screenshot({path:root+`private/owners-${local?'local':'live'}-375.png`});}
 }
 await p.evaluate(()=>window.scrollTo(0,0));await p.click('#logout');await p.waitForSelector('#login-screen:not([hidden])');await login('viewer');await settings();assert.equal(await p.$eval('#owners-panel',e=>e.hidden),true);
 await p.evaluate(()=>window.scrollTo(0,0));await p.click('#logout');assert.deepEqual(errors,[]);if(!local)assert.deepEqual(mutations,[]);
 console.log(JSON.stringify({base,passed:true,errors,mutations,doniStatus:doni.active&&doni.ready?'active':'pending/inactive'}));
}finally{await context.close();await b.disconnect();}

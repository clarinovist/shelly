import puppeteer from 'puppeteer-core';
import fs from 'node:fs';
import assert from 'node:assert/strict';
const root=new URL('../',import.meta.url).pathname;
const base=process.env.TEST_URL||'http://localhost:8093',local=['http://localhost:8093','http://localhost:8094'].includes(base);
const env=local ? {ADMIN_PASSWORD:process.env.TEST_ADMIN_PASSWORD,VIEWER_PASSWORD:process.env.TEST_VIEWER_PASSWORD}
 : Object.fromEntries(fs.readFileSync(root+'.env','utf8').trim().split('\n').map(l=>{const i=l.indexOf('=');return [l.slice(0,i),l.slice(i+1)];}));
const browser=await puppeteer.connect({browserURL:'http://127.0.0.1:9223'}),context=await browser.createBrowserContext(),page=await context.newPage();
const errors=[],mutations=[];page.on('pageerror',e=>errors.push(e.message));page.on('dialog',d=>local?d.accept():d.dismiss());
if(!local)await page.setRequestInterception(true);
page.on('request',r=>{
 const mutation=!['GET','HEAD'].includes(r.method())&&!/\/api\/(login|logout)$/.test(new URL(r.url()).pathname);
 if(mutation)mutations.push(new URL(r.url()).pathname);
 if(!local){if(mutation)r.abort();else r.continue();}
});
async function set(id,value){await page.$eval('#'+id,(e,v)=>{e.value=v;e.dispatchEvent(new Event('input',{bubbles:true}));e.dispatchEvent(new Event('change',{bubbles:true}));},value);}
// Produksi dibagi per bagian (laporan/riwayat/input/pengaturan); buka bagian elemen sebelum menyentuhnya.
async function showSection(selector){
 const section=await page.$eval(selector,e=>e.closest('[data-section-group="production"]')?.dataset.section);
 if(!section)return;
 const button=`.section-button[data-section-target="production:${section}"]`;
 if(await page.$eval(button,e=>e.getAttribute('aria-pressed')==='true'))return;
 await page.click(button);
 await page.waitForFunction(b=>document.querySelector(b).getAttribute('aria-pressed')==='true',{},button);
}
async function tapVisible(selector){
 await showSection(selector);
 await page.$eval(selector,e=>e.scrollIntoView({block:'center',inline:'center'}));
 const point=await page.$eval(selector,e=>{const r=e.getBoundingClientRect(),x=r.x+r.width/2,y=r.y+r.height/2,hit=document.elementFromPoint(x,y);return {x,y,hit:e===hit||e.contains(hit),w:r.width,h:r.height};});
 assert.ok(point.hit && point.w>=44 && point.h>=44,JSON.stringify({selector,...point}));
 await page.touchscreen.tap(point.x,point.y);
}
// Editor tambah/ubah (operator, pelapor, jadwal shift) tertutup sampai admin membukanya.
async function openEditor(id){if(!await page.$eval('#'+id,e=>e.open))await tapVisible('#'+id+' > summary');}
// Riwayat memuat ulang daftar setiap bagian dibuka; tunggu muatan selesai sebelum mengetuk Detail.
async function openHistoryDetail(action){
 const loaded=page.waitForResponse(r=>r.url().includes('/production/history?'));
 await page.click('.section-button[data-section-target="production:history"]');await loaded;
 await page.waitForFunction(()=>document.getElementById('production-history-list').getAttribute('aria-busy')==='false'&&document.querySelector('#production-history-list [data-history-detail]'));
 await tapVisible('#production-history-list [data-history-detail]');await page.waitForSelector('#production-detail-dialog[open] [data-history-'+action+']');
}
async function assertPhoneShiftCards(){
 const v=await page.evaluate(()=>{const region=document.getElementById('production-table-region'),row=document.querySelector('#production-table tr');const inView=label=>{const r=row?.querySelector(`td[data-label="${label}"]`)?.getBoundingClientRect();return !!r&&r.left>=0&&r.right<=innerWidth;};return {rows:document.querySelectorAll('#production-table tr').length,fits:region.scrollWidth<=region.clientWidth+1,values:['Produk jadi','kWh pabrik','Rp/kg listrik'].every(inView)};});
 assert.ok(v.rows>0&&v.fits&&v.values,'Kartu shift di ponsel: '+JSON.stringify(v));
}
async function nav(name){await page.waitForSelector('#app-screen:not([hidden])');await page.click(`[data-page="${name}"]`);await page.waitForFunction(n=>!document.getElementById('page-'+n).hidden,{},name);}
async function login(user){await page.type('#username',user);await page.type('#password',env[user==='admin'?'ADMIN_PASSWORD':'VIEWER_PASSWORD']);await page.click('#login-form button');await page.waitForSelector('#app-screen:not([hidden])');}
try{
 await page.setViewport({width:375,height:812,isMobile:true,hasTouch:true});await page.goto(base+'/shelly/',{waitUntil:'networkidle0'});await login('admin');await nav('production');
 await page.waitForFunction(()=>document.querySelector('#production-table').children.length>0);
 const day=await page.evaluate(()=>new Intl.DateTimeFormat('en-CA',{timeZone:'Asia/Jakarta',year:'numeric',month:'2-digit',day:'2-digit'}).format(new Date(Date.now()-86400000)));
 // Center before hit-tested tap: at some warning/content heights the fixed
 // mobile navigation can cover Puppeteer's minimally scrolled click target.
 await set('production-day',day);await tapVisible('#production-filter button');
 await page.waitForFunction(()=>document.getElementById('production-report-title').textContent.startsWith('Produksi per shift'));
 assert.equal(await page.$('#production-view'),null);
 assert.equal(await page.$eval('#production-settings',e=>e.open),false);
 assert.equal(await page.$eval('#production-audit-panel',e=>e.open),false);
 assert.equal(await page.$eval('#production-entry-day',e=>e.value),day);
 // Formulir input kini bagian sendiri ("Input & koreksi"), bukan panel lipat di atas tabel:
 // tersembunyi saat laporan dibuka dan dapat dibuka lewat keyboard.
 assert.equal(await page.$eval('#production-entry-panel',e=>e.checkVisibility()),false);
 assert.ok(await page.$eval('#production-table-region',e=>e.checkVisibility()));
 await page.focus('.section-button[data-section-target="production:entry"]');await page.keyboard.press('Enter');
 await page.waitForFunction(()=>document.getElementById('production-entry-panel').checkVisibility());
 assert.equal(await page.$eval('#production-table-region',e=>e.checkVisibility()),false);
 if(local){
  assert.equal(await page.$eval('#production-entry-operator',e=>e.value),'');
  assert.ok(await page.$eval('#production-worker-hint',e=>e.textContent.includes('Belum ada operator aktif')));
  await tapVisible('#production-workers-panel > summary');
  await openEditor('production-worker-editor');await page.type('#production-worker-name','Budi'); await tapVisible('#production-worker-save');
  await page.waitForFunction(()=>document.getElementById('production-worker-list').textContent.includes('Budi'));
  assert.equal(await page.$eval('#production-worker-id',e=>e.value),'');
  const budi=await page.$eval('#production-entry-operator',e=>[...e.options].find(o=>o.textContent==='Budi').value);
  assert.equal(await page.$eval('#production-entry-operator',e=>e.value),'','Never auto-select a worker');
  await openEditor('production-worker-editor');await page.type('#production-worker-name','Sari'); await tapVisible('#production-worker-save');
  await page.waitForFunction(()=>document.getElementById('production-worker-list').textContent.includes('Sari'));
  assert.ok(await page.$eval('#production-reporter-list',e=>e.textContent.includes('Belum ada akun pelapor')));
  await tapVisible('#production-workers-panel > summary');
  await tapVisible('#production-shift-settings > summary');await openEditor('production-shift-editor');
  await set('production-shift-day',day);await set('production-shift-time','07:00');await tapVisible('#production-shift-save');
  await page.waitForFunction(()=>document.getElementById('production-shift-feedback').textContent.includes('Jadwal tersimpan'));
  await tapVisible('#production-shift-settings > summary');
  const initial=await page.evaluate(async(day)=>{const d=await(await fetch('/shelly/api/production/report?day='+day+'&view=shift')).json();return d.rows.find(r=>r.shift_number===1);},day);
  await tapVisible(`#production-table [data-production-edit="${initial.start}"]`);
  assert.equal(await page.$eval('#production-entry-hour',e=>e.value),'shift:'+initial.start);
  assert.equal(await page.evaluate(()=>document.activeElement.id),'production-entry-operator');
  await page.select('#production-entry-operator',budi);
  // Konteks formulir kini ringkas (status laporan + kualitas energi); periode ada di pilihan shift, kWh pabrik di data laporan.
  assert.ok(await page.$eval('#production-entry-hour',e=>e.selectedOptions[0].textContent.includes('07.00')));
  assert.ok(await page.$eval('#production-entry-context',e=>e.textContent.includes('Belum dilaporkan')&&e.textContent.includes('Energi lengkap')));
  assert.equal(initial.kwh,24);
  await set('production-entry-kg','1000');await tapVisible('#production-save');
  await page.waitForFunction(()=>document.getElementById('production-entry-feedback').textContent.includes('tersimpan'));
  await page.waitForFunction(()=>document.getElementById('production-count').textContent.includes('1 shift'));
  const record=await page.evaluate(async(day)=>{const d=await(await fetch('/shelly/api/production/report?day='+day+'&view=shift')).json();return d.rows.find(r=>r.shift_number===1);},day);
  assert.equal(record.kg,1000);assert.equal(record.rp_per_kg,36);assert.equal(record.kwh_per_kg,.024);
  assert.equal(record.operator_name,'Budi');assert.equal(record.reported_by,'web:admin');
  assert.ok(await page.$eval('#production-table',e=>e.textContent.includes('Budi')&&e.querySelector('[title="web:admin"]')?.textContent.includes('Website · admin')));
  assert.equal(await page.$eval('#production-entry-hour',e=>e.value),'shift:'+record.start);
  assert.ok(await page.$eval('#production-entry-context',e=>e.textContent.includes('1.000,000 kg')));
  // Koreksi kini dibuka dari Riwayat laporan → Detail; baris laporan shift hanya menyediakan "Tambah input".
  await openHistoryDetail('edit');
  await tapVisible('#production-detail-actions [data-history-edit]');
  assert.ok(await page.$eval('#production-entry-panel',e=>e.checkVisibility()));
  // Periode laporan kini boleh dikoreksi (nilai dan periode lama tetap di audit), jadi tanggal/shift tidak lagi terkunci.
  assert.equal(await page.$eval('#production-entry-day',e=>e.disabled),false);
  assert.equal(await page.$eval('#production-entry-hour',e=>e.disabled),false);
  assert.ok(await page.$eval('#production-reason',e=>e.required));
  assert.equal(await page.$eval('#production-entry-operator',e=>e.value),budi);
  const sari=await page.$eval('#production-entry-operator',e=>[...e.options].find(o=>o.textContent==='Sari').value);
  await page.select('#production-entry-operator',sari);
  await set('production-entry-kg','800');await set('production-reason','Koreksi timbangan dan operator');await tapVisible('#production-save');
  await page.waitForFunction(()=>document.getElementById('production-entry-feedback').textContent.includes('tersimpan'));
  // Audit juga dari dialog detail Riwayat.
  await openHistoryDetail('audit');
  await tapVisible('#production-detail-actions [data-history-audit]');await page.waitForFunction(()=>document.getElementById('production-detail-versions').textContent.includes('Versi 2'));
  assert.ok(await page.$eval('#production-detail-versions',e=>e.textContent.includes('Budi → Sari')));
  assert.ok(await page.$eval('#production-detail-content',e=>e.textContent.includes('07.00')));
  await tapVisible('#production-detail-close');
  await set('production-entry-day','2026-01-01');
  await page.waitForFunction(()=>document.getElementById('production-entry-context').textContent.includes('Belum ada jadwal'));
  await set('production-entry-day',day);
  await page.waitForFunction(()=>document.getElementById('production-entry-hour').options.length===3);
  await page.select('#production-entry-hour','shift:'+record.start);
  await page.waitForFunction(()=>document.getElementById('production-entry-context').textContent.includes('800,000 kg'));
  await tapVisible('#production-settings > summary');await openEditor('production-reporter-editor');
  await set('production-reporter-id','123456789');await set('production-reporter-name','Pelapor Uji');await tapVisible('#production-reporter-form button');await page.waitForFunction(()=>document.getElementById('production-reporter-list').textContent.includes('Pelapor Uji'));
  assert.equal(await page.$$eval('#production-worker-list [data-worker]',els=>els.length),2);
  await tapVisible('#production-workers-panel > summary');
  await tapVisible(`#production-worker-list [data-worker="${budi}"]`);
  await set('production-worker-name','Budi Purnama');
  await page.click('#production-worker-active');await tapVisible('#production-worker-save');
  await page.waitForFunction(()=>document.getElementById('production-worker-list').textContent.includes('Budi Purnama'));
  assert.equal(await page.$eval('#production-worker-id',e=>e.value),'','Update resets hidden ID');
  assert.equal(await page.$eval('#production-entry-operator',(e,id)=>[...e.options].some(o=>o.value===id),budi),false);
  await tapVisible('#production-workers-panel > summary');
 }
 if(await page.$eval('#production-settings',e=>e.open))await tapVisible('#production-settings > summary');
 const csv=await page.evaluate(async()=>await(await fetch(document.getElementById('production-export').href)).text());assert.ok(csv.includes('Rp_per_kg'));
  // UX Plan B1: shift table is cards at <=767px; contract: no horizontal overflow, kg/kWh/Rp-kg inside the viewport.
  await page.$eval('#production-table-region',e=>{e.scrollTop=0;e.scrollLeft=0;e.scrollIntoView({block:'center'});});
  await assertPhoneShiftCards();
 await set('production-entry-kg','12,5');
 await page.evaluate(()=>window.productionPage.refresh());
 assert.equal(await page.$eval('#production-entry-kg',e=>e.value),'12,5','Refresh preserves draft');
 await set('production-entry-kg','');
 await page.setViewport({width:375,height:420,isMobile:true,hasTouch:true});
 await tapVisible('#production-entry-kg');await tapVisible('#production-save');
 assert.ok(await page.$eval('#production-entry-kg',e=>e.validity.valueMissing));
 for(const width of [320,360,375,430,768,1024,1440]){
  await page.setViewport({width,height:900,isMobile:width<768,hasTouch:width<768});await nav('production');await page.waitForFunction(()=>document.querySelector('#production-table').children.length>0);
  if(!await page.$eval('#production-workers-panel',e=>e.open))await tapVisible('#production-workers-panel > summary');
  if(!await page.$eval('#production-settings',e=>e.open))await tapVisible('#production-settings > summary');
  const overflow=await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth);assert.equal(overflow,false,`Overflow ${width}`);
  const table=await page.$eval('#production-table-region',e=>({height:e.clientHeight,total:e.scrollHeight}));
  assert.ok(table.height<=480&&table.total>=table.height,JSON.stringify({width,...table}));
  await page.$eval('#production-table-region',e=>{e.scrollIntoView({block:'center'});e.scrollTop=300;});
  if(width<768)await assertPhoneShiftCards();else assert.ok(await page.$eval('#production-table-region',e=>Math.abs(e.querySelector('thead th').getBoundingClientRect().top-e.getBoundingClientRect().top)<2));
  await page.evaluate(()=>window.scrollTo(0,document.documentElement.scrollHeight));
  if(width<768){const info=await page.$eval('[data-page="production"]',e=>{const r=e.getBoundingClientRect(),hit=document.elementFromPoint(r.x+r.width/2,r.y+r.height/2);return {w:r.width,h:r.height,hit:e===hit||e.contains(hit)};});assert.ok(info.w>=44&&info.h>=44&&info.hit,JSON.stringify(info));}
  if(width===1440)await page.screenshot({path:root+`private/production-layout-${local?'local':'live'}-desktop.png`,fullPage:true});
 }
 await page.setViewport({width:375,height:812,isMobile:true,hasTouch:true});await nav('production');await page.waitForFunction(()=>document.querySelector('#production-table').children.length>0);
 await page.$eval('#production-entry-panel',e=>e.scrollIntoView({block:'start'}));
 await page.screenshot({path:root+`private/production-layout-${local?'local':'live'}-mobile.png`,fullPage:true});
 if(!await page.$eval('#production-settings',e=>e.open))await tapVisible('#production-settings > summary');
 await page.$eval('#production-config-form',e=>e.scrollIntoView({block:'center'}));await page.screenshot({path:root+`private/production-${local?'local':'live'}-config.png`});
 await page.evaluate(()=>window.scrollTo(0,0));await page.click('#logout');await page.waitForSelector('#login-screen:not([hidden])');await login('viewer');await nav('production');assert.equal(await page.$eval('#production-admin',e=>e.hidden),true);
 await page.waitForFunction(()=>document.querySelector('#production-table').children.length>0);
 assert.equal(await page.$$eval('[data-production-admin]',els=>els.every(e=>e.hidden)),true);
 assert.equal(await page.$$eval('[data-production-edit],[data-production-audit]',els=>els.length),0);
 await page.evaluate(()=>window.scrollTo(0,0));await page.click('#logout');assert.deepEqual(errors,[]);if(!local)assert.deepEqual(mutations,[]);
 console.log(JSON.stringify({base,passed:true,errors,mutations}));
}finally{await context.close();await browser.disconnect();}

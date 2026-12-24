import puppeteer from 'puppeteer-core';
import assert from 'node:assert/strict';

const base=process.env.TEST_URL;assert.equal(base,'http://localhost:8123');
const SHOTS=process.env.SHOTS_DIR||(await import('node:os')).tmpdir()+'/';
const MOBILE={width:375,height:812,isMobile:true,hasTouch:true};
const VIEWPORTS=[[320,700,true],[375,812,true],[768,1000,false],[1024,768,false]];
const XSS='<img src=x onerror="window.__xss=1">';
const browser=await puppeteer.launch({executablePath:(process.env.CHROME_PATH || '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'),headless:true});
const page=await browser.newPage(),errors=[],external=[],httpNoise=[];let lose=null,override=null,hold=null;
page.on('pageerror',error=>errors.push(error.message));
page.on('console',message=>{
 if(message.type()!=='error')return;
 const expected=/status of (401|409|422)|net::ERR_FAILED|net::ERR_INTERNET_DISCONNECTED/.test(message.text())&&message.location().url?.includes('/shelly/api/gudang/');
 (expected?httpNoise:errors).push(message.text());
});
await page.setRequestInterception(true);
page.on('request',async request=>{
 const url=new URL(request.url());
 if(url.origin!==base&&!request.url().startsWith('data:')){external.push(request.url());return request.abort();}
 if(lose&&request.method()==='POST'&&url.pathname.endsWith('/gudang/'+lose)){
  lose=null;const saved=await fetch(request.url(),{method:'POST',headers:request.headers(),body:request.postData()});assert.equal(saved.status,200);return request.abort('failed');
 }
 if(hold&&request.method()==='POST'&&url.pathname.endsWith('/gudang/'+hold.kind)){const{gate}=hold;hold=null;await gate;return request.continue();}
 if(override&&request.method()==='GET'&&url.pathname.endsWith('/gudang/state')){
  const real=await (await fetch(request.url(),{headers:request.headers()})).json();
  return request.respond({status:200,contentType:'application/json',body:JSON.stringify({...real,...override})});
 }
 return request.continue();
});
const pause=(ms=100)=>new Promise(resolve=>setTimeout(resolve,ms));
const text=selector=>page.$eval(selector,node=>node.textContent);
const shown=selector=>page.$eval(selector,node=>!node.hidden&&node.getClientRects().length>0);
async function click(selector){await page.waitForSelector(selector,{visible:true});await page.$eval(selector,node=>node.scrollIntoView({block:'center'}));await pause();const point=await page.$eval(selector,node=>{const r=node.getBoundingClientRect(),x=r.x+r.width/2,y=r.y+r.height/2;return{x,y,hit:node.contains(document.elementFromPoint(x,y)),h:r.height};});assert.ok(point.hit,selector+' obstructed');assert.ok(point.h>=44,selector+' touch target too short: '+point.h);if(page.viewport().hasTouch)await page.touchscreen.tap(point.x,point.y);else await page.mouse.click(point.x,point.y);await pause();}
async function set(selector,value){await page.$eval(selector,(node,next)=>{node.value=next;node.dispatchEvent(new Event('input',{bubbles:true}));node.dispatchEvent(new Event('change',{bubbles:true}));},value);}
const waitText=(selector,fragment,timeout=8000)=>page.waitForFunction((s,f)=>document.querySelector(s)?.textContent.includes(f),{timeout},selector,fragment);
const waitShown=selector=>page.waitForSelector(selector,{visible:true,timeout:8000});
const call=(method,path,body)=>page.evaluate(async(method,path,body)=>{const me=await (await fetch('/shelly/api/gudang/me')).json();const r=await fetch('/shelly/api/gudang/'+path,{method,headers:{'Content-Type':'application/json','X-CSRF-Token':me.csrf},body:body?JSON.stringify(body):undefined});return{status:r.status,body:await r.json()};},method,path,body);
const articles=async()=>Object.fromEntries((await call('GET','state')).body.articles.map(row=>[row.code,row]));
const balances=async()=>Object.fromEntries(Object.entries(await articles()).map(([code,row])=>[code,row.balance]));
const history=async kind=>(await call('GET','history?limit=100'+(kind?'&kind='+kind:''))).body;
const hex=()=>Array.from({length:32},()=>Math.floor(Math.random()*16).toString(16)).join('');
async function session(loginPath,username,password){
 const response=await fetch(base+loginPath,{method:'POST',headers:{'Content-Type':'application/json',Origin:base},body:JSON.stringify({username,password})});assert.equal(response.status,200);
 return{cookie:response.headers.getSetCookie().map(row=>row.split(';')[0]).join('; '),csrf:(await response.json()).csrf};
}
const remote=(who,path,body)=>fetch(base+path,{method:'POST',headers:{'Content-Type':'application/json',Origin:base,Cookie:who.cookie,'X-CSRF-Token':who.csrf},body:JSON.stringify(body)});
const nav=async name=>click('[data-nav="'+name+'"]');
const choose=async(selector,value)=>{await set(selector,String(value));};
async function audit(){return page.evaluate(()=>{const bad=[];for(const node of document.querySelectorAll('button,input,select,textarea,a')){if(node.classList.contains('skip-link')||node.type==='hidden'||node.closest('[hidden]'))continue;const r=node.getBoundingClientRect();if(!r.width||!r.height||getComputedStyle(node).visibility==='hidden')continue;if(r.height<43.5||r.left<-1||r.right>innerWidth+1)bad.push((node.id||node.className||node.tagName)+':'+Math.round(r.height)+'@'+Math.round(r.left)+'-'+Math.round(r.right));}
for(const node of document.querySelectorAll('.nav-inner button')){const label=node.querySelector('span'),r=label.getBoundingClientRect(),b=node.getBoundingClientRect();if(!b.width)continue;if(r.left<b.left-.5||r.right>b.right+.5||label.scrollWidth>label.clientWidth+1||r.height>20)bad.push('nav '+label.textContent+':'+Math.round(r.width)+'/'+Math.round(b.width));}return{overflow:document.documentElement.scrollWidth>innerWidth,bad,width:innerWidth};});}
async function expectClean(label){const report=await audit();assert.equal(report.overflow,false,label+' horizontal overflow');assert.deepEqual(report.bad,[],label+' controls: '+JSON.stringify(report.bad));}

const summary={};
// Simpanan ditahan di jaringan agar pengguna sempat pindah layar di tengahnya.
function holdSave(kind){let release;hold={kind,gate:new Promise(resolve=>{release=resolve;})};return release;}
const marker=form=>page.evaluate(key=>localStorage.getItem(key),'gudang-pending-'+form);
async function shipReview(article,quantity){
 await nav('ship');if(await shown('#ship-done'))await click('#ship-again');
 await choose('#ship-article-0',article);await set('#ship-qty-0',quantity);await click('#ship-review');await waitShown('#ship-review-panel');
}
// Item 14: pintasan dari layar Stok tidak boleh mengosongkan form yang sedang menyimpan.
async function shortcutDuringSave(ids){
 let before=(await history('shipment')).total;
 await shipReview(ids['FIN-A'],'0,25');let release=holdSave('shipments');await click('#ship-save');await waitText('#ship-save','Menyimpan');
 await nav('stock');await click('.stock-row[data-article="'+ids['FIN-A']+'"]');await click('#movement-ship');
 assert.ok(await shown('#ship-review-panel'),'kirim form was reset while saving');assert.equal(await text('#ship-save'),'Menyimpan…');
 release();await waitShown('#ship-done');await shipReview(ids['FIN-A'],'0,5');await click('#ship-save');await waitShown('#ship-done');
 assert.equal((await history('shipment')).total,before+2,'the second shipment must not reuse the first key');
 before=(await history('adjustment')).total;
 await nav('adjust');if(await shown('#adjust-done'))await click('#adjust-again');
 await choose('#adjust-article',ids['RAW-1']);await set('#adjust-counted','21');await set('#adjust-reason','Uji simpan tertunda');await click('#adjust-review');await waitShown('#adjust-review-panel');
 release=holdSave('adjustments');await click('#adjust-save');await waitText('#adjust-save','Menyimpan');
 await nav('stock');await click('.stock-row[data-article="'+ids['RAW-1']+'"]');await click('#movement-adjust');
 assert.ok(await shown('#adjust-review-panel'),'adjust form was reset while saving');
 release();await waitShown('#adjust-done');assert.equal((await history('adjustment')).total,before+1);
}
// Item 15: penanda simpanan belum terkonfirmasi bertahan saat muat ulang dan sesi habis.
async function pendingMarkerSurvives(ids){
 await shipReview(ids['FIN-A'],'0,1');await click('#ship-save');await waitShown('#ship-done');assert.equal(await marker('ship'),null,'success clears the marker');
 await shipReview(ids['FIN-A'],'0,1');lose='shipments';await click('#ship-save');await waitText('#ship-save-error','Periksa Riwayat');
 assert.match(await marker('ship'),/^\d+$/,'marker holds only a timestamp');
 await page.reload({waitUntil:'networkidle0'});await waitShown('#app');await nav('ship');await waitShown('#ship-pending');
 assert.ok((await text('#ship-pending')).includes('belum terkonfirmasi')&&(await text('#ship-pending')).includes('Riwayat'));
 assert.ok(!(await shown('#receive-pending'))&&!(await shown('#adjust-pending')));
 await click('#ship-pending-dismiss');assert.ok(!(await shown('#ship-pending')));assert.equal(await marker('ship'),null);
 await shipReview(ids['FIN-A'],'0,1');lose='shipments';await click('#ship-save');await waitText('#ship-save-error','Periksa Riwayat');
 await page.deleteCookie(...await page.cookies(base+'/shelly/api/gudang/me'));await click('#ship-save');await waitShown('#login-view');
 assert.match(await marker('ship'),/^\d+$/,'a 401 on retry says nothing about the first attempt');
 await set('#login-username','admin-gudang');await set('#login-password','isolated-gudang-password');await click('#login-form button[type="submit"]');
 await waitShown('#app');await nav('ship');await waitShown('#ship-pending');await click('#ship-pending-dismiss');
 await shipReview(ids['FIN-B'],'1');assert.equal((await call('POST','shipments',{request_key:'gudang:'+hex(),lines:[{article_id:ids['FIN-B'],quantity:'1'}]})).status,200);
 await click('#ship-save');await page.waitForFunction(()=>document.getElementById('ship-save-error').textContent.length>0);
 assert.equal(await marker('ship'),null,'a definite rejection clears the marker');await click('#ship-back');
}
try{
 // 1. Login: akun lain ditolak, admin-gudang masuk.
 await page.setViewport(MOBILE);await page.goto(base+'/shelly/gudang/',{waitUntil:'networkidle0'});
 assert.ok(await shown('#login-view'));assert.ok(!(await shown('#app')));
 for(const [width,height,touch] of VIEWPORTS){await page.setViewport({width,height,isMobile:touch,hasTouch:touch});await expectClean('login '+width);}
 await page.setViewport(MOBILE);
 await set('#login-username','admin');await set('#login-password','isolated-admin-password');await click('#login-form button[type="submit"]');
 await page.waitForFunction(()=>document.getElementById('login-error').textContent.length>0);
 assert.ok(!(await shown('#app')));assert.equal((await call('GET','me')).status,401);
 await set('#login-username','admin-gudang');await set('#login-password','isolated-gudang-password');await click('#login-form button[type="submit"]');
 await waitShown('#app');assert.equal(await text('#network-label'),'Online');
 assert.equal(await page.$$eval('[data-nav]',nodes=>nodes.length),5);assert.deepEqual(await page.$$eval('[data-nav] span',nodes=>nodes.map(node=>node.textContent)),['Stok','Masuk','Kirim','Sesuaikan','Riwayat']);assert.equal(await page.$eval('[data-nav="stock"]',node=>node.getAttribute('aria-current')),'page');
 summary.login={adminRejected:true,gudangAccepted:true};

 // 2. Daftar stok, pencarian, escape.
 const ids=Object.fromEntries(Object.entries(await articles()).map(([code,row])=>[code,row.id]));
 assert.equal(await page.$$eval('.stock-row',nodes=>nodes.length),6);
 assert.deepEqual(await page.$$eval('.stock-group h2',nodes=>nodes.map(node=>node.textContent)),['Barang Jadi · 4','Bahan Baku · 1','Afal · 1']);
 assert.ok((await text('.stock-row[data-article="'+ids['FIN-C']+'"]')).includes('Belum disiapkan'));
 assert.ok((await text('.stock-row[data-article="'+ids['FIN-A']+'"]')).includes('20 kg'));
 assert.equal(await page.$$eval('#stock-list b',nodes=>nodes.length),0);assert.ok((await text('#stock-list')).includes('Pelet <b>X</b> "Q"'));
 await set('#stock-search','pelet b');assert.equal(await page.$$eval('.stock-row',nodes=>nodes.length),1);
 await set('#stock-search','RAW');assert.equal(await page.$$eval('.stock-row',nodes=>nodes.length),1);
 await set('#stock-search','tidak-ada');assert.equal(await page.$$eval('.stock-row',nodes=>nodes.length),0);assert.ok((await text('#stock-summary')).includes('Tidak ada barang'));
 await set('#stock-search','');assert.equal(await page.$$eval('.stock-row',nodes=>nodes.length),6);
 summary.stock={rows:6,search:true,escaped:true};

 // 3. Mutasi barang dan pintasan.
 await click('.stock-row[data-article="'+ids['RAW-1']+'"]');await waitShown('#view-movements');
 assert.ok(!(await shown('#movement-ship')));assert.ok(await shown('#movement-receive'));assert.ok(await shown('#movement-adjust'));await waitText('#movement-feedback','Belum ada mutasi');await click('#movement-back');
 await click('.stock-row[data-article="'+ids['FIN-C']+'"]');await waitShown('#view-movements');assert.ok(!(await shown('#movement-ship')));assert.ok(!(await shown('#movement-receive')));assert.ok(!(await shown('#movement-adjust')));await click('#movement-back');
 await click('.stock-row[data-article="'+ids['FIN-A']+'"]');await waitShown('#movement-ship');assert.ok(!(await shown('#movement-receive')));assert.equal(await text('#movement-title'),'Pelet A');assert.equal(await text('#movement-balance'),'20 kg');

 // 4. Kiriman 12,5 kg: cegah melebihi stok di klien lalu simpan.
 await click('#movement-ship');await waitShown('#ship-form');assert.equal(await page.$eval('#ship-article-0',node=>node.value),String(ids['FIN-A']));
 await set('#ship-qty-0','25');assert.ok(await page.$eval('#ship-lines .hint',node=>node.classList.contains('over')));
 await click('#ship-review');await waitText('#ship-error','melebihi stok');assert.ok(!(await shown('#ship-review-panel')));
 await set('#ship-qty-0','12,5');assert.ok(await page.$eval('#ship-lines .hint',node=>!node.classList.contains('over')));
 await click('#ship-review');await waitShown('#ship-review-panel');
 const review=await text('#ship-review-list');assert.ok(review.includes('12,5 kg')&&review.includes('sisa 7,5'));assert.ok((await text('#ship-review-panel')).includes('Stok langsung berkurang setelah disimpan'));
 await click('#ship-save');await waitShown('#ship-done');const firstTitle=await text('#ship-done-title');assert.match(firstTitle,/^Kiriman #\d+ tersimpan$/);assert.ok((await text('#ship-done-list')).includes('sisa stok 7,5 kg'));
 const firstId=Number(firstTitle.match(/#(\d+)/)[1]);assert.equal((await balances())['FIN-A'],'7.5');
 summary.shipment={firstDocument:firstId,balanceAfter:'7.5'};

 // 5. Kiriman melebihi stok ditolak server tanpa mengubah saldo; kunci terbuka lagi (409).
 const before=await balances();
 const direct=await call('POST','shipments',{request_key:'gudang:'+hex(),lines:[{article_id:ids['FIN-A'],quantity:'100'}]});
 assert.equal(direct.status,409);assert.deepEqual(await balances(),before);
 await click('#ship-again');await choose('#ship-article-0',ids['FIN-B']);await set('#ship-qty-0','4');await click('#ship-review');await waitShown('#ship-review-panel');
 assert.equal((await call('POST','shipments',{request_key:'gudang:'+hex(),lines:[{article_id:ids['FIN-B'],quantity:'3'}]})).status,200);
 await click('#ship-save');await page.waitForFunction(()=>document.getElementById('ship-save-error').textContent.length>0);
 assert.ok(!(await text('#ship-save-error')).includes('Periksa Riwayat'));assert.equal(await text('#ship-save'),'Simpan kiriman');assert.ok(await page.$eval('#ship-save',node=>!node.disabled));assert.equal((await balances())['FIN-B'],'2');
 await click('#ship-back');await waitShown('#ship-form');assert.ok(await page.$eval('#ship-lines .hint',node=>node.classList.contains('over')));
 await set('#ship-qty-0','1');await click('#ship-review');await waitShown('#ship-review-panel');await click('#ship-save');await waitShown('#ship-done');assert.equal((await balances())['FIN-B'],'1');
 summary.rejected={overStockHttp:409,balanceUnchanged:true,unlockedAfter409:true};

 // 6. Beberapa baris, pelanggan berisi HTML ter-escape.
 await click('#ship-again');await choose('#ship-article-0',ids['FIN-A']);await set('#ship-qty-0','2');await click('#ship-add');
 assert.equal(await page.$$eval('#ship-article-1 option',(nodes,id)=>nodes.some(node=>node.value===id),String(ids['FIN-A'])),false);
 await choose('#ship-article-1',ids['FIN-X']);await set('#ship-qty-1','1,25');await set('#ship-customer',XSS);await set('#ship-notes','Catatan uji');
 await click('#ship-review');await waitShown('#ship-review-panel');assert.equal(await page.$$eval('#ship-review-list img',nodes=>nodes.length),0);assert.ok((await text('#ship-review-list')).includes(XSS));
 await click('#ship-save');await waitShown('#ship-done');assert.equal((await page.evaluate(()=>window.__xss)),undefined);
 let now=await balances();assert.equal(now['FIN-A'],'5.5');assert.equal(now['FIN-X'],'7.75');

 // 7. Respons hilang: coba lagi tidak membuat dokumen ganda (kiriman).
 const shipmentsBefore=(await history('shipment')).total;
 await click('#ship-again');await choose('#ship-article-0',ids['FIN-A']);await set('#ship-qty-0','1');await click('#ship-review');await waitShown('#ship-review-panel');
 lose='shipments';await click('#ship-save');await waitText('#ship-save-error','Periksa Riwayat');
 assert.equal(await text('#ship-save'),'Coba simpan kembali');assert.ok(await page.$eval('#ship-back',node=>node.disabled));assert.ok(await shown('#ship-uncertain'));assert.equal(await text('#ship-review-list').then(value=>value.includes('1 kg')),true);
 await click('#ship-save');await waitShown('#ship-done');
 assert.equal((await history('shipment')).total,shipmentsBefore+1);assert.equal((await balances())['FIN-A'],'4.5');
 summary.lostResponse={shipmentDuplicates:0};

 // 8. Penyesuaian naik dan turun dengan alasan; tanpa alasan ditolak.
 await nav('adjust');await waitShown('#adjust-form');await choose('#adjust-article',ids['RAW-1']);assert.equal(await text('#adjust-recorded'),'8 kg');
 await set('#adjust-counted','8');assert.ok((await text('#adjust-delta')).includes('Tidak ada selisih'));await click('#adjust-review');await waitText('#adjust-error','Tidak ada selisih');
 await set('#adjust-counted','10');assert.ok((await text('#adjust-delta')).includes('+2 kg'));assert.ok(await page.$eval('#adjust-delta',node=>node.classList.contains('up')));
 await click('#adjust-review');await waitText('#adjust-error','Alasan');await set('#adjust-reason','abc');await click('#adjust-review');await waitText('#adjust-error','minimal 5');assert.ok(!(await shown('#adjust-review-panel')));
 const adjustmentsBefore=(await history('adjustment')).total;
 assert.equal((await call('POST','adjustments',{request_key:'gudang:'+hex(),article_id:ids['RAW-1'],expected_version:(await articles())['RAW-1'].version,expected_balance:'8',counted:'10',reason:''})).status,422);
 assert.equal((await history('adjustment')).total,adjustmentsBefore);assert.equal((await balances())['RAW-1'],'8');
 await set('#adjust-reason','Stok opname mingguan, karung rusak');await click('#adjust-review');await waitShown('#adjust-review-panel');
 assert.ok((await text('#adjust-review-panel')).includes('Tercatat sebagai mutasi baru, riwayat lama tidak diubah'));
 await click('#adjust-save');await waitShown('#adjust-done');assert.ok((await text('#adjust-done-list')).includes('10 kg'));assert.equal((await balances())['RAW-1'],'10');
 await click('#adjust-again');await choose('#adjust-article',ids['RAW-1']);await set('#adjust-counted','6,5');assert.ok((await text('#adjust-delta')).includes('−3,5 kg'));assert.ok(await page.$eval('#adjust-delta',node=>node.classList.contains('down')));
 await set('#adjust-reason','Bahan tumpah saat dipindah');await click('#adjust-review');await waitShown('#adjust-review-panel');await click('#adjust-save');await waitShown('#adjust-done');assert.equal((await balances())['RAW-1'],'6.5');
 summary.adjustment={up:'8->10',down:'10->6.5',withoutReasonRejected:true};

 // 9. Respons hilang pada penyesuaian.
 const countBefore=(await history('adjustment')).total;
 await click('#adjust-again');await choose('#adjust-article',ids['AFL-1']);await set('#adjust-counted','4');await set('#adjust-reason','Hitung ulang afal gudang');await click('#adjust-review');await waitShown('#adjust-review-panel');
 lose='adjustments';await click('#adjust-save');await waitText('#adjust-save-error','Periksa Riwayat');assert.equal(await text('#adjust-save'),'Coba simpan kembali');
 await click('#adjust-save');await waitShown('#adjust-done');assert.equal((await history('adjustment')).total,countBefore+1);assert.equal((await balances())['AFL-1'],'4');
 summary.lostResponse.adjustmentDuplicates=0;

 // 9b. Barang masuk: pintasan dari detail bahan baku, saldo tepat, escape, respons hilang tanpa dokumen ganda.
 await nav('stock');await click('.stock-row[data-article="'+ids['RAW-1']+'"]');await waitShown('#movement-receive');await click('#movement-receive');await waitShown('#receive-form');
 assert.equal(await page.$eval('#receive-article-0',node=>node.value),String(ids['RAW-1']));
 assert.deepEqual(await page.$$eval('#receive-article-0 option',nodes=>nodes.map(node=>node.value)),['',String(ids['RAW-1'])]);assert.ok(await page.$eval('#receive-add',node=>node.disabled));
 await set('#receive-qty-0','0');await click('#receive-review');await waitText('#receive-error','lebih dari 0');assert.ok(!(await shown('#receive-review-panel')));
 await set('#receive-qty-0','12,5');assert.ok((await text('#receive-lines .hint')).includes('menjadi 19 kg'));assert.ok(await page.$eval('#receive-lines .hint',node=>!node.classList.contains('over')));
 await set('#receive-reference',XSS);await set('#receive-notes','Truk pagi');await click('#receive-review');await waitShown('#receive-review-panel');
 const receiveReview=await text('#receive-review-list');assert.ok(receiveReview.includes('12,5 kg')&&receiveReview.includes('menjadi 19')&&receiveReview.includes('Truk pagi'));assert.ok(receiveReview.includes(XSS));
 assert.equal(await page.$$eval('#receive-review-list img',nodes=>nodes.length),0);assert.ok((await text('#receive-review-panel')).includes('Stok langsung bertambah setelah disimpan'));
 const receiptsBefore=(await history('receipt')).total;
 await click('#receive-save');await waitShown('#receive-done');assert.match(await text('#receive-done-title'),/^Barang masuk #\d+ tersimpan$/);assert.ok((await text('#receive-done-list')).includes('stok sekarang 19 kg'));
 assert.equal(await page.evaluate(()=>window.__xss),undefined);assert.equal((await balances())['RAW-1'],'19');
 const savedReceipts=await history('receipt');assert.equal(savedReceipts.total,receiptsBefore+1);assert.equal(savedReceipts.rows[0].payload.reference,XSS);assert.equal(savedReceipts.rows[0].status,'posted');
 await click('#receive-again');await waitShown('#receive-form');await choose('#receive-article-0',ids['RAW-1']);await set('#receive-qty-0','1,000001');await click('#receive-review');await waitShown('#receive-review-panel');
 lose='receipts';await click('#receive-save');await waitText('#receive-save-error','Periksa Riwayat');
 assert.equal(await text('#receive-save'),'Coba simpan kembali');assert.ok(await page.$eval('#receive-back',node=>node.disabled));assert.ok(await shown('#receive-uncertain'));
 await click('#receive-save');await waitShown('#receive-done');
 assert.equal((await history('receipt')).total,receiptsBefore+2);assert.equal((await balances())['RAW-1'],'20.000001');
 assert.equal((await call('POST','receipts',{request_key:'gudang:'+hex(),lines:[{article_id:ids['FIN-A'],quantity:'1'}]})).status,409);assert.equal((await balances())['FIN-A'],'4.5');
 assert.equal((await call('POST','shipments',{request_key:'gudang:'+hex(),lines:[{article_id:ids['RAW-1'],quantity:'1'}]})).status,409);assert.equal((await balances())['RAW-1'],'20.000001');
 summary.receipt={exactBalance:'20.000001',lostResponseDuplicates:0,productRejected:true};

 // 10. Riwayat: kedua jenis, filter, escape, mutasi barang.
 await nav('history');await page.waitForFunction(()=>document.querySelectorAll('#history-list .row-item').length>=8);
 const kinds=await page.$$eval('#history-list .row-item strong',nodes=>nodes.map(node=>node.textContent.split(' ')[0]));assert.ok(kinds.includes('Kiriman')&&kinds.includes('Penyesuaian'));
 assert.equal(await page.$$eval('#history-list img',nodes=>nodes.length),0);assert.ok((await text('#history-list')).includes(XSS));assert.equal(await page.evaluate(()=>window.__xss),undefined);
 assert.ok((await text('#view-history')).includes('pembatalan dilakukan admin di dashboard'));
 await click('#history-filter [data-kind="receipt"]');await page.waitForFunction(()=>document.querySelectorAll('#history-list .row-item').length===2);
 assert.ok(await page.$$eval('#history-list .row-item strong',nodes=>nodes.every(node=>node.textContent.startsWith('Barang Masuk'))));assert.ok((await text('#history-list')).includes('Referensi: '+XSS));assert.equal(await page.$$eval('#history-list img',nodes=>nodes.length),0);
 await click('#history-filter [data-kind="adjustment"]');await page.waitForFunction(()=>document.querySelectorAll('#history-list .row-item').length===3);
 assert.ok(await page.$$eval('#history-list .row-item strong',nodes=>nodes.every(node=>node.textContent.startsWith('Penyesuaian'))));assert.equal(await page.$eval('#history-filter [data-kind="adjustment"]',node=>node.getAttribute('aria-pressed')),'true');
 await click('#history-filter [data-kind="shipment"]');await page.waitForFunction(()=>document.querySelectorAll('#history-list .row-item').length===5);
 assert.ok(await page.$$eval('#history-list .row-item strong',nodes=>nodes.every(node=>node.textContent.startsWith('Kiriman'))));await click('#history-filter [data-kind=""]');
 summary.history={receipts:2,shipments:5,adjustments:3};

 // 11. Dibatalkan oleh admin di dashboard terlihat di riwayat dan mutasi.
 const admin=await session('/shelly/api/login','admin','isolated-admin-password');
 const first=(await history('shipment')).rows.find(row=>row.id===firstId);
 const cancelled=await remote(admin,'/shelly/api/production/workflow/documents/'+firstId+'/cancel',{expected_version:first.version,reason:'Salah input kiriman uji'});assert.equal(cancelled.status,200,await cancelled.clone().text());
 await nav('stock');await nav('history');await page.waitForFunction(()=>document.querySelector('#history-list .is-cancelled .badge.cancelled')?.textContent==='Dibatalkan');
 await nav('stock');await click('.stock-row[data-article="'+ids['FIN-A']+'"]');await page.waitForFunction(()=>document.querySelectorAll('#movement-list .row-item').length>=2);
 assert.ok((await text('#movement-list')).includes('Kirim Stok')&&(await text('#movement-list')).includes('Pembatalan')&&(await text('#movement-list')).includes('Dibatalkan'));
 assert.ok(await page.$$eval('#movement-list .qty',nodes=>nodes.some(node=>node.textContent.startsWith('−'))&&nodes.some(node=>node.textContent.startsWith('+'))));
 assert.equal((await balances())['FIN-A'],'17');
 summary.cancelledVisible=true;

 // 12. Muat berikutnya (riwayat dan mutasi) setelah banyak dokumen.
 const bulk=await session('/shelly/api/gudang/login','admin-gudang','isolated-gudang-password');
 for(let index=0;index<30;index++){const response=await remote(bulk,'/shelly/api/gudang/shipments',{request_key:'gudang:'+hex(),lines:[{article_id:ids['FIN-A'],quantity:'0.001'}]});assert.equal(response.status,200);}
 await nav('stock');await click('.stock-row[data-article="'+ids['FIN-A']+'"]');await page.waitForFunction(()=>document.querySelectorAll('#movement-list .row-item').length===25);
 await click('#movement-more');await page.waitForFunction(()=>document.querySelectorAll('#movement-list .row-item').length>25);assert.ok(!(await shown('#movement-more')));
 await nav('history');await page.waitForFunction(()=>document.querySelectorAll('#history-list .row-item').length===25);await click('#history-more');
 await page.waitForFunction(()=>document.querySelectorAll('#history-list .row-item').length===40);assert.ok(!(await shown('#history-more')));
 assert.equal((await balances())['FIN-A'],'16.97');

 // 13. Offline: indikator dan tombol simpan nonaktif; tidak ada antrean.
 await nav('ship');await click('#ship-again');await page.waitForSelector('#ship-form',{visible:true});await choose('#ship-article-0',ids['FIN-B']);await set('#ship-qty-0','0,5');await click('#ship-review');await waitShown('#ship-review-panel');
 assert.ok(await page.$eval('#ship-save',node=>!node.disabled));await page.setOfflineMode(true);await waitText('#network-label','Offline');
 assert.ok(await page.$eval('#ship-save',node=>node.disabled));assert.ok(await shown('#banner-offline'));assert.ok(await page.$eval('#network-dot',node=>node.classList.contains('offline')));
 await page.setOfflineMode(false);await waitText('#network-label','Online');await page.waitForFunction(()=>!document.getElementById('ship-save').disabled);
 await click('#ship-back');
 await nav('receive');await click('#receive-again');await choose('#receive-article-0',ids['RAW-1']);await set('#receive-qty-0','1');await click('#receive-review');await waitShown('#receive-review-panel');
 assert.ok(await page.$eval('#receive-save',node=>!node.disabled));await page.setOfflineMode(true);await waitText('#network-label','Offline');assert.ok(await page.$eval('#receive-save',node=>node.disabled));
 await page.setOfflineMode(false);await waitText('#network-label','Online');await page.waitForFunction(()=>!document.getElementById('receive-save').disabled);await click('#receive-back');

 // 14. Pembukuan nonaktif dan penyesuaian belum siap (respons state diganti, flag server tidak diubah).
 override={posting_enabled:false,adjustments_ready:false};await nav('stock');await click('#stock-refresh');await waitShown('#banner-posting');
 assert.ok((await text('#banner-posting')).includes('Pembukuan gudang belum diaktifkan'));assert.equal(await page.$$eval('.stock-row',nodes=>nodes.length),6);
 await nav('ship');await click('#ship-review');await waitShown('#ship-review-panel');assert.ok(await page.$eval('#ship-save',node=>node.disabled));await click('#ship-back');
 await nav('receive');await click('#receive-review');await waitShown('#receive-review-panel');assert.ok(await page.$eval('#receive-save',node=>node.disabled));await click('#receive-back');
 await nav('adjust');await click('#adjust-again');await waitShown('#adjust-unavailable');assert.ok(await page.$eval('#adjust-fields',node=>node.disabled));
 override=null;await nav('stock');await click('#stock-refresh');await page.waitForFunction(()=>document.getElementById('banner-posting').hidden);
 await nav('adjust');assert.ok(await page.$eval('#adjust-unavailable',node=>node.hidden));
 summary.flags={postingBanner:true,adjustmentsDisabled:true};

 // 15. PWA: manifest, ikon, service worker, cache shell tanpa API, muat offline.
 const manifest=await page.evaluate(async()=>{const link=document.querySelector('link[rel="manifest"]');const response=await fetch(link.href);return{href:link.getAttribute('href'),type:response.headers.get('content-type'),body:await response.json(),theme:document.querySelector('meta[name="theme-color"]').content,apple:document.querySelector('link[rel="apple-touch-icon"]').getAttribute('href')};});
 assert.equal(manifest.href,'/shelly/gudang/manifest.webmanifest');assert.ok(manifest.type.startsWith('application/manifest+json'));
 const data=manifest.body;assert.deepEqual([data.name,data.short_name,data.id,data.start_url,data.scope,data.display,data.orientation,data.lang],['Gudang — Shelly','Gudang','/shelly/gudang/','/shelly/gudang/','/shelly/gudang/','standalone','any','id']);
 assert.deepEqual(data.icons.map(icon=>[icon.sizes,icon.purpose]),[['192x192','any'],['512x512','any'],['512x512','maskable']]);
 const sizes=await page.evaluate(async(sources)=>Promise.all(sources.map(src=>new Promise((resolve,reject)=>{const image=new Image();image.onload=()=>resolve([image.naturalWidth,image.naturalHeight]);image.onerror=()=>reject(new Error('icon '+src));image.src=src;}))),[...data.icons.map(icon=>icon.src),manifest.apple]);
 assert.deepEqual(sizes,[[192,192],[512,512],[512,512],[180,180]]);
 await page.evaluate(async()=>{await navigator.serviceWorker.ready;});await page.reload({waitUntil:'networkidle0'});
 const worker=await page.evaluate(async()=>{const keys=await caches.keys();const cache=await caches.open(keys[0]);const entries=(await cache.keys()).map(request=>new URL(request.url).pathname);const registration=await navigator.serviceWorker.getRegistration();return{controlled:Boolean(navigator.serviceWorker.controller),scope:new URL(registration.scope).pathname,script:new URL(registration.active.scriptURL).pathname,keys,entries};});
 assert.equal(worker.controlled,true);assert.equal(worker.scope,'/shelly/gudang/');assert.equal(worker.script,'/shelly/gudang/sw.js');assert.deepEqual(worker.keys,['gudang-shell-v3']);
 assert.ok(worker.entries.includes('/shelly/gudang/')&&worker.entries.includes('/shelly/static/gudang.js')&&worker.entries.includes('/shelly/static/gudang-form.js')&&worker.entries.includes('/shelly/static/gudang-receive.js')&&worker.entries.length>=15);assert.ok(worker.entries.every(path=>!path.startsWith('/shelly/api/')));
 await page.setOfflineMode(true);await page.reload({waitUntil:'domcontentloaded'});await waitShown('#login-view');assert.equal(await page.title(),'Masuk — Gudang Shelly');await waitText('#network-label','Offline');assert.ok((await text('#login-error')).includes('Tidak dapat terhubung'));
 await page.setOfflineMode(false);await page.reload({waitUntil:'networkidle0'});await waitShown('#app');
 summary.pwa={manifest:true,icons:sizes,serviceWorkerControlled:true,cache:worker.keys[0],cachedAssets:worker.entries.length,apiCached:false,offlineShellLoads:true};

 // 16. Tata letak: tanpa overflow horizontal, target sentuh >= 44px.
 for(const [width,height,touch] of VIEWPORTS){
  await page.setViewport({width,height,isMobile:touch,hasTouch:touch});await page.goto(base+'/shelly/gudang/',{waitUntil:'networkidle0'});await waitShown('#app');
  await expectClean('stock '+width);await click('.stock-row');await waitShown('#view-movements');await expectClean('movements '+width);
  await nav('receive');await expectClean('receive '+width);await choose('#receive-article-0',ids['RAW-1']);await set('#receive-qty-0','1');await click('#receive-review');await waitShown('#receive-review-panel');await expectClean('receive review '+width);await click('#receive-back');
  await nav('ship');await click('#ship-add');await expectClean('ship '+width);await nav('adjust');await expectClean('adjust '+width);await nav('history');await page.waitForSelector('#history-list .row-item');await expectClean('history '+width);
  await nav('ship');await click('#ship-lines [data-remove="1"]');await choose('#ship-article-0',ids['FIN-B']);await set('#ship-qty-0','0,5');await click('#ship-review');await waitShown('#ship-review-panel');await expectClean('review '+width);
 }
 summary.viewports=VIEWPORTS.map(row=>row[0]);

 // 17. Tangkapan layar layar Stok.
 for(const [width,height,touch,name] of [[375,812,true,'gudang-375.png'],[1024,768,false,'gudang-1024.png']]){
  await page.setViewport({width,height,isMobile:touch,hasTouch:touch});await page.goto(base+'/shelly/gudang/',{waitUntil:'networkidle0'});await waitShown('#view-stock');await waitShown('.stock-row');await pause(300);
  await page.screenshot({path:SHOTS+name});
 }

 // 17b. Simpan tertunda + pintasan stok, lalu penanda simpanan belum terkonfirmasi.
 await page.setViewport(MOBILE);await page.goto(base+'/shelly/gudang/',{waitUntil:'networkidle0'});await waitShown('#app');
 await shortcutDuringSave(ids);summary.noResetWhileSaving=true;
 await pendingMarkerSurvives(ids);summary.pendingMarker=true;

 // 18. Keluar: API kembali 401.
 await page.setViewport(MOBILE);await page.goto(base+'/shelly/gudang/',{waitUntil:'networkidle0'});await waitShown('#app');await click('#logout');await waitShown('#login-view');
 assert.ok(!(await shown('#app')));assert.equal(await page.evaluate(async()=>(await fetch('/shelly/api/gudang/state')).status),401);
 assert.deepEqual(errors,[]);assert.deepEqual(external,[]);
 console.log(JSON.stringify({passed:true,...summary,errors,external,expectedHttpErrorLogs:httpNoise.length}));
}catch(error){
 console.error(await page.evaluate(()=>({url:location.href,view:window.Gudang?.view,err:[...document.querySelectorAll('.error,[role=alert]')].map(node=>node.id+':'+node.textContent).filter(row=>!row.endsWith(':'))})).catch(()=>null),errors,external);
 throw error;
}finally{await browser.close();}

import assert from 'node:assert/strict';

export async function verifyMasterDeletion({page,click,set,section}) {
  const deletions=[];const track=r=>{if(r.method()==='DELETE')deletions.push(r.url());};page.on('request',track);
  async function api(path,method='GET',body){return page.evaluate(async({path,method,body})=>{
    const response=await fetch('/shelly/api/production/'+path,{method,headers:{'Content-Type':'application/json','X-CSRF-Token':state.user.csrf},...(body?{body:JSON.stringify(body)}:{})});return {status:response.status,data:await response.json()};
  },{path,method,body});}
  async function confirmDelete(selector,name,accept){
    const dialog=new Promise((resolve,reject)=>page.once('dialog',async d=>{try{assert.ok(d.message().includes(name)&&d.message().includes('Riwayat'));if(accept)await d.accept();else await d.dismiss();resolve();}catch(e){await d.dismiss();reject(e);}}));
    await click(selector);await dialog;
  }
  async function workers(){await click('[data-page="production"]');await section('manage');if(!await page.$eval('#production-workers-panel',e=>e.open))await click('#production-workers-panel > summary');}
  async function goods(){await click('[data-page="inventory"]');await page.waitForFunction(()=>!document.getElementById('wf-body').hidden&&!document.getElementById('wf-refresh').disabled);await click('[data-wf-tab="product"]');}
  const before=(await api('config')).data,historyBefore=(await api('history')).data;
  const reportDay=historyBefore.rows.find(r=>r.schedule_id)?.operational_day;
  const summaryBefore=(await api('report?day='+reportDay+'&view=shift')).data.summary;
  const auditBefore=(await api('audit?start='+historyBefore.rows[0].start)).data;
  for(const width of [320,375,768,1440]){
    await page.setViewport({width,height:900,isMobile:width<768,hasTouch:width<768});await page.waitForSelector('#app-screen:not([hidden])');await workers();
    const name=`Delete worker ${width}`;
    if(await page.$eval('#production-worker-editor',e=>e.open))await click('#production-worker-reset');
    await click('#production-worker-editor > summary');await set('production-worker-name',name);await click('#production-worker-save');await page.waitForFunction(n=>document.getElementById('production-worker-list').textContent.includes(n),{},name);
    const row=(await api('config')).data.workers.find(r=>r.name===name),selector=`[data-delete-worker="${row.id}"]`;
    await click(`[data-worker="${row.id}"]`);const count=deletions.length;
    await confirmDelete(selector,name,false);assert.equal(deletions.length,count);await confirmDelete(selector,name,true);await page.waitForSelector(selector,{hidden:true});assert.equal(deletions.length,count+1);
    assert.equal(await page.$eval('#production-worker-id',e=>e.value),'');assert.equal(await page.evaluate(()=>document.activeElement.id),'production-worker-list-search');
    await goods();await click('#wf-article-create');await page.select('#wf-article-kind','product');await set('wf-article-name','Delete goods '+width);await click('#wf-article-save');await page.waitForFunction(()=>document.getElementById('wf-article-editor').hidden);
    const product=(await api('workflow/catalog')).data.find(r=>r.name==='Delete goods '+width),remove=`[data-wf-delete="${product.catalog_key}"]`;
    await click(`[data-wf-article="${product.catalog_key}"]`);const prior=deletions.length;
    await confirmDelete(remove,product.name,false);assert.equal(deletions.length,prior);await confirmDelete(remove,product.name,true);await page.waitForSelector(remove,{hidden:true});assert.equal(deletions.length,prior+1);
    assert.equal(await page.$eval('#wf-article-editor',e=>e.hidden),true);assert.equal(await page.evaluate(()=>document.activeElement.id),'wf-catalog-list-search');
    assert.ok(!(await api('config')).data.items.some(r=>r.id===product.production_item_id));
    assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
  }
  // Both master types retain stale-version rejection from a second client.
  await workers();const worker=before.workers[0];await api('workers','PUT',{id:worker.id,name:worker.name+' renamed',active:true});
  await confirmDelete(`[data-delete-worker="${worker.id}"]`,worker.name,true);await page.waitForFunction(()=>document.getElementById('production-worker-feedback').textContent.includes('Muat ulang'));
  await goods();const product=(await api('workflow/catalog')).data.find(r=>r.kind==='product');
  const changed=await api('workflow/articles','POST',{id:product.id,expected_version:product.version,expected_item_updated:product.item_updated,code:product.code,name:product.name+' renamed',kind:'product',active:true});assert.equal(changed.status,200);
  await confirmDelete(`[data-wf-delete="${product.catalog_key}"]`,product.name,true);await page.waitForFunction(()=>document.getElementById('wf-article-feedback').textContent.includes('Muat ulang'));
  await workers();for(const r of (await api('config')).data.workers){await confirmDelete(`[data-delete-worker="${r.id}"]`,r.name,true);await page.waitForSelector(`[data-delete-worker="${r.id}"]`,{hidden:true});}
  await goods();for(const r of (await api('workflow/catalog')).data.filter(r=>r.kind==='product')){await confirmDelete(`[data-wf-delete="${r.catalog_key}"]`,r.name,true);await page.waitForSelector(`[data-wf-delete="${r.catalog_key}"]`,{hidden:true});}
  const after=(await api('config')).data;assert.deepEqual(after.workers,[]);assert.deepEqual(after.items,[]);assert.equal(after.items_required,true);assert.deepEqual(after.reporters,before.reporters);
  assert.deepEqual((await api('history')).data,historyBefore);assert.deepEqual((await api('report?day='+reportDay+'&view=shift')).data.summary,summaryBefore);assert.deepEqual((await api('audit?start='+historyBefore.rows[0].start)).data,auditBefore);
  await click('[data-page="production"]');await section('entry');await click('#production-reset');assert.equal(await page.$eval('#production-entry-kg',e=>e.readOnly),true);assert.equal(await page.$eval('#production-entry-operator',e=>e.options.length),1);assert.equal(await page.$eval('[data-line-field="item_id"]',e=>e.options.length),1);
  await section('history');await page.waitForFunction(()=>document.querySelector('#production-history-list [data-history-detail]')?.checkVisibility());
  for(const [kind,singular] of [['workers','worker'],['items','item']]){const ids=await page.$$eval(`#production-history-${singular} option`,es=>es.map(e=>e.value));assert.ok(before[kind].every(r=>ids.includes(String(r.id))));}
  page.off('request',track);console.log(JSON.stringify({masterDelete:true,unifiedGoods:true,widths:[320,375,768,1440],confirmationCancel:true,staleGuard:true,historyPreserved:true,deletedRequests:deletions.length}));
}

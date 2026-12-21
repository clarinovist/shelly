'use strict';
(() => {
  $('production-workflow').innerHTML=workflowView.template;
  const refreshScrollCues=listWorkspaces.observeHorizontalScrolls($('production-workflow'));
  let generation=0,loadSerial=0,listSerial=0,detailSerial=0,session=null,capability=null;
  let currentFilters={},pageValue={limit:25,offset:0,total:0},currentDoc=null,trigger=null;
  let stocks=[],detailReturnFocus=true,activeTab='receipt';
  const active=(user,epoch)=>state.user===user&&generation===epoch;
  const admin=()=>state.user?.role==='admin';
  const query=values=>new URLSearchParams(Object.entries(values).filter(([,v])=>v!==null&&v!==undefined&&v!==''));
  const materials=createWorkflowMaterials(refresh);
  const pages=listWorkspaces.pager(['wf-pages-top','wf-pages-bottom'],value=>loadDocuments(currentFilters,value),{label:'transaksi',hideSinglePage:true});
  const auditPages=listWorkspaces.pager(['wf-audit-pages'],value=>loadAudit(value),{label:'perubahan',limit:10,sizes:[10],hideSinglePage:true});
  const documentTab=name=>['receipt','production','shipment','recap','documents'].includes(name);
  const tabKind=()=>activeTab==='recap'?'production':workflowView.kinds[activeTab]?activeTab:'';
  function filterValues(){return {kind:tabKind()||$('wf-filter-kind').value,status:$('wf-filter-status').value,start_day:$('wf-filter-start').value,end_day:$('wf-filter-end').value,shift_number:$('wf-filter-shift').value,product_id:$('wf-filter-product').value};}
  function tab(name,load=true){
    if(activeTab!==name){++listSerial;$('wf-movements-panel').hidden=true;}
    activeTab=name;
    const panel=documentTab(name)?'documents':['material','product','catalog'].includes(name)?'catalog':'stock';
    document.querySelectorAll('[data-wf-panel]').forEach(el=>{el.hidden=el.dataset.wfPanel!==panel;});
    document.querySelectorAll('[data-wf-tab]').forEach(el=>el.setAttribute('aria-pressed',String(el.dataset.wfTab===name)));
    $('wf-list-title').textContent=name==='recap'?'Rekap Produksi':workflowView.kinds[name]||'Semua transaksi';
    $('wf-filter-kind-field').hidden=name!=='documents';
    $('wf-filter-production').hidden=!['production','recap','documents'].includes(name);
    refreshScrollCues();
    if(panel==='catalog')materials.setKind(name==='catalog'?null:name);
    if(load&&documentTab(name)){
      $('wf-filter').reset();currentFilters={kind:tabKind()};$('wf-filter-kind').value=tabKind();pageValue.offset=0;
      $('wf-documents').textContent='';$('wf-recap-summary').hidden=true;$('wf-export').hidden=true;$('wf-applied').textContent='Memuat daftar…';loadDocuments(currentFilters,pageValue);
    }
  }
  async function refresh(){
    const user=state.user,epoch=generation,ticket=++loadSerial;if(!user)return;
    $('wf-refresh').disabled=true;
    try{
      const status=await api('production/workflow/status');
      if(!active(user,epoch)||ticket!==loadSerial)return;
      capability=status;materials.setOpeningReady(!!status.opening_storage_ready);
      if(!status.enabled){$('wf-body').hidden=true;$('wf-status').textContent='Persediaan belum aktif. Aktivasi memerlukan persetujuan terpisah.';return;}
      const [articles,stock,catalog]=await Promise.all([api('production/workflow/articles'),api('production/workflow/stock'),api('production/workflow/catalog')]);
      if(!active(user,epoch)||ticket!==loadSerial)return;
      stocks=stock;materials.render(catalog,stock);
      const selected=$('wf-filter-product').value;
      const choices=articles.filter(a=>a.kind==='product');
      $('wf-filter-product').innerHTML='<option value="">Semua produk</option>'+choices.map(a=>`<option value="${a.id}">${esc(a.name)}</option>`).join('');
      if(selected&&!choices.some(a=>String(a.id)===selected))$('wf-filter-product').innerHTML+=`<option value="${esc(selected)}">Produk tersimpan #${esc(selected)}</option>`;
      $('wf-filter-product').value=selected;
      $('wf-body').hidden=false;
      const summary=status.summary;
      const unlinked=summary.unlinked_production?` · ${summary.unlinked_production} produksi belum terhubung ke laporan kg`:'';
      const stockMode=status.automatic_production_stock?'Hasil Produksi otomatis masuk stok':status.posting_enabled?'Pembukuan aktif':'Pembukuan belum aktif';
      $('wf-status').textContent=`${summary.draft_count} draf${unlinked} · ${stockMode}.`;
      await loadDocuments();
    }catch(e){if(active(user,epoch)&&ticket===loadSerial)$('wf-status').textContent=e.message+' Muat ulang untuk mencoba lagi.';}
    finally{if(active(user,epoch)&&ticket===loadSerial)$('wf-refresh').disabled=false;}
  }
  async function loadDocuments(filters=currentFilters,pagination=pageValue){
    const user=state.user,epoch=generation,ticket=++listSerial,view=activeTab,recap=view==='recap';if(!user||!capability?.enabled||!documentTab(view))return;
    pages.update(pageValue,true);
    try{
      const data=await api('production/workflow/'+(recap?'recap':'documents')+'?'+query({...filters,limit:pagination.limit,offset:pagination.offset}));
      if(!active(user,epoch)||ticket!==listSerial)return;
      currentFilters={...filters};pageValue={limit:data.limit,offset:data.offset,total:data.total};
      workflowList.render(data,recap);
      $('wf-export').href='/shelly/api/production/workflow/export?'+query(currentFilters);$('wf-export').hidden=false;
      $('wf-applied').textContent=[workflowView.kinds[filters.kind]||'Semua jenis',workflowView.statuses[filters.status]||'Semua status',filters.start_day||'',filters.end_day||'',filters.shift_number?'Shift '+filters.shift_number:'',filters.product_id?'Produk #'+filters.product_id:''].filter(Boolean).join(' · ');
      $('wf-list-feedback').textContent='';pages.update(pageValue);refreshScrollCues();
    }catch(e){if(active(user,epoch)&&ticket===listSerial){$('wf-list-feedback').textContent=e.message+' Hasil sebelumnya tetap ditampilkan.';pages.update(pageValue);}}
  }
  function renderDetail(row){
    currentDoc=row;const p=row.payload,adjustment=row.kind==='adjustment';
    $('wf-detail-title').textContent=`${workflowView.kinds[row.kind]} #${row.id}`;
    $('wf-detail-content').innerHTML=`<p><strong>${esc(workflowView.statuses[row.status])}</strong> · ${esc(row.day)} · versi ${row.version}</p>${adjustment?workflowView.adjustmentSummary(row):`<p>Referensi: ${esc(p.reference||'—')}<br>Pelanggan: ${esc(p.customer||'—')}<br>Pelapor awal: ${esc(row.reported_by)}</p>`}<div class="table-scroll" tabindex="0" role="region" aria-label="Rincian dokumen"><table><thead><tr><th>Barang</th><th>Peran</th><th>Jumlah</th><th>Satuan</th></tr></thead><tbody>${p.lines.map(line=>`<tr><th>${esc(line.code+' · '+line.name)}</th><td>${esc(workflowView.roles[line.role])}</td><td>${line.quantity===null?'Belum diukur':esc(line.quantity.replace('.',','))}</td><td>${esc(line.unit||'Belum direkonsiliasi')}</td></tr>`).join('')}</tbody></table></div>${adjustment?'':`<p>Keterangan: ${esc(p.notes||'—')}</p>`}${row.kind==='production'?`<p>Shift: ${p.shift_number?esc(workflowView.shift(p.shift_number)):'Belum dipilih'} · Afal timbang: ${p.lines.some(l=>l.role==='afal')?'lihat baris stok afal':esc(workflowView.quantity(p.afal_kg))+(p.afal_kg!=null?' kg':'')}</p>`:''}<p>${adjustment?'Dibuat dari aplikasi gudang dan langsung mengubah stok. Koreksi hanya lewat pembatalan admin.':p.source_entry_id?`Sumber Produksi #${p.source_entry_id} · versi ${p.source_entry_version}. ${row.status==='cancelled'?'Tautan stok dilepas; laporan asal tetap tersimpan.':'Pembukuan mengubah stok saja, tidak menambah kg kedua.'}`:row.linked_entry_id?'Terhubung ke input kg #'+row.linked_entry_id:'Tidak ditambahkan ke laporan kg/kWh.'}</p>`;
    $('wf-actions').hidden=!admin()||row.status==='cancelled';
    $('wf-production-link').hidden=row.kind!=='production';$('wf-link-help').hidden=row.kind!=='production';
    const reconciled=p.lines.every(line=>line.unit&&line.quantity!==null&&stocks.find(s=>s.id===line.article_id)?.ready&&(!capability?.opening_storage_ready||stocks.find(s=>s.id===line.article_id)?.opening_day));
    $('wf-post').hidden=!admin()||adjustment;
    $('wf-post').disabled=row.status!=='draft'||!capability?.posting_enabled||!reconciled;
    $('wf-post').title=!capability?.posting_enabled?'Pembukuan belum diaktifkan':!reconciled?'Satuan, jumlah, dan saldo awal belum lengkap':'';
    $('wf-detail-feedback').textContent=row.status==='draft'?$('wf-post').title:'';
  }
  async function detail(identity){
    const user=state.user,epoch=generation,ticket=++detailSerial;
    currentDoc=null;$('wf-detail-content').textContent='Memuat transaksi…';$('wf-audit').textContent='';$('wf-actions').hidden=true;
    $('wf-production-link').hidden=true;$('wf-link-help').hidden=true;$('wf-detail-feedback').textContent='';auditPages.update({total:0,offset:0,limit:10});
    detailReturnFocus=true;
    if(!$('wf-detail').open)$('wf-detail').showModal();
    try{
      const row=await api(`production/workflow/documents/${identity}`);
      if(!active(user,epoch)||ticket!==detailSerial||!$('wf-detail').open)return;
      renderDetail(row);await loadAudit({limit:10,offset:0});
    }catch(e){if(active(user,epoch)&&ticket===detailSerial)$('wf-detail-content').textContent=e.message;}
  }
  async function loadAudit(pagination){
    const user=state.user,epoch=generation,ticket=detailSerial,identity=currentDoc?.id;if(!identity)return;
    try{
      const data=await api(`production/workflow/documents/${identity}/audit?`+query(pagination));
      if(!active(user,epoch)||ticket!==detailSerial||!$('wf-detail').open)return;
      $('wf-audit').innerHTML=data.rows.map(r=>`<article><strong>Versi ${r.version} · ${esc(workflowView.statuses[r.after_value.status])}</strong><p>${esc(r.reason)} · ${esc(r.actor)} · ${esc(date(r.created))}</p><details><summary>Snapshot rincian</summary><p>${r.after_value.payload.lines.map(line=>esc(`${line.code}: ${line.quantity??'belum diukur'} ${line.unit||'(satuan belum jelas)'}`)).join('<br>')}${r.after_value.payload.afal_kg!=null?'<br>Afal manual: '+esc(r.after_value.payload.afal_kg)+' kg':''}${r.after_value.payload.source_entry_id?'<br>Sumber Produksi #'+r.after_value.payload.source_entry_id+' · versi '+r.after_value.payload.source_entry_version:''}</p></details></article>`).join('');auditPages.update(data);refreshScrollCues();
    }catch(e){if(active(user,epoch)&&ticket===detailSerial)$('wf-audit').textContent=e.message;}
  }
  async function changeStatus(action){
    if(!admin()||!currentDoc)return;
    const row=currentDoc,user=state.user,epoch=generation,ticket=detailSerial;
    const reason=action==='cancel'?prompt(row.payload.source_entry_id?'Batalkan stok/tautan persediaan saja; laporan Produksi tetap. Alasan (minimal 5 karakter):':'Alasan pembatalan (minimal 5 karakter):'):null;
    if(action==='cancel'&&reason===null)return;
    if(action==='post'&&!confirm('Bukukan dokumen ini? Stok akan berubah hanya jika seluruh validasi terpenuhi.'))return;
    $('wf-cancel').disabled=true;$('wf-post').disabled=true;
    try{
      const saved=await api(`production/workflow/documents/${row.id}/${action}`,{method:'POST',body:JSON.stringify({expected_version:row.version,...(reason!==null?{reason}:{})})});
      if(!active(user,epoch))return;
      if(ticket===detailSerial&&$('wf-detail').open){renderDetail(saved);await loadAudit({limit:10,offset:0});}
      await refresh();
    }catch(e){if(active(user,epoch)&&ticket===detailSerial)$('wf-detail-feedback').textContent=e.message+' Muat ulang detail sebelum mencoba lagi.';}
    finally{if(active(user,epoch)&&ticket===detailSerial)$('wf-cancel').disabled=false;}
  }
  document.querySelectorAll('[data-wf-tab]').forEach(b=>b.addEventListener('click',()=>tab(b.dataset.wfTab)));
  $('wf-filter').addEventListener('submit',event=>{event.preventDefault();loadDocuments(filterValues(),{...pageValue,offset:0});});
  $('wf-filter-month').addEventListener('change',()=>{const month=$('wf-filter-month').value;if(!/^\d{4}-\d{2}$/.test(month))return;const [year,m]=month.split('-').map(Number),last=new Date(Date.UTC(year,m,0)).getUTCDate();$('wf-filter-start').value=month+'-01';$('wf-filter-end').value=month+'-'+last;});
  $('wf-documents').addEventListener('click',event=>{const b=event.target.closest('[data-wf-detail]');if(b){trigger=b;detail(Number(b.dataset.wfDetail));}});
  $('wf-refresh').addEventListener('click',refresh);
  $('wf-filter-reset').addEventListener('click',()=>{$('wf-filter').reset();$('wf-filter-kind').value=tabKind();loadDocuments({kind:tabKind()},{...pageValue,offset:0});});
  $('wf-production-link').addEventListener('click',()=>{
    if(!currentDoc||currentDoc.kind!=='production')return;
    const day=currentDoc.day;detailReturnFocus=false;$('wf-detail').close();goPage('production',{day});
  });
  $('wf-close').addEventListener('click',()=>$('wf-detail').close());
  $('wf-detail').addEventListener('close',()=>{
    if($('wf-detail').open)return;
    ++detailSerial;currentDoc=null;
    if(detailReturnFocus&&state.user&&state.page==='inventory')listWorkspaces.returnFocus(trigger,$('wf-refresh'));
  });
  $('wf-cancel').addEventListener('click',()=>changeStatus('cancel'));$('wf-post').addEventListener('click',()=>changeStatus('post'));
  window.productionWorkflow={
    refresh,
    open(context={}){
      if(session!==state.user){session=state.user;tab('receipt',false);currentFilters={kind:'receipt'};}
      if(context.catalog)tab('product');
      if(context.day){
        tab('production',false);$('wf-filter').reset();$('wf-documents').textContent='';$('wf-recap-summary').hidden=true;$('wf-export').hidden=true;
        ++listSerial;currentFilters={kind:'production',start_day:context.day,end_day:context.day};pageValue.offset=0;
        $('wf-filter-kind').value='production';$('wf-filter-status').value='';$('wf-filter-start').value=context.day;$('wf-filter-end').value=context.day;
        loadDocuments(currentFilters,pageValue);
      }
    },
    reset(){++generation;++detailSerial;session=null;capability=null;currentDoc=null;stocks=[];currentFilters={};pageValue={limit:25,offset:0,total:0};
      detailReturnFocus=false;trigger=null;
      if($('wf-detail').open)$('wf-detail').close();
      activeTab='receipt';$('wf-recap-summary').textContent='';$('wf-document-head').textContent='';$('wf-advanced-nav').open=false;
      materials.clear();$('wf-body').hidden=true;$('wf-article-form').hidden=true;$('wf-status').textContent='Memuat persediaan…';$('wf-documents').textContent='';$('wf-audit').textContent='';$('wf-detail-content').textContent='';$('wf-filter').reset();},
  };
})();

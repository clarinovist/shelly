'use strict';
window.createWorkflowMaterials = function(onChange) {
  const openings=createInventoryOpenings(onChange);
  let rows=[], editing=null, sequence=0, movementSequence=0, selectedStock=null, baseline='', selectedLink=null, currentKind='material', balances=[];
  const admin=()=>state.user?.role==='admin';
  const kinds={material:'Bahan baku',product:'Barang jadi',afal:'Afal'};
  const table=adminTables.create('wf-catalog-list',{
    label:'Barang',columns:['Nama / kode','Jenis','Stok sekarang','Satuan / status','Aksi'],
    search:r=>`${r.code} ${r.name}`,status:r=>r.active?'active':'inactive',filters:[['active','Aktif'],['inactive','Nonaktif']],
    empty:'Belum ada barang. Daftarkan identitas terlebih dahulu; stok tidak ditambahkan otomatis.',
    cells:r=>[`<strong>${esc(r.name)}</strong><small>${esc(r.code||'Kode otomatis saat disimpan')}${r.production_item_id?' · Item #'+r.production_item_id:''}</small>`,esc(kinds[r.kind]),esc(workflowView.quantity(balances.find(s=>s.id===r.id)?.balance??null).replace('Belum diukur','Belum diketahui')),`${esc(r.unit||'Belum direkonsiliasi')}<small>${r.active?'Aktif':'Nonaktif'}${r.needs_code?' · simpan untuk transaksi':''}</small>`,admin()?`<div class="admin-row-actions"><button class="button" type="button" data-wf-article="${esc(r.catalog_key)}">${r.needs_code?'Buat kode otomatis':'Ubah'}</button>${r.production_item_id?`<button class="button danger-button" type="button" data-wf-delete="${esc(r.catalog_key)}">Hapus</button>`:''}${r.id?`<button class="button" type="button" data-wf-stock="${r.id}">Kartu stok</button><button class="button" type="button" data-wf-opening="${r.id}">Saldo awal</button>`:''}</div>`:r.id?`<button class="button" type="button" data-wf-stock="${r.id}">Kartu stok</button><button class="button" type="button" data-wf-opening="${r.id}">Saldo awal</button>`:'Hanya baca'],
  });
  const value=()=>JSON.stringify(['name','kind','active','link'].map(key=>{
    const input=$('wf-article-'+key);return input.type==='checkbox'?input.checked:input.value;
  }));
  const dirty=()=>value()!==baseline;
  function linkChoices(){
    const product=$('wf-article-kind').value==='product', selected=$('wf-article-link').value;
    $('wf-article-link-field').hidden=!product;
    const fixed=editing?.production_item_id;
    const options=rows.filter(r=>r.needs_code||r.production_item_id===fixed);
    $('wf-article-link').innerHTML='<option value="">Buat identitas baru</option>'+options.map(r=>`<option value="${r.production_item_id}">${esc(r.name)} · #${r.production_item_id}</option>`).join('');
    $('wf-article-link').value=fixed?String(fixed):selected;
    $('wf-article-link').disabled=!!fixed;
    const attaching=!!$('wf-article-link').value&&(!editing?.id||!editing?.production_item_id);
    $('wf-article-name').disabled=!!attaching;$('wf-article-active').disabled=!!attaching;
  }
  function showEditor(){
    if(!admin())return;
    $('wf-article-editor').hidden=false;$('wf-article-resume').hidden=true;$('wf-article-create').setAttribute('aria-expanded','true');
    $('wf-article-title').textContent=editing?.needs_code?'Buat kode barang jadi otomatis':editing?'Ubah barang':'Barang baru';
    $('wf-article-unit-help').textContent=editing?.unit&&editing.unit!=='kg'?`Satuan historis ${editing.unit} dipertahankan. Perubahan satuan perlu rekonsiliasi.`:'Satuan kg disimpan bersama barang. Saldo awal tidak diisi otomatis.';
    const focus=!$('wf-article-name').disabled?'wf-article-name':!$('wf-article-link').disabled?'wf-article-link':'wf-article-save';
    $(focus).focus();
    $('wf-article-editor').scrollIntoView({block:'start'});
  }
  function hideEditor(focus=true){
    $('wf-article-editor').hidden=true;$('wf-article-create').setAttribute('aria-expanded','false');
    $('wf-article-resume').hidden=!admin()||!(dirty()||editing);
    if(focus)($('wf-article-resume').hidden?$('wf-article-create'):$('wf-article-resume')).focus({preventScroll:true});
  }
  function replaceAllowed(){return !$('wf-article-fields').disabled&&(!dirty()||confirm('Buang perubahan barang yang belum disimpan?'));}
  function reset(){
    editing=null;selectedLink=null;$('wf-article-form').reset();
    for(const key of ['kind','name','active','link'])$('wf-article-'+key).disabled=false;
    $('wf-article-save').textContent='Simpan barang';$('wf-article-feedback').textContent='';linkChoices();baseline=value();
  }
  function newArticle(){if(!admin()||!replaceAllowed())return;reset();$('wf-article-kind').value=currentKind||'material';linkChoices();baseline=value();showEditor();}
  function setKind(kind){
    if(currentKind!==kind){hideEditor(false);table.reset();}
    currentKind=kind;table.set(rows.filter(r=>!kind||r.kind===kind));
    $('wf-catalog-title').textContent=kind==='material'?'Bahan Baku':kind==='product'?'Barang Jadi':'Semua barang & afal';
    $('wf-article-create').textContent=kind==='material'?'+ Bahan baku':kind==='product'?'+ Barang jadi':'+ Barang baru';
  }
  function render(values,stock){
    rows=values;balances=stock;table.set(rows.filter(r=>!currentKind||r.kind===currentKind));
    $('wf-article-form').hidden=!admin();$('wf-article-create').hidden=!admin();
    if(!admin()){$('wf-article-editor').hidden=true;$('wf-article-resume').hidden=true;}
    // Do not rebuild the linkage selector of an open/hidden draft on refresh.
    if(!dirty()&&!editing&&$('wf-article-editor').hidden){linkChoices();baseline=value();}
    $('wf-stock-list').innerHTML=stock.map(r=>`<tr><th>${esc(r.code)}<br>${esc(r.name)}</th><td>${esc(kinds[r.kind])}</td><td>${esc(r.unit||'Belum direkonsiliasi')}</td><td>${r.balance===null?'Belum diketahui':esc(r.balance.replace('.',','))}</td><td><button class="button" type="button" data-wf-stock="${r.id}">Kartu stok</button></td></tr>`).join('')||'<tr><td colspan="5" class="empty-state"><div class="empty-state-body">Belum ada barang. Saldo awal tidak diasumsikan nol.</div></td></tr>';
  }
  const movementPages=listWorkspaces.pager(['wf-movement-pages'],value=>loadMovements(selectedStock,value),{label:'mutasi',limit:10,sizes:[10,25,50],hideSinglePage:true});
  async function loadMovements(identity,pagination={limit:10,offset:0}){
    const user=state.user,ticket=++movementSequence;if(!user||!identity)return;
    selectedStock=identity;$('wf-movements-panel').hidden=false;$('wf-movements').textContent='Memuat kartu stok…';
    try{
      const data=await api(`production/workflow/stock/${identity}/movements?`+new URLSearchParams(pagination));
      if(user!==state.user||ticket!==movementSequence)return;
      $('wf-movements-title').textContent='Kartu stok · '+data.article.code+' · '+data.article.name;
      $('wf-movements').innerHTML=data.rows.length?`<div class="table-scroll" tabindex="0" role="region" aria-label="Mutasi stok"><table><thead><tr><th>Tanggal / dokumen</th><th>Jenis</th><th>Perubahan</th></tr></thead><tbody>${data.rows.map(r=>`<tr><th>${esc(r.day)} · #${r.document_id}</th><td>${r.reversal_of?'Pembalikan · ':''}${esc(workflowView.kinds[r.kind])}</td><td>${esc(r.quantity.replace('.',','))} ${esc(r.unit)}</td></tr>`).join('')}</tbody></table></div>`:'Belum ada pembukuan; draf tidak memengaruhi stok.';
      movementPages.update(data);
    }catch(e){if(user===state.user&&ticket===movementSequence)$('wf-movements').textContent=e.message;}
  }
  for(const id of ['wf-stock-list','wf-catalog-list'])$(id).addEventListener('click',event=>{const button=event.target.closest('[data-wf-stock]');if(button)loadMovements(Number(button.dataset.wfStock));});
  $('wf-catalog-list').addEventListener('click',event=>{const button=event.target.closest('[data-wf-opening]');if(!button)return;const row=balances.find(s=>s.id===Number(button.dataset.wfOpening));if(row)openings.open(row,button);});
  $('wf-catalog-list').addEventListener('click',async event=>{
    const button=event.target.closest('[data-wf-article],[data-wf-delete]');if(!button||!admin()||!replaceAllowed())return;
    const row=rows.find(r=>r.catalog_key===(button.dataset.wfArticle||button.dataset.wfDelete));if(!row)return;
    if(button.dataset.wfDelete){
      if(!confirm(`Hapus barang jadi “${row.name}”?\nBarang dihapus dari daftar dan pilihan laporan baru. Riwayat laporan dan transaksi tetap tersimpan. Tindakan ini tidak dapat dibatalkan.`))return;
      const user=state.user,ticket=++sequence;$('wf-article-fields').disabled=true;
      try{
        const path=row.id?`production/workflow/articles/${row.id}`:`production/items/${row.production_item_id}`;
        const body=row.id?{expected_version:row.version,expected_item_updated:row.item_updated}:{expected_updated:row.item_updated};
        await api(path,{method:'DELETE',body:JSON.stringify(body)});
        if(user!==state.user||ticket!==sequence)return;
        reset();hideEditor(false);await onChange();
        if(user===state.user&&ticket===sequence){$('wf-article-feedback').textContent='Barang dihapus. Riwayat tetap tersimpan.';table.focus();}
      }catch(e){if(user===state.user&&ticket===sequence)$('wf-article-feedback').textContent=e.message;}
      finally{if(user===state.user&&ticket===sequence)$('wf-article-fields').disabled=false;}
      return;
    }
    reset();editing={...row};
    $('wf-article-code').value=row.code;$('wf-article-name').value=row.name;$('wf-article-kind').value=row.kind;$('wf-article-active').checked=!!row.active;
    $('wf-article-kind').disabled=true;linkChoices();
    $('wf-article-save').textContent=row.needs_code?'Buat kode & simpan':'Simpan perubahan barang';baseline=value();showEditor();
  });
  $('wf-article-kind').addEventListener('change',()=>{$('wf-article-link').value='';selectedLink=null;linkChoices();});
  $('wf-article-link').addEventListener('change',()=>{
    const row=rows.find(r=>r.needs_code&&String(r.production_item_id)===$('wf-article-link').value);
    selectedLink=row?{...row}:null;
    if(row){$('wf-article-name').value=row.name;$('wf-article-active').checked=!!row.active;}
    linkChoices();
  });
  $('wf-article-new').addEventListener('click',newArticle);$('wf-article-create').addEventListener('click',newArticle);
  $('wf-article-resume').addEventListener('click',showEditor);$('wf-article-close').addEventListener('click',()=>hideEditor());
  reset();
  $('wf-article-form').addEventListener('submit',async event=>{
    event.preventDefault();if(!admin()||$('wf-article-fields').disabled)return;
    const user=state.user,ticket=++sequence;
    const linkedId=$('wf-article-kind').value==='product'?Number($('wf-article-link').value)||null:null;
    const linked=editing?.production_item_id?editing:selectedLink;
    const payload={name:$('wf-article-name').value,kind:$('wf-article-kind').value,active:$('wf-article-active').checked,
      ...(!editing?.unit||editing.unit==='kg'?{unit:'kg'}:{}),
      ...(editing?.id?{id:editing.id,expected_version:editing.version}:{}),
      ...(linkedId?{production_item_id:linkedId,expected_item_updated:linked?.item_updated}:{})};
    $('wf-article-fields').disabled=true;
    try{
      const saved=await api('production/workflow/articles',{method:'POST',body:JSON.stringify(payload)});
      if(user!==state.user||ticket!==sequence)return;
      reset();hideEditor();$('wf-article-feedback').textContent=`Barang tersimpan dengan kode ${saved.code}. ${saved.kind==='product'?'Barang jadi tersedia di Produksi dan Telegram; ':''}Stok dan saldo awal tidak diubah.`;await onChange();
    }catch(e){if(user===state.user&&ticket===sequence)$('wf-article-feedback').textContent=e.message+' Periksa daftar sebelum mengulang.';}
    finally{if(user===state.user&&ticket===sequence)$('wf-article-fields').disabled=false;}
  });
  return {render,setKind,setOpeningReady:openings.setReady,clear(){openings.reset();currentKind='material';balances=[];++sequence;++movementSequence;selectedStock=null;$('wf-movements-panel').hidden=true;$('wf-movements').textContent='';rows=[];reset();hideEditor(false);$('wf-article-fields').disabled=false;table.reset();$('wf-stock-list').textContent='';}};
};

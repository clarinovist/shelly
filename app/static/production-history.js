'use strict';
// productionReporter:start — reporter labels shared by Riwayat (this file) and production.js.
(() => {
  const KIOSK_ACTOR = 'web:operator-produksi';
  const WEB_PREFIX = 'web:';
  const TELEGRAM_ACTOR = /^telegram:\S+ \((.+)\)$/;
  const PART_SEPARATOR = ' · ';
  const EMPTY_LABEL = '—';
  // Display only: stored reported_by values are unchanged. The channel comes from the value itself, never from the source field.
  const labelPart = part => {
    if (part === KIOSK_ACTOR) return 'Kiosk ruang produksi';
    if (part.startsWith(WEB_PREFIX)) return `Website · ${part.slice(WEB_PREFIX.length)}`;
    const telegram = TELEGRAM_ACTOR.exec(part);
    return telegram ? `Telegram · ${telegram[1]}` : part;
  };
  const label = raw => {
    const text = String(raw ?? '').trim();
    return text ? text.split(PART_SEPARATOR).map(labelPart).join(PART_SEPARATOR) : EMPTY_LABEL;
  };
  const cell = raw => `<span title="${esc(raw ?? '')}">${esc(label(raw))}</span>`;
  window.productionReporter = {label, cell};
})();
// productionReporter:end
(() => {
  let rows=[], applied=null, appliedLabel='', paging={offset:0,total:0,limit:25}, request=0, loading=false;
  let detail=null, trigger=null, auditRequest=0, auditPage={offset:0,total:0,limit:10}, cancelTarget=null, cancelBusy=false;
  const canWrite=()=>['admin','inventory'].includes(state.user?.role);
  const admin=()=>state.user?.role==='admin';
  const key=row=>row.entry_id!=null?`entry-${row.entry_id}`:String(row.start);
  const period=row=>`${window.productionPeriod(row.start,row.period_end).text} WIB`;
  const kind=row=>row.schedule_id?'Shift '+row.shift_number:'Per jam';
  const periodCell=row=>{
    const value=window.productionPeriod(row.start,row.period_end);
    return `${esc(value.primary)}<small>${esc(value.secondary)} · ${kind(row)}</small>`;
  };
  const itemText=items=>window.productionItems.itemText(items);
  const fallback=()=>document.querySelector('.section-button[data-section-target="production:history"]');
  const pages=listWorkspaces.pager(['production-history-pages-top','production-history-pages-bottom'],next=>{
    paging={...paging,...next};refresh();
  }, {hideSinglePage: true});
  const auditPages=listWorkspaces.pager(['production-audit-pages'],next=>{
    auditPage={...auditPage,...next};loadAudit();
  },{limit:10,sizes:[10],label:'perubahan'});
  function range(days) {
    const value=listWorkspaces.dayRange(days);
    $('production-history-start').value=value.start;$('production-history-end').value=value.end;
  }
  // Totals cover every matching report, not the page on screen; cancelled input is already left out.
  function renderTotals(totals) {
    const days=totals?.days||[], line=$('production-history-total');
    line.hidden=$('production-history-days').hidden=!days.length;
    const note=applied?.has('item_id')?' (seluruh item dalam laporan, bukan hanya item terpilih)':'';
    line.textContent=days.length?`Total ${num(totals.grams/1000,3)} kg dari ${totals.entries} laporan${note}`:'';
    $('production-history-days-list').innerHTML=days.map(d=>`<tr><th scope="row">${esc(d.day)}</th><td>${esc(d.entries)}</td><td>${num(d.grams/1000,3)}</td></tr>`).join('');
  }
  function apply() {
    applied=new URLSearchParams({start_day:$('production-history-start').value,end_day:$('production-history-end').value,status:$('production-history-status').value});
    for(const [id,name] of [['production-history-worker','operator_id'],['production-history-item','item_id']])if($(id).value)applied.set(name,$(id).value);
    appliedLabel=`${applied.get('start_day')} – ${applied.get('end_day')} WIB · `+['production-history-worker','production-history-item','production-history-status'].map(id=>$(id).selectedOptions[0]?.textContent||'Semua').join(' · ');
    paging.offset=0;renderTotals();refresh();
  }
  async function refresh() {
    if(!state.user||!applied)return;
    const generation=++request,user=state.user;loading=true;
    pages.update(paging,true);$('production-history-list').setAttribute('aria-busy','true');
    $('production-history-feedback').textContent='Memuat riwayat…';
    $('production-history-applied').textContent=appliedLabel;
    $('production-history-export').href='/shelly/api/production/history/export?'+applied;
    try {
      const query=new URLSearchParams(applied);query.set('limit',paging.limit);query.set('offset',paging.offset);
      const data=await api('production/history?'+query);
      if(generation!==request||state.user!==user)return;
      if(data.total>0&&paging.offset>=data.total){paging.offset=Math.floor((data.total-1)/paging.limit)*paging.limit;return refresh();}
      rows=data.rows;paging={offset:data.total?data.offset:0,total:data.total,limit:data.limit};
      $('production-history-list').innerHTML=rows.length?rows.map(row=>`<tr><th scope="row">${periodCell(row)}</th><td data-label="Operator">${esc(row.operator_name||'Belum tercatat')}</td><td data-label="Item">${row.items.length?esc(row.items[0].item_name)+(row.items.length>1?` <small>+${row.items.length-1} item</small>`:''):'Item belum tercatat'}</td><td data-label="Total kg">${num(row.grams/1000,3)}</td><td data-label="Status"><span class="badge ${row.status==='cancelled'?'warning':'live'}">${row.status==='cancelled'?'Dibatalkan':'Tersimpan'}</span></td><td data-label="Aksi"><button type="button" class="button" data-history-detail="${key(row)}" aria-label="Detail ${esc(kind(row))}, ${esc(row.operator_name||'laporan')}">Detail</button></td></tr>`).join(''):'<tr><td colspan="6" class="empty-state"><div class="empty-state-body">Belum ada laporan yang cocok. Ubah tanggal atau filter; laporan dibatalkan tetap tersedia melalui status Semua atau Dibatalkan.</div></td></tr>';
      renderTotals(data.totals);
      $('production-history-feedback').textContent='';
    } catch(error) {
      if(generation===request&&state.user===user){rows=[];$('production-history-list').textContent='';renderTotals();paging={...paging,total:0,offset:0};$('production-history-feedback').textContent=error.message;}
    } finally {if(generation===request&&state.user===user){loading=false;pages.update(paging);$('production-history-list').setAttribute('aria-busy','false');}}
  }
  async function open() {
    if(!state.user)return;
    if(!$('production-history-end').value)range(30);
    const user=state.user;
    try {
      const options=await api('production/history/options');if(user!==state.user)return;
      for(const [id,values] of [['production-history-worker',options.workers],['production-history-item',options.items]]){
        const selected=$(id).value;
        $(id).innerHTML=`<option value="">${id.endsWith('worker')?'Semua operator':'Semua item'}</option>`+values.map(r=>`<option value="${r.id}">${esc(r.name)}</option>`).join('');
        $(id).value=selected;
      }
      if(!applied)apply();else await refresh();
    }catch(error){if(user===state.user)$('production-history-feedback').textContent=error.message;}
  }
  function showDetail(row,button) {
    detail=row;trigger=button;++auditRequest;auditPage={offset:0,total:0,limit:10};auditPages.update(auditPage);
    $('production-detail-audit').hidden=true;$('production-detail-versions').textContent='';$('production-detail-feedback').textContent='';
    $('production-detail-content').innerHTML=`<p><strong>${esc(period(row))}</strong><br>${kind(row)} · ${row.entry_id!=null?'Input #'+row.entry_id:'Laporan lama'}</p><dl><dt>Operator</dt><dd>${esc(row.operator_name||'Belum tercatat')}</dd><dt>Total tercatat</dt><dd>${num(row.grams/1000,3)} kg</dd><dt>Status</dt><dd>${row.status==='cancelled'?'Dibatalkan · tidak masuk ringkasan produksi':'Tersimpan'}</dd><dt>Pelapor awal</dt><dd>${window.productionReporter.cell(row.reported_by)}</dd>${row.version>1?`<dt>Versi</dt><dd>${row.version}</dd>`:''}${row.created?`<dt>Waktu input</dt><dd>${date(row.created)} WIB</dd>`:''}</dl><h3>Rincian item</h3>${row.items.length?`<ul>${row.items.map(i=>`<li>${esc(i.item_name)}: ${num(i.grams/1000,3)} kg</li>`).join('')}</ul>`:'<p>Item belum tercatat</p>'}`;
    $('production-detail-actions').innerHTML=canWrite()?`<button type="button" class="button" data-history-audit="${key(row)}">Lihat audit</button>${row.status==='active'&&row.schedule_id?`<button type="button" class="button" data-history-edit="${key(row)}">Koreksi input</button>`:''}${row.status==='active'&&admin()?`<button type="button" class="button danger-button" data-history-cancel="${key(row)}">Batalkan input</button>`:''}`:'';
    $('production-detail-dialog').showModal();$('production-detail-close').focus();
  }
  async function loadAudit() {
    if(!detail||!canWrite()||!$('production-detail-dialog').open)return;
    const row=detail,user=state.user,generation=++auditRequest;
    $('production-detail-audit').hidden=false;$('production-detail-feedback').textContent='Memuat audit…';auditPages.update(auditPage,true);
    $('production-detail-versions').textContent='';
    try {
      const path=row.entry_id!=null?`production/shifts/entries/${row.entry_id}/audit?`:`production/audit?start=${row.start}&`;
      const data=await api(path+`limit=${auditPage.limit}&offset=${auditPage.offset}`);
      if(generation!==auditRequest||user!==state.user||detail!==row||!$('production-detail-dialog').open)return;
      auditPage={offset:data.offset,total:data.total,limit:data.limit};
      $('production-detail-versions').innerHTML=data.rows.map(r=>{const before=r.before_period?JSON.parse(r.before_period):null,after=r.after_period?JSON.parse(r.after_period):null,changed=before&&after&&(before.start!==after.start||before.end!==after.end);return `<article><strong>Versi ${r.version} · ${r.after_status==='cancelled'?'Dibatalkan':'Tersimpan'}</strong><p>${date(r.created)} WIB · ${esc(r.actor)}</p><p>${esc(r.reason||'Input awal')}</p>${changed?`<p>Periode: ${esc(window.productionPeriod(before.start,before.end).text)} WIB → ${esc(window.productionPeriod(after.start,after.end).text)} WIB</p>`:''}<p>Operator: ${esc(r.before_operator_name||'Belum tercatat')} → ${esc(r.after_operator_name||'Belum tercatat')}</p><p>${r.before_grams==null?'Input awal':num(r.before_grams/1000,3)+' kg'} → ${num(r.after_grams/1000,3)} kg</p><details><summary>Rincian perubahan item</summary><p>${esc(itemText(JSON.parse(r.before_items||'[]')))} → ${esc(itemText(JSON.parse(r.after_items||'[]')))}</p></details></article>`;}).join('');
      $('production-detail-feedback').textContent=data.total?'':'Belum ada perubahan tercatat.';
    }catch(error){if(generation===auditRequest&&user===state.user){auditPage={offset:0,total:0,limit:10};$('production-detail-versions').textContent='';$('production-detail-feedback').textContent=error.message;}}
    finally{if(generation===auditRequest&&user===state.user)auditPages.update(auditPage);}
  }
  $('production-history-list').addEventListener('click',event=>{
    const button=event.target.closest('[data-history-detail]');if(!button||loading)return;
    const row=rows.find(r=>key(r)===button.dataset.historyDetail);if(row)showDetail(row,button);
  });
  $('production-detail-close').addEventListener('click',()=>$('production-detail-dialog').close());
  $('production-detail-dialog').addEventListener('close',()=>{
    if($('production-detail-dialog').open)return;
    ++auditRequest;detail=null;$('production-detail-actions').textContent='';
    if(!$('production-cancel-dialog').open && fallback()?.getAttribute('aria-pressed')==='true')listWorkspaces.returnFocus(trigger,fallback());
  });
  $('production-detail-actions').addEventListener('click',event=>{
    if(!detail||!canWrite())return;
    if(event.target.closest('[data-history-audit]')){auditPage.offset=0;loadAudit();}
    if(event.target.closest('[data-history-edit]')){const row=detail;$('production-detail-dialog').close();window.productionPage.editRecord(row);}
    if(event.target.closest('[data-history-cancel]')){
      cancelTarget=detail;$('production-detail-dialog').close();
      $('production-cancel-form').reset();$('production-cancel-feedback').textContent='';
      $('production-cancel-context').textContent=`${period(cancelTarget)} · ${cancelTarget.operator_name||'Belum tercatat'} · ${num(cancelTarget.grams/1000,3)} kg · versi ${cancelTarget.version}\nPelapor awal: ${window.productionReporter.label(cancelTarget.reported_by)}\n${itemText(cancelTarget.items)}`;
      $('production-cancel-dialog').showModal();$('production-cancel-reason').focus();
    }
  });
  $('production-cancel-dialog').addEventListener('close',()=>{cancelTarget=null;listWorkspaces.returnFocus(trigger,fallback());});
  $('production-cancel-close').addEventListener('click',()=>$('production-cancel-dialog').close());
  $('production-cancel-form').addEventListener('submit',async event=>{
    event.preventDefault();if(!cancelTarget||cancelBusy||!admin())return;
    cancelBusy=true;const row=cancelTarget,user=state.user;$('production-cancel-submit').disabled=true;
    try{
      const path=row.entry_id!=null?`production/shifts/entries/${row.entry_id}/cancel`:`production/records/${row.start}/cancel`;
      await api(path,{method:'POST',body:JSON.stringify({expected_version:row.version,reason:$('production-cancel-reason').value})});
      if(user!==state.user)return;
      $('production-cancel-dialog').close();await refresh();await window.productionPage.refresh();
      if(user===state.user){listWorkspaces.returnFocus(null,fallback());toast('Input dibatalkan. Input lain, akun, dan akses tetap aktif.');}
    }catch(error){if(user===state.user)$('production-cancel-feedback').textContent=error.message;}
    finally{cancelBusy=false;$('production-cancel-submit').disabled=false;}
  });
  $('production-history-filter').addEventListener('submit',e=>{e.preventDefault();apply();});
  document.querySelectorAll('[data-history-days]').forEach(b=>b.addEventListener('click',()=>{range(Number(b.dataset.historyDays));apply();}));
  $('production-history-reset').addEventListener('click',()=>{$('production-history-filter').reset();range(30);apply();});
  document.addEventListener('click',e=>{if(e.target.closest('[data-section-target="production:history"]'))open();});
  window.productionHistory={open,refresh,reset(){
    ++request;++auditRequest;rows=[];applied=null;appliedLabel='';paging={offset:0,total:0,limit:25};loading=false;detail=null;cancelTarget=null;trigger=null;
    auditPage={offset:0,total:0,limit:10};auditPages.update(auditPage);
    $('production-detail-dialog').close();$('production-cancel-dialog').close();
    $('production-history-filter').reset();$('production-history-filters').open=false;
    $('production-history-export').href='/shelly/api/production/history/export';$('production-history-list').setAttribute('aria-busy','false');
    $('production-detail-audit').hidden=true;$('production-detail-feedback').textContent='';
    $('production-cancel-context').textContent='';$('production-cancel-feedback').textContent='';
    renderTotals();$('production-history-days').open=false;
    for(const id of ['production-history-list','production-history-applied','production-history-feedback','production-detail-content','production-detail-actions','production-detail-versions'])$(id).textContent='';
    pages.update(paging);
  }};
})();
// productionRules:start — target & nilai shift di Produksi → Pengaturan produksi.
// Di berkas ini karena rilis cepat menolak berkas runtime baru, dan production.js sudah mendekati 800 baris.
(() => {
  const form = $('production-rules-form');
  const panel = $('production-rules-panel');
  const fields = () => [...form.querySelectorAll('input[name]')];
  const isAdmin = () => state.user?.role === 'admin';
  // baseline null = belum termuat: isian terkunci, sehingga kolom kosong tidak pernah menghapus nilai tersimpan.
  let baseline = null, pending = false, ticket = 0;
  const isDirty = () => !!baseline && fields().some(input => settingsFieldValue(input) !== baseline[input.name]);
  const isCurrent = (current, user) => current === ticket && state.user === user;
  const say = message => { $('production-rules-feedback').textContent = message; };
  function render() {
    const locked = !baseline || pending;
    $('production-rules-fields').disabled = locked;
    $('production-rules-save').disabled = locked;
    $('production-rules-reset').hidden = !isDirty();
    $('production-rules-reset').disabled = pending;
    syncLeaveWarning();
  }
  function fill(config) {
    for (const input of fields()) input.value = config[input.name] ?? '';
    baseline = Object.fromEntries(fields().map(input => [input.name, settingsFieldValue(input)]));
  }
  async function load() {
    const current = ++ticket, user = state.user;
    baseline = null; pending = true; render(); say('Memuat target & nilai…');
    try {
      const config = await api('settings');
      if (!isCurrent(current, user)) return;
      fill(config); say('');
    } catch (error) {
      if (isCurrent(current, user)) say(`Gagal memuat: ${error.message} Tutup lalu buka lagi panel ini untuk mencoba ulang.`);
    } finally {
      if (current === ticket) { pending = false; render(); }
    }
  }
  const payload = () => Object.fromEntries(fields().map(input => [input.name,
    input.value === '' ? null : input.type === 'number' ? Number(input.value) : input.value]));
  // PUT mewajibkan site_name, jadi ambil yang terbaru tepat sebelum menyimpan.
  async function put(values, isStale) {
    const latest = await api('settings');
    if (isStale()) return null;
    return api('settings', {method:'PUT', body:JSON.stringify({site_name:latest.site_name, ...values})});
  }
  async function save(event) {
    event.preventDefault();
    if (pending || !baseline || !isAdmin()) return;
    const invalid = form.querySelector('input:invalid');
    if (invalid) { invalid.focus(); invalid.reportValidity(); return; }
    const values = payload(), current = ++ticket, user = state.user;
    const isStale = () => !isCurrent(current, user);
    pending = true; render(); say('Menyimpan…');
    try {
      const saved = await put(values, isStale);
      if (isStale()) return;
      fill(saved); say('Target & nilai shift tersimpan.'); toast('Target & nilai shift tersimpan.');
      refresh();
    } catch (error) {
      if (!isStale()) { say(error.message); toast(error.message, true); }
    } finally {
      if (current === ticket) { pending = false; render(); }
    }
  }
  function restore() {
    for (const input of fields()) input.value = baseline[input.name];
    say(''); render();
  }
  function noteDirty() {
    render();
    if (isDirty()) say(SETTINGS_DIRTY_NOTE);
    else if ($('production-rules-feedback').textContent === SETTINGS_DIRTY_NOTE) say('');
  }
  function openFromSettings() {
    // Tidak ditunggu: cek perubahan, gulir, dan tombol admin goPage selesai sebelum permintaan pertamanya.
    goPage('production');
    if (state.page !== 'production') return; // Admin memilih tetap di Pengaturan.
    selectSection('production', 'manage');
    panel.open = true;
    panel.querySelector('summary').focus({preventScroll:true});
    panel.scrollIntoView({block:'start'});
  }
  function reset() {
    ++ticket; pending = false; baseline = null;
    form.reset(); panel.open = false; say(''); render();
  }
  form.addEventListener('input', noteDirty);
  form.addEventListener('submit', save);
  $('production-rules-reset').addEventListener('click', () => { restore(); say('Perubahan dibatalkan.'); });
  $('production-rules-link').addEventListener('click', openFromSettings);
  // Muat saat dibuka, kecuali ada isian yang belum disimpan.
  panel.addEventListener('toggle', () => { if (panel.open && isAdmin() && !pending && !isDirty()) load(); });
  window.productionRules = {isDirty, restore, reset};
})();
// productionRules:end

'use strict';
(() => {
  let applied = new URLSearchParams({status:'active'}), paging = {offset:0,total:0,limit:25}, request = 0;
  const pages = listWorkspaces.pager(['alert-pages-top','alert-pages-bottom'], next=>{
    paging={...paging,...next}; refresh();
  },{label:'kejadian',hideSinglePage:true});
  function summary() {
    const labels={active:'Aktif',all:'Semua status',resolved:'Pulih'};
    $('alert-applied').textContent = `${labels[applied.get('status')]} · ${applied.get('start_day')||'Awal pencatatan'} – ${applied.get('end_day')||'sekarang'} · ${applied.get('kind')||'Semua jenis'}`;
    document.querySelectorAll('[data-alert-mode]').forEach(b=>{
      const selected=b.dataset.alertMode===applied.get('status')&&!applied.has('start_day')&&!applied.has('end_day')&&!applied.has('kind');
      b.setAttribute('aria-pressed',String(selected)); b.classList.toggle('primary',selected);
    });
  }
  async function refresh() {
    if(!state.user)return;
    const generation=++request,user=state.user;
    pages.update(paging,true); $('alert-list').setAttribute('aria-busy','true'); $('alert-feedback').textContent='Memuat notifikasi…';
    try {
      const query=new URLSearchParams(applied); query.set('limit',paging.limit); query.set('offset',paging.offset);
      const data=await api('alerts/history?'+query);
      if(generation!==request||user!==state.user)return;
      paging={offset:data.offset,total:data.total,limit:data.limit};
      $('active-alert-number').textContent=data.active_total;
      $('alert-list').innerHTML=data.rows.length ? data.rows.map(a=>`<tr><th scope="row">${date(a.opened,{year:'numeric'})}<small>${a.device==='account'?'Seluruh meter':'Meter …'+esc(a.device.slice(-6))}</small></th><td>${esc(a.message)}<small>${a.delivery_error?esc(a.delivery_error):a.notified?'Terkirim ke Telegram':'Tercatat di dashboard'}</small></td><td><span class="badge ${a.resolved==null?'warning':'neutral'}">${a.resolved==null?'Aktif':'Pulih'}</span>${a.resolved!=null?`<small>${date(a.resolved)} WIB</small>`:''}</td><td>${a.acknowledged?'Sudah ditinjau':user.role==='admin'?`<button class="button" type="button" data-ack="${a.id}">Tandai ditinjau</button>`:'Belum ditinjau'}</td></tr>`).join(''):'<tr><td colspan="4" class="empty-state"><div class="empty-state-body">Tidak ada notifikasi sesuai filter. Pilih Riwayat semua kejadian untuk menelusuri kejadian lain.</div></td></tr>';
      $('alert-feedback').textContent=''; summary();
    } catch(error) {
      if(generation===request&&user===state.user){$('alert-list').textContent='';$('alert-feedback').textContent=error.message;paging={...paging,total:0,offset:0};}
    } finally {if(generation===request&&user===state.user){pages.update(paging);$('alert-list').setAttribute('aria-busy','false');}}
  }
  function apply(query) {applied=query;paging.offset=0;summary();refresh();}
  function mode(status) {
    $('alert-filter').reset();$('alert-status').value=status;
    apply(new URLSearchParams({status}));
  }
  document.querySelectorAll('[data-alert-mode]').forEach(b=>b.addEventListener('click',()=>mode(b.dataset.alertMode)));
  $('alert-reset').addEventListener('click',()=>mode('active'));
  $('alert-filter').addEventListener('submit',event=>{
    event.preventDefault();
    const query=new URLSearchParams({status:$('alert-status').value});
    for(const [field,key] of [['alert-start','start_day'],['alert-end','end_day'],['alert-kind','kind']])if($(field).value)query.set(key,$(field).value);
    apply(query);
  });
  $('alert-list').addEventListener('click',async event=>{
    const button=event.target.closest('[data-ack]');if(!button||state.user?.role!=='admin')return;
    const user=state.user;button.disabled=true;
    try{await api(`alerts/${button.dataset.ack}/ack`,{method:'POST'});if(user!==state.user)return;toast('Notifikasi ditandai sudah ditinjau.');await refresh();}
    catch(error){if(user===state.user){toast(error.message,true);button.disabled=false;}}
  });
  window.alertsPage={refresh,reset(){++request;$('telegram-status').hidden=true;applied=new URLSearchParams({status:'active'});paging={offset:0,total:0,limit:25};pages.update(paging);$('alert-filter').reset();$('alert-filters').open=false;$('alert-list').textContent='';$('alert-list').setAttribute('aria-busy','false');$('alert-feedback').textContent='';summary();}};
})();

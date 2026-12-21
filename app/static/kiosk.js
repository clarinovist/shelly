'use strict';
(() => {
  const $ = id => document.getElementById(id);
  let user = null, data = null, selectedWorker = null, selectedItem = null, selectedPeriodStart = null, reviewedPeriodStart = null;
  let requestKey = null, saving = false, uncertain = false;
  let historyRows = [], historyOffset = 0, historyTotal = 0, correctionTarget = null;
  const esc = value => String(value ?? '').replace(/[&<>"']/g, char => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]));
  const newKey = () => 'kiosk:' + Array.from(crypto.getRandomValues(new Uint8Array(16)), byte => byte.toString(16).padStart(2,'0')).join('');
  const kg = grams => new Intl.NumberFormat('id-ID', {maximumFractionDigits:3}).format(grams / 1000);
  const clock = stamp => new Intl.DateTimeFormat('id-ID', {timeZone:'Asia/Jakarta',hour:'2-digit',minute:'2-digit',hourCycle:'h23'}).format(new Date(stamp*1000));
  const day = stamp => new Intl.DateTimeFormat('id-ID', {timeZone:'Asia/Jakarta',day:'2-digit',month:'short',year:'numeric'}).format(new Date(stamp*1000));
  function periodLabel(period) {
    if(!period)return 'Tidak ada shift berjalan';
    const end=period.end??period.period_end;
    return `${day(period.start)} · Shift ${period.shift_number} · ${clock(period.start)}–${clock(end)} WIB`;
  }
  async function api(path, options={}) {
    const headers = {...(options.method && options.method!=='GET' ? {'Content-Type':'application/json'} : {}), ...(user ? {'X-CSRF-Token':user.csrf} : {})};
    const response = await fetch('/shelly/api/'+path, {...options,headers,credentials:'same-origin',signal:AbortSignal.timeout(25000)});
    const payload = await response.json();
    if(!response.ok) {
      if(response.status===401 && path!=='kiosk/login') showLogin();
      const detail=Array.isArray(payload.detail)?payload.detail.map(error=>error.msg).join(' · '):payload.detail;
      throw Object.assign(new Error(detail||'Permintaan gagal. Coba lagi.'),{status:response.status});
    }
    return payload;
  }
  function showLogin(message='') {
    user=null;data=null;$('kiosk-app').hidden=true;$('kiosk-login').hidden=false;$('kiosk-logout').hidden=true;
    $('kiosk-history').hidden=true;$('kiosk-entry').hidden=false;$('kiosk-review-panel').hidden=true;$('kiosk-success').hidden=true;
    $('kiosk-login-error').textContent=message;$('kiosk-password').value='';document.title='Masuk — Kiosk Produksi';
  }
  function showApp() {
    $('kiosk-login').hidden=true;$('kiosk-app').hidden=false;$('kiosk-logout').hidden=false;document.title='Kiosk Produksi — Shelly';
  }
  function choice(container, rows, selected, label, handler) {
    container.innerHTML=rows.length ? rows.map(row=>`<button class="choice" type="button" aria-pressed="${row.id===selected}" data-choice="${row.id}">${esc(row.name)}</button>`).join('') : `<p class="empty">Tidak ada ${esc(label)} aktif. Hubungi supervisor.</p>`;
    container.querySelectorAll('[data-choice]').forEach(button=>button.addEventListener('click',()=>handler(Number(button.dataset.choice))));
  }
  function renderChoices() {
    choice($('kiosk-workers'),data?.workers||[],selectedWorker,'operator',id=>{selectedWorker=id;renderChoices();clearEntryError();});
    choice($('kiosk-items'),data?.items||[],selectedItem,'barang jadi',id=>{selectedItem=id;renderChoices();clearEntryError();});
  }
  function renderRecent(rows=data?.recent||[]) {
    $('kiosk-recent').innerHTML=rows.length ? rows.map(row=>`<li><strong>Input #${row.id} · ${kg(row.grams)} kg</strong><span>${esc(row.operator_name)} · ${esc(row.items[0]?.item_name||'Barang tidak tersedia')} · ${clock(row.created)} WIB${row.status==='cancelled'?' · Dibatalkan':''}</span></li>`).join('') : '<li class="empty">Belum ada input kiosk.</li>';
  }
  function renderHistory() {
    $('kiosk-history-list').innerHTML=historyRows.length ? historyRows.map(row=>`<article class="room-history-row"><div><strong>Input #${row.id} · ${kg(row.grams)} kg</strong><p>${esc(row.operator_name)} · ${esc(row.items[0]?.item_name||'Barang tidak tersedia')} · ${periodLabel(row)}</p><span class="${row.status==='cancelled'?'error':'support'}">${row.status==='cancelled'?'Dibatalkan':'Tersimpan · versi '+row.version}</span></div><div class="room-history-actions">${row.status==='active'?`<button type="button" data-correct-entry="${row.id}">Koreksi</button>`:''}</div></article>`).join('') : '<p class="empty">Belum ada input dari Ruang Produksi.</p>';
    $('kiosk-history-more').hidden=historyRows.length>=historyTotal;
  }
  async function loadHistory(reset=false) {
    if(reset){historyRows=[];historyOffset=0;historyTotal=0;}
    $('kiosk-history-feedback').textContent='Memuat riwayat…';
    try{const result=await api(`production/kiosk/history?limit=25&offset=${historyOffset}`);historyRows.push(...result.rows);historyOffset=historyRows.length;historyTotal=result.total;renderHistory();$('kiosk-history-feedback').textContent='';}
    catch(error){$('kiosk-history-feedback').textContent=error.message;}
  }
  function clearEntryError() {$('kiosk-entry-error').textContent='';}
  const selectedPeriod = () => (data?.periods||[]).find(period=>period.start===selectedPeriodStart)||data?.period||null;
  function selectPeriod(start) {
    selectedPeriodStart=start;renderState();clearEntryError();
  }
  function renderPeriods(period) {
    const periods=data?.periods||[];$('kiosk-period-choice').hidden=periods.length<2;
    $('kiosk-periods').innerHTML=periods.map(row=>`<button type="button" aria-pressed="${row.start===period?.start}" data-period-start="${row.start}" ${reviewedPeriodStart!==null?'disabled':''}>${row.late_entry?'Shift sebelumnya':'Shift berjalan'}<span>${esc(periodLabel(row))}</span></button>`).join('');
    $('kiosk-periods').querySelectorAll('[data-period-start]').forEach(button=>button.addEventListener('click',()=>selectPeriod(Number(button.dataset.periodStart))));
  }
  function renderState() {
    const period=selectedPeriod();
    $('kiosk-shift').textContent=periodLabel(period);
    $('kiosk-total').textContent=period ? `${kg(period.total_grams||0)} kg` : '— kg';
    $('kiosk-late-warning').hidden=!period?.late_entry;
    renderPeriods(period);
    const ready=!!period && data.workers.length>0 && data.items.length>0;
    $('kiosk-review').disabled=!ready;
    $('kiosk-state-error').hidden=ready;
    $('kiosk-state-error').textContent=!data?.period?'Tidak ada shift yang sedang berjalan. Kiosk tidak dapat menyimpan input.':!data.workers.length?'Tidak ada operator aktif. Hubungi supervisor.':!data.items.length?'Tidak ada barang jadi aktif. Hubungi supervisor.':'';
    renderChoices();renderRecent();
  }
  async function loadState({preserve=true}={}) {
    const previousWorker=selectedWorker,previousItem=selectedItem,previousPeriod=selectedPeriodStart,previousCurrent=data?.period?.start;
    const next=await api('production/kiosk/state');
    data=next;
    const preserveExplicit=preserve&&previousPeriod!==previousCurrent&&next.periods?.some(row=>row.start===previousPeriod);
    selectedPeriodStart=preserveExplicit?previousPeriod:next.period?.start??null;
    selectedWorker=preserve&&next.workers.some(row=>row.id===previousWorker)?previousWorker:next.workers.length===1?next.workers[0].id:null;
    selectedItem=preserve&&next.items.some(row=>row.id===previousItem)?previousItem:next.items.length===1?next.items[0].id:null;
    renderState();
  }
  function resetDraft({keepWorker=true}={}) {
    if(!keepWorker)selectedWorker=null;selectedItem=data?.items.length===1?data.items[0].id:null;selectedPeriodStart=data?.period?.start??null;reviewedPeriodStart=null;$('kiosk-kg').value='';
    requestKey=newKey();uncertain=false;$('kiosk-review').textContent='Tinjau & simpan';$('kiosk-entry-error').textContent='';$('kiosk-save-error').textContent='';
    $('kiosk-review-panel').hidden=true;$('kiosk-success').hidden=true;$('kiosk-entry').hidden=false;renderChoices();
  }
  function validateDraft() {
    const value=$('kiosk-kg').value.trim();
    if(!selectedWorker)throw new Error('Pilih operator produksi.');
    if(!selectedItem)throw new Error('Pilih satu barang jadi.');
    if(!/^\d{1,7}(?:[.,]\d{1,3})?$/.test(value)||Number(value.replace(',','.'))>1000000)throw new Error('Kg harus 0–1.000.000, maksimal 3 desimal, tanpa pemisah ribuan.');
    return value;
  }
  $('kiosk-login-form').addEventListener('submit',async event=>{
    event.preventDefault();$('kiosk-login-error').textContent='';const button=event.currentTarget.querySelector('button');button.disabled=true;
    try{user=await api('kiosk/login',{method:'POST',body:JSON.stringify({username:$('kiosk-username').value,password:$('kiosk-password').value})});showApp();await loadState({preserve:false});resetDraft({keepWorker:false});}
    catch(error){showLogin(error.message);}
    finally{button.disabled=false;}
  });
  $('kiosk-review').addEventListener('click',()=>{
    clearEntryError();try{
      const value=validateDraft(),worker=data.workers.find(row=>row.id===selectedWorker),item=data.items.find(row=>row.id===selectedItem),period=selectedPeriod();
      reviewedPeriodStart=period.start;$('review-operator').textContent=worker.name;$('review-item').textContent=item.name;$('review-kg').textContent=`${value.replace('.',',')} kg`;$('review-period').textContent=periodLabel(period);$('review-late-warning').hidden=!period.late_entry;
      $('kiosk-entry').hidden=true;$('kiosk-review-panel').hidden=false;renderPeriods(period);$('kiosk-save').focus();
    }catch(error){$('kiosk-entry-error').textContent=error.message;}
  });
  $('kiosk-back').addEventListener('click',()=>{reviewedPeriodStart=null;$('kiosk-review-panel').hidden=true;$('kiosk-entry').hidden=false;renderPeriods(selectedPeriod());$('kiosk-review').focus();});
  $('kiosk-save').addEventListener('click',async()=>{
    if(saving)return;let value;try{value=validateDraft();}catch(error){$('kiosk-save-error').textContent=error.message;return;}
    saving=true;$('kiosk-save').disabled=true;$('kiosk-back').disabled=true;$('kiosk-save-error').textContent='';
    try{
      const period=(data?.periods||[]).find(row=>row.start===reviewedPeriodStart);
      if(!period)throw new Error('Periode yang ditinjau tidak tersedia. Kembali dan muat ulang kiosk.');
      const receipt=await api('production/kiosk/entries',{method:'POST',body:JSON.stringify({schedule_id:period.schedule_id,shift_number:period.shift_number,period_start:period.start,late_entry:period.late_entry,operator_id:selectedWorker,item_id:selectedItem,kg:value,request_key:requestKey})});
      const item=data.items.find(row=>row.id===selectedItem);uncertain=false;reviewedPeriodStart=null;await loadState();
      $('success-title').textContent=`Input #${receipt.id} · ${kg(receipt.grams)} kg`;$('success-detail').textContent=`${receipt.operator_name} · ${item?.name||receipt.items[0]?.item_name} · ${periodLabel(receipt)}`;
      $('kiosk-review-panel').hidden=true;$('kiosk-success').hidden=false;$('kiosk-success').focus();
    }catch(error){
      uncertain=!error.status;$('kiosk-save-error').textContent=error.message+(uncertain?' Jangan ubah data. Tekan Konfirmasi & simpan lagi dengan draf yang sama, atau periksa 5 input terakhir.':'');
      $('kiosk-back').disabled=uncertain;
      if(uncertain){$('kiosk-save').textContent='Coba simpan kembali';try{const recent=await api('production/kiosk/recent');data.recent=recent.rows;renderRecent();}catch(_) {}}
    }finally{saving=false;$('kiosk-save').disabled=false;if(!uncertain)$('kiosk-back').disabled=false;}
  });
  $('kiosk-next').addEventListener('click',()=>{resetDraft();$('kiosk-kg').focus();});
  $('kiosk-refresh').addEventListener('click',async()=>{const button=$('kiosk-refresh');button.disabled=true;try{await loadState();}catch(error){$('kiosk-state-error').hidden=false;$('kiosk-state-error').textContent=error.message;}finally{button.disabled=false;}});
  $('kiosk-history-open').addEventListener('click',async()=>{$('kiosk-entry').hidden=true;$('kiosk-history').hidden=false;await loadHistory(true);$('kiosk-history-close').focus();});
  $('kiosk-history-close').addEventListener('click',()=>{$('kiosk-history').hidden=true;$('kiosk-entry').hidden=false;$('kiosk-history-open').focus();});
  $('kiosk-history-more').addEventListener('click',()=>loadHistory());
  $('kiosk-history-list').addEventListener('click',event=>{const button=event.target.closest('[data-correct-entry]');if(!button)return;correctionTarget=historyRows.find(row=>row.id===Number(button.dataset.correctEntry));if(!correctionTarget)return;$('kiosk-correction-form').reset();$('kiosk-correction-kg').value=String(correctionTarget.grams/1000);$('kiosk-correction-title').textContent=`Koreksi input #${correctionTarget.id}`;$('kiosk-correction-context').textContent=`${correctionTarget.operator_name} · ${correctionTarget.items[0]?.item_name||'Barang'} · versi ${correctionTarget.version}`;$('kiosk-correction-feedback').textContent='';$('kiosk-correction').showModal();$('kiosk-correction-kg').focus();});
  $('kiosk-correction-close').addEventListener('click',()=>$('kiosk-correction').close());
  $('kiosk-correction-form').addEventListener('submit',async event=>{event.preventDefault();if(!correctionTarget)return;const button=$('kiosk-correction-save');button.disabled=true;$('kiosk-correction-feedback').textContent='';try{await api(`production/kiosk/entries/${correctionTarget.id}`,{method:'PUT',body:JSON.stringify({kg:$('kiosk-correction-kg').value,expected_version:correctionTarget.version,reason:$('kiosk-correction-reason').value})});$('kiosk-correction').close();correctionTarget=null;await loadState();await loadHistory(true);$('kiosk-history-feedback').textContent='Koreksi tersimpan dan tercatat di audit.';}catch(error){$('kiosk-correction-feedback').textContent=error.message;}finally{button.disabled=false;}});
  $('kiosk-logout').addEventListener('click',async()=>{try{if(user)await api('kiosk/logout',{method:'POST',body:'{}'});}finally{$('kiosk-correction').close();showLogin();}});
  function network(){const online=navigator.onLine;$('network-dot').classList.toggle('offline',!online);$('network-label').textContent=online?'Online':'Offline';}
  addEventListener('online',network);addEventListener('offline',network);network();
  (async()=>{try{user=await api('kiosk/me');showApp();await loadState({preserve:false});resetDraft({keepWorker:false});}catch(_){showLogin();}})();
})();

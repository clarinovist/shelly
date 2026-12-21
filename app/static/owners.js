'use strict';
(() => {
  let entries = [], contacts = [], editing = null, busy = false, request = 0;
  const ownerStatus = o => !o.telegram_id ? 'draft' : !o.ready ? 'unverified' : o.active ? 'active' : 'inactive';
  const statusLabels = {draft:'Draf — menunggu ID',unverified:'Perlu verifikasi',active:'Owner aktif',inactive:'Owner nonaktif'};
  const table = adminTables.create('owners-list', {
    label:'Owner Telegram',columns:['Owner / ID Telegram','Status','Aksi'],
    search:o=>`${o.name} ${o.username} ${o.telegram_id||''}`,status:ownerStatus,
    filters:Object.entries(statusLabels),empty:'Belum ada owner terdaftar. Penerima chat ID lama tetap berlaku jika belum dikelola di sini.',
    cells:o=>[`<strong>${esc(o.name)}</strong>${o.username?`<small>@${esc(o.username)}</small>`:''}<small>ID: ${esc(o.telegram_id||'Belum diisi')}</small>`, `<span class="badge ${o.active&&o.ready?'live':'neutral'}">${statusLabels[ownerStatus(o)]}</span>`, `<div class="admin-row-actions"><button class="button" type="button" data-owner-edit="${o.id}" aria-label="Ubah owner ${esc(o.name)}">Ubah</button>${o.active&&o.ready?`<button class="button" type="button" data-owner-test="${o.id}" aria-label="Kirim pesan tes ke ${esc(o.name)}">Tes pesan</button>`:''}</div>`],
  });
  function reset() {
    editing = null; $('owners-form').reset(); $('owner-feedback').textContent = '';
    $('owner-save').textContent = 'Simpan owner';
  }
  const editor = adminTables.editor('owner-editor', {title:'+ Tambah owner',field:'owner-name',cancel:'owner-reset',reset});
  async function load() {
    const user=state.user, current=++request;
    if (user?.role !== 'admin') { $('owners-panel').hidden = true; return; }
    $('owners-panel').hidden = false;
    const data = await api('owners');
    if (state.user !== user || current !== request) return;
    entries = data.owners; contacts = data.contacts;
    $('owners-status').textContent = `${data.effective_recipients} tujuan siap · Alarm ${data.notifications_enabled ? 'aktif' : 'nonaktif'} · Penerima ID ${data.receiver_enabled ? 'aktif' : 'nonaktif'}. `;
    const selected=$('owner-candidate').value;
    $('owner-candidate').innerHTML = '<option value="">Pilih akun atau isi ID secara manual</option>' + contacts.map(c => `<option value="${esc(c.telegram_id)}">${esc(c.name)} ${c.username ? '@'+esc(c.username) : ''} · ${esc(c.telegram_id)}</option>`).join('');
    $('owner-candidate').value=selected;
    table.set(entries);
  }
  window.ownersPage = { load, reset() { ++request;reset();entries=[];contacts=[];table.reset();$('owner-candidate').innerHTML='<option value="">Pilih akun atau isi ID secara manual</option>';$('owners-status').textContent='';$('owners-panel').hidden=true;editor.close(false); } };
  $('owners-form').addEventListener('focusin', () => { $('toast').hidden = true; });
  $('owners-refresh').addEventListener('click',async()=>{const user=state.user;try{await load();if(state.user===user)toast('Daftar owner diperbarui.');}catch(e){if(state.user===user)toast(e.message,true);}});
  $('owner-candidate').addEventListener('change',()=>{
    const c=contacts.find(c=>c.telegram_id===$('owner-candidate').value);if(!c)return;
    $('owner-telegram-id').value=c.telegram_id;
    if(!$('owner-name').value)$('owner-name').value=c.name;
    // Keep intended username to let server detect selecting the wrong person.
    if(!$('owner-username').value)$('owner-username').value=c.username;
    $('owner-confirm').checked=false;
  });
  for(const id of ['owner-telegram-id','owner-username'])$(id).addEventListener('input',()=>{$('owner-confirm').checked=false;});
  $('owners-list').addEventListener('click',async e=>{
    if(state.user?.role!=='admin'||busy)return;
    const edit=e.target.closest('[data-owner-edit]'), test=e.target.closest('[data-owner-test]');
    if(edit){
      const o=entries.find(o=>o.id===Number(edit.dataset.ownerEdit));if(!o)return;
      reset();editing=o;$('owner-name').value=o.name;$('owner-username').value=o.username;$('owner-telegram-id').value=o.telegram_id||'';$('owner-active').checked=!!o.active;$('owner-save').textContent='Simpan perubahan owner';editor.open('Ubah owner');
    }
    if(test&&confirm('Kirim satu pesan tes ke owner ini?')){
      const user=state.user;test.disabled=true;busy=true;
      try{await api(`owners/${test.dataset.ownerTest}/test`,{method:'POST'});if(state.user===user)toast('Pesan tes berhasil dikirim.');}
      catch(e){if(state.user===user)toast(e.message,true);}finally{test.disabled=false;busy=false;}
    }
  });
  $('owners-form').addEventListener('submit',async e=>{
    e.preventDefault();if(busy)return;
    const user=state.user;busy=true;$('owner-save').disabled=true;editor.busy(true);
    try{
      const body={id:editing?.id||null,expected_updated:editing?.updated||null,name:$('owner-name').value,username:$('owner-username').value,telegram_id:$('owner-telegram-id').value.trim()||null,active:$('owner-active').checked,confirm_identity:$('owner-confirm').checked};
      await api('owners',{method:'PUT',body:JSON.stringify(body)});if(state.user!==user)return;
      reset();await load();if(state.user!==user)return;
      editor.close();$('owner-feedback').textContent='Owner tersimpan. Tidak ada akses operator yang diberikan.';toast('Owner tersimpan.');
    }catch(error){if(state.user===user){$('owner-feedback').textContent=error.message;toast(error.message,true);}}
    finally{busy=false;$('owner-save').disabled=false;editor.busy(false);}
  });
})();

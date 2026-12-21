'use strict';
window.createInventoryOpenings=function(refresh){
  let current=null,ticket=0,historyTicket=0,busy=false,trigger=null,available=false;
  const pages=listWorkspaces.pager(['wf-opening-pages'],p=>history(p),{label:'saldo awal',limit:10,sizes:[10],hideSinglePage:true});
  async function history(p={limit:10,offset:0}){
    const user=state.user,serial=ticket,historySerial=++historyTicket,id=current?.id;if(!id)return;
    try{
      const data=await api(`production/workflow/articles/${id}/opening-history?`+new URLSearchParams(p));
      if(user!==state.user||serial!==ticket||historySerial!==historyTicket||!$('wf-opening-dialog').open)return;
      $('wf-opening-history').innerHTML=data.rows.map(r=>`<article><strong>${esc(r.after_value.opening_quantity)} kg · ${esc(r.after_value.opening_day)}</strong><p>${esc(r.after_value.opening_reason)} · ${esc(r.actor)} · ${esc(date(r.created))}</p></article>`).join('')||'Belum ada saldo awal bertanggal.';pages.update(data);
    }catch(e){if(user===state.user&&serial===ticket&&historySerial===historyTicket)$('wf-opening-history').textContent=e.message;}
  }
  function open(row,button){
    current={...row};trigger=button;++ticket;$('wf-opening-title').textContent='Saldo awal · '+row.name;
    $('wf-opening-current').textContent=`${row.opening_quantity??'Belum diketahui'} ${row.unit||'(satuan belum diketahui)'} · mulai ${row.opening_day||'belum ditentukan'}`;
    $('wf-opening-form').reset();$('wf-opening-day').value=row.opening_day||'';$('wf-opening-quantity').value=row.opening_quantity??'';
    $('wf-opening-form').hidden=state.user?.role!=='admin';$('wf-opening-fields').disabled=!available;
    $('wf-opening-feedback').textContent=available?'Saldo awal hanya dapat diubah sebelum ada mutasi stok.':'Fitur saldo awal belum disiapkan melalui migrasi yang disetujui.';
    $('wf-opening-history').textContent='Memuat riwayat…';pages.update({total:0,offset:0,limit:10});$('wf-opening-dialog').showModal();history();
  }
  $('wf-opening-form').addEventListener('submit',async event=>{
    event.preventDefault();if(busy||!available||!current||state.user?.role!=='admin')return;
    if(!confirm('Simpan saldo fisik sebelum transaksi pada tanggal mulai ini? Jangan masukkan kembali transaksi yang sudah tercakup dalam saldo.'))return;
    const user=state.user,serial=ticket,row=current;busy=true;$('wf-opening-fields').disabled=true;
    try{
      const saved=await api(`production/workflow/articles/${row.id}/opening`,{method:'PUT',body:JSON.stringify({expected_version:row.version,day:$('wf-opening-day').value,quantity:$('wf-opening-quantity').value,reason:$('wf-opening-reason').value})});
      if(user!==state.user||serial!==ticket)return;
      current={...row,...saved};$('wf-opening-current').textContent=`${saved.opening_quantity} kg · mulai ${saved.opening_day}`;$('wf-opening-feedback').textContent='Saldo awal tersimpan dan diaudit. Pembukuan tidak diaktifkan oleh tindakan ini.';
      await history();await refresh();
    }catch(e){if(user===state.user&&serial===ticket)$('wf-opening-feedback').textContent=e.message+' Jika respons belum pasti, tutup lalu buka kembali untuk memeriksa saldo dan riwayat sebelum mengulang.';}
    finally{if(user===state.user&&serial===ticket){busy=false;$('wf-opening-fields').disabled=!available;}}
  });
  $('wf-opening-close').addEventListener('click',()=>{if(!busy)$('wf-opening-dialog').close();});
  $('wf-opening-dialog').addEventListener('cancel',event=>{if(busy)event.preventDefault();});
  $('wf-opening-dialog').addEventListener('close',()=>{++ticket;current=null;if(state.user)listWorkspaces.returnFocus(trigger,$('wf-refresh'));});
  return {open,setReady(value){available=value;},reset(){++ticket;busy=false;current=null;available=false;trigger=null;if($('wf-opening-dialog').open)$('wf-opening-dialog').close();$('wf-opening-history').textContent='';$('wf-opening-feedback').textContent='';}};
};

'use strict';
window.workflowList = {
  render(data){
    const amount=l=>l.role==='adjustment'?workflowView.signed(l.quantity):workflowView.quantity(l.quantity);
    const lineText=row=>row.payload.lines.map(l=>`${esc(l.name)} · ${esc(amount(l))} ${esc(l.unit||'(satuan belum diketahui)')}`).join('<br>')||'—';
    $('wf-document-head').innerHTML='<tr><th>Tanggal / ID</th><th>Jenis / barang / jumlah</th><th>Referensi / keterangan</th><th>Status</th><th>Aksi</th></tr>';
    $('wf-documents').innerHTML=data.rows.map(r=>{
      const p=r.payload;
      return `<tr><th>${esc(r.day)}<br>#${r.id}</th><td>${esc(workflowView.kinds[r.kind])}<br>${lineText(r)}</td><td>${esc(p.reference||'—')}<br>${esc(p.customer||p.notes||p.reason||'—')}</td><td>${esc(workflowView.statuses[r.status])}</td><td><button type="button" class="button" data-wf-detail="${r.id}">Detail</button></td></tr>`;
    }).join('')||'<tr><td colspan="5" class="empty-state"><div class="empty-state-body">Belum ada transaksi sesuai filter.</div></td></tr>';
  }
};

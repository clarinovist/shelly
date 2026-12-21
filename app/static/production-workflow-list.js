'use strict';
window.workflowList = {
  render(data,recap){
    const q=workflowView.quantity;
    const amount=l=>l.role==='adjustment'?workflowView.signed(l.quantity):q(l.quantity);
    const lineText=(row,role)=>row.payload.lines.filter(l=>!role||l.role===role).map(l=>`${esc(l.name)} · ${esc(amount(l))} ${esc(l.unit||'(satuan belum diketahui)')}`).join('<br>')||'—';
    const totals=rows=>rows.map(r=>`${esc(workflowView.statuses[r.status])} · Hasil ${esc(q(r.output))} ${esc(r.unit||'(satuan belum diketahui)')} · Bahan utama ${esc(q(r.material))} ${esc(r.unit||'(satuan belum diketahui)')} · Tambahan ${esc(q(r.additional))} ${esc(r.unit||'(satuan belum diketahui)')} · Afal ${esc(q(r.afal))} ${esc(r.unit||'(satuan belum diketahui)')}${r.afal_unknown?' · '+r.afal_unknown+' afal belum diukur':''}`).join('<br>');
    $('wf-document-head').innerHTML=recap?'<tr><th>Tanggal / ID</th><th>Shift</th><th>Produk / hasil</th><th>Bahan utama</th><th>Bahan tambahan</th><th>Afal</th><th>Keterangan</th><th>Status / aksi</th></tr>':'<tr><th>Tanggal / ID</th><th>Jenis / barang / jumlah</th><th>Referensi / keterangan</th><th>Status</th><th>Aksi</th></tr>';
    const grouped=new Set();
    $('wf-documents').innerHTML=data.rows.map(r=>{
      const p=r.payload;
      let prefix='';
      if(recap&&!grouped.has(r.day)){
        grouped.add(r.day);prefix=`<tr class="workflow-day"><th colspan="8">${esc(r.day)}<small>${totals(data.days.filter(d=>d.day===r.day))||'Tidak ada produksi aktif pada tanggal ini'} · subtotal seluruh hasil filter tanggal ini</small></th></tr>`;
      }
      const action=`<button type="button" class="button" data-wf-detail="${r.id}">Detail</button>`;
      if(!recap)return `<tr><th>${esc(r.day)}<br>#${r.id}</th><td>${esc(workflowView.kinds[r.kind])}<br>${lineText(r)}</td><td>${esc(p.reference||'—')}<br>${esc(p.customer||p.notes||p.reason||'—')}</td><td>${esc(workflowView.statuses[r.status])}</td><td>${action}</td></tr>`;
      const afal=p.lines.some(l=>l.role==='afal')?lineText(r,'afal'):`${esc(q(p.afal_kg))}${p.afal_kg!=null?' kg':''}`;
      return prefix+`<tr><th>${esc(r.day)}<br>#${r.id}</th><td>${p.shift_number?esc(workflowView.shift(p.shift_number)):'Belum dipilih'}</td><td>${lineText(r,'output')}</td><td>${lineText(r,'material')}</td><td>${lineText(r,'additional')}</td><td>${afal}</td><td>${esc(p.notes||'—')}</td><td>${esc(workflowView.statuses[r.status])}<br>${action}</td></tr>`;
    }).join('')||`<tr><td colspan="${recap?8:5}" class="empty-state"><div class="empty-state-body">Belum ada transaksi sesuai filter.</div></td></tr>`;
    $('wf-recap-summary').hidden=!recap;
    $('wf-recap-summary').innerHTML=recap?`<h3>Total seluruh hasil filter</h3><p>${totals(data.totals)||'Belum ada produksi aktif.'}</p><p class="form-help">Filter produk memilih seluruh dokumen yang memuat produk itu (termasuk hasil lain pada dokumen multi-produk). Draf dan dibukukan dipisahkan; pembatalan tidak dihitung. Satuan historis yang belum diketahui tidak digabung ke kg. Ini rekap log persediaan, bukan tambahan laporan kg/kWh.</p>`:'';
  }
};

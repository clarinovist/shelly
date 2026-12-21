'use strict';
window.workflowView = {
  kinds: {receipt:'Barang Masuk', production:'Hasil Produksi', shipment:'Kirim Stok', adjustment:'Penyesuaian Stok'},
  roles: {material:'Bahan utama', additional:'Bahan tambahan', output:'Hasil produksi', afal:'Afal stok', adjustment:'Penyesuaian'},
  statuses: {draft:'Draf', posted:'Dibukukan', cancelled:'Dibatalkan'},
  quantity(value){return value===null||value===undefined?'Belum diukur':String(value).replace('.',',');},
  signed(value){
    if(value===null||value===undefined)return 'Belum diukur';
    return (Number(value)>0?'+':'')+String(value).replace('.',',');
  },
  adjustmentSummary(row){
    const p=row.payload,unit=esc(p.lines[0]?.unit||'(satuan belum diketahui)');
    const amount=value=>`${esc(workflowView.quantity(value))} ${unit}`;
    return `<p>Stok tercatat sebelumnya: ${amount(p.previous)}<br>Hasil hitung fisik: ${amount(p.counted)}<br>Selisih: ${esc(workflowView.signed(p.delta))} ${unit}<br>Alasan: ${esc(p.reason||'—')}<br>Pelapor awal: ${esc(row.reported_by)}</p>`;
  },
  shift(number){return ({1:'Pagi',2:'Malam'})[number]||`Shift ${number}`;},
  template: `
    <p id="wf-history-note" class="workflow-notice workflow-history-note">Persediaan di dashboard hanya riwayat. Barang masuk, kiriman, dan penyesuaian stok dicatat di Aplikasi Gudang.</p>
    <div class="list-toolbar"><p id="wf-status" class="workflow-notice" role="status">Memuat persediaan…</p><button id="wf-refresh" class="button" type="button">Muat ulang</button></div>
    <div id="wf-body" hidden>
      <div class="workspace-sections workflow-tabs" role="group" aria-label="Bagian persediaan">
        <button class="section-button" type="button" data-wf-tab="receipt" aria-pressed="true">Barang Masuk</button>
        <button class="section-button" type="button" data-wf-tab="production" aria-pressed="false">Hasil Produksi</button>
        <button class="section-button" type="button" data-wf-tab="shipment" aria-pressed="false">Kirim Stok</button>
        <button class="section-button" type="button" data-wf-tab="material" aria-pressed="false">Bahan Baku</button>
        <button class="section-button" type="button" data-wf-tab="product" aria-pressed="false">Barang Jadi</button>
        <button class="section-button" type="button" data-wf-tab="recap" aria-pressed="false">Rekap Produksi</button>
      </div>
      <section data-wf-panel="documents">
        <div class="list-toolbar"><h2 id="wf-list-title">Barang Masuk</h2></div>
        <details class="panel list-filters"><summary>Filter tanggal, shift, produk &amp; status</summary><form id="wf-filter" class="form-panel">
          <div id="wf-filter-kind-field"><label for="wf-filter-kind">Jenis</label><select id="wf-filter-kind"><option value="">Semua jenis</option><option value="receipt">Barang Masuk</option><option value="production">Hasil Produksi</option><option value="shipment">Kirim Stok</option><option value="adjustment">Penyesuaian Stok</option></select></div>
          <div class="form-row"><div><label for="wf-filter-month">Bulan (mengisi rentang tanggal)</label><input id="wf-filter-month" type="month"></div><div><label for="wf-filter-status">Status</label><select id="wf-filter-status"><option value="">Semua status</option><option value="draft">Draf</option><option value="posted">Dibukukan</option><option value="cancelled">Dibatalkan</option></select></div></div>
          <div class="form-row"><div><label for="wf-filter-start">Dari tanggal</label><input id="wf-filter-start" type="date"></div><div><label for="wf-filter-end">Sampai tanggal</label><input id="wf-filter-end" type="date"></div></div>
          <div id="wf-filter-production" class="form-row"><div><label for="wf-filter-shift">Shift</label><select id="wf-filter-shift"><option value="">Semua shift</option><option value="1">Pagi / Shift 1</option><option value="2">Malam / Shift 2</option><option value="3">Shift 3</option></select></div><div><label for="wf-filter-product">Barang jadi</label><select id="wf-filter-product"><option value="">Semua produk</option></select></div></div>
          <div class="production-actions"><button class="button" type="submit">Terapkan filter</button><button id="wf-filter-reset" class="button" type="button">Reset filter</button></div>
        </form></details>
        <div class="list-toolbar"><p id="wf-applied" class="form-help"></p><a id="wf-export" class="button" href="/shelly/api/production/workflow/export">Ekspor CSV</a></div>
        <div id="wf-recap-summary" class="workflow-recap" hidden></div>
        <p id="wf-list-feedback" role="status"></p><div id="wf-pages-top"></div>
        <div class="table-scroll list-table-scroll" tabindex="0" role="region" aria-label="Daftar transaksi persediaan"><table class="list-table"><thead id="wf-document-head"></thead><tbody id="wf-documents"></tbody></table></div><div id="wf-pages-bottom"></div>
      </section>
      <section data-wf-panel="stock" hidden><h2>Semua stok</h2><p class="form-help">Saldo belum diketahui bukan nol. Draf tidak menambah atau mengurangi stok. Saldo awal tetap memerlukan rekonsiliasi.</p><div class="table-scroll" tabindex="0" role="region" aria-label="Stok barang"><table><thead><tr><th>Kode / barang</th><th>Jenis</th><th>Satuan</th><th>Saldo diketahui</th><th>Riwayat</th></tr></thead><tbody id="wf-stock-list"></tbody></table></div></section>
      <section data-wf-panel="catalog" hidden><div class="list-toolbar"><h2 id="wf-catalog-title">Bahan Baku</h2><button id="wf-article-create" class="button primary" type="button" aria-controls="wf-article-editor" aria-expanded="false" hidden>+ Bahan baku</button><button id="wf-article-resume" class="button" type="button" aria-controls="wf-article-editor" hidden>Lanjutkan isian barang</button></div><p class="form-help">Saldo belum diketahui bukan nol. Barang jadi adalah item yang sama di Produksi dan Telegram; hanya berasal dari produksi sendiri, bukan penerimaan luar.</p>
        <article id="wf-article-editor" class="panel form-panel" hidden><div class="list-toolbar"><h3 id="wf-article-title">Barang baru</h3><button id="wf-article-close" class="button" type="button">Kembali ke daftar</button></div><form id="wf-article-form"><fieldset id="wf-article-fields"><legend class="admin-sr-only">Tambah / ubah barang</legend>
          <label for="wf-article-name">Nama barang</label><input id="wf-article-name" required maxlength="80">
          <label for="wf-article-code">Kode unik (otomatis)</label><input id="wf-article-code" readonly placeholder="Otomatis saat disimpan" aria-describedby="wf-article-code-help"><p id="wf-article-code-help" class="form-help">Barang baru mendapat kode otomatis saat disimpan. Kode yang sudah ada tetap.</p>
          <label for="wf-article-kind">Jenis barang</label><select id="wf-article-kind"><option value="material">Bahan baku</option><option value="product">Barang jadi</option><option value="afal">Afal stok</option></select>
          <p id="wf-article-unit-help" class="form-help">Satuan kg disimpan bersama barang. Saldo awal tidak diisi otomatis.</p>
          <div id="wf-article-link-field" hidden><label for="wf-article-link">Identitas item produksi</label><select id="wf-article-link"><option value="">Buat identitas baru</option></select><p id="wf-article-link-help" class="form-help">Pilih item lama jika sudah terdaftar. Hubungan tidak ditebak dari nama.</p></div>
          <label class="check-label"><input id="wf-article-active" type="checkbox" checked>Aktif untuk transaksi dan laporan baru</label><div class="production-actions"><button id="wf-article-save" class="button primary" type="submit">Simpan barang</button><button id="wf-article-new" class="button" type="button">Barang baru</button></div>
        </fieldset></form></article><p id="wf-article-feedback" role="status"></p><div id="wf-catalog-list"></div>
      </section>
      <article id="wf-movements-panel" class="panel form-panel" hidden><h3 id="wf-movements-title">Kartu stok</h3><div id="wf-movements"></div><div id="wf-movement-pages"></div></article>
      <details id="wf-advanced-nav" class="workspace-help"><summary>Lanjutan: semua transaksi, barang &amp; stok afal</summary><div class="workflow-kind-choices"><button class="button" type="button" data-wf-tab="documents" aria-pressed="false">Semua transaksi</button><button class="button" type="button" data-wf-tab="catalog" aria-pressed="false">Semua barang &amp; afal</button><button class="button" type="button" data-wf-tab="stock" aria-pressed="false">Semua stok</button></div><p class="form-help">Pembukuan memerlukan saldo awal terverifikasi. Satuan historis tidak diubah otomatis. Filter produk memilih dokumen yang memuat produk tersebut, bukan memecah pemakaian bahan per produk. CSV memuat semua hasil filter; afal manual dicantumkan sekali per dokumen.</p></details>
    </div>
    <dialog id="wf-opening-dialog" class="list-dialog" aria-labelledby="wf-opening-title"><div class="list-toolbar"><h2 id="wf-opening-title">Saldo awal</h2><button id="wf-opening-close" class="button" type="button" autofocus>Tutup</button></div><p id="wf-opening-current"></p><p class="form-help">Stok fisik sebelum transaksi pada tanggal operasional mulai. Jangan masukkan hasil/transaksi yang sudah termasuk saldo ini lagi. Kosong bukan nol; isi 0 hanya jika stok memang kosong.</p><form id="wf-opening-form" class="form-panel"><fieldset id="wf-opening-fields"><legend class="admin-sr-only">Saldo awal kg</legend><label for="wf-opening-day">Tanggal mulai operasional (WIB)</label><input id="wf-opening-day" type="date" required><label for="wf-opening-quantity">Saldo awal hasil timbang (kg)</label><input id="wf-opening-quantity" inputmode="decimal" maxlength="20" required><label for="wf-opening-reason">Alasan / sumber pengukuran</label><input id="wf-opening-reason" minlength="5" maxlength="500" required><button id="wf-opening-save" class="button primary" type="submit">Simpan saldo awal</button></fieldset></form><p id="wf-opening-feedback" role="status"></p><h3>Riwayat saldo awal</h3><div id="wf-opening-history"></div><div id="wf-opening-pages"></div></dialog>
    <dialog id="wf-detail" class="list-dialog" aria-labelledby="wf-detail-title"><div class="list-toolbar"><h2 id="wf-detail-title">Detail transaksi</h2><button id="wf-close" class="button" type="button" autofocus>Tutup</button></div><div id="wf-detail-content"></div><p id="wf-detail-feedback" role="status"></p><div id="wf-actions" class="production-actions"><button id="wf-post" class="button" type="button" disabled>Bukukan</button><button id="wf-cancel" class="button" type="button">Batalkan transaksi</button></div><button id="wf-production-link" class="text-button" type="button" hidden>Lihat laporan produksi tanggal ini →</button><p id="wf-link-help" class="form-help" hidden>Menampilkan laporan pada tanggal operasional yang sama, bukan bukti hubungan dengan input tertentu.</p><h3>Riwayat perubahan</h3><div id="wf-audit"></div><div id="wf-audit-pages"></div></dialog>`
};

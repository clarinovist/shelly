'use strict';
// Kirim barang jadi: memakai form stok bersama (gudang-form.js).
(() => {
  const G = window.Gudang;
  G.createStockForm({
    prefix: 'ship', view: 'ship', endpoint: 'shipments', openEvent: 'ship-for', outgoing: true,
    isEligible: article => article.kind === 'product' && G.isReady(article),
    extras: [['customer', 'Pelanggan'], ['notes', 'Catatan']],
    words: {
      lineLabel: 'Barang', pick: 'Pilih barang jadi', infoEmpty: 'Pilih barang jadi untuk melihat stok tersedia.',
      chooseProblem: 'pilih barang jadi.', positiveProblem: 'jumlah pengiriman harus lebih dari 0.',
      noneReady: 'Belum ada barang jadi yang siap dikirim.', saveLabel: 'Simpan kiriman', resultWord: 'sisa', nowLabel: 'sisa stok',
      doneTitle: 'Kiriman', doneNote: 'Stok sudah dikurangi dan tercatat di Riwayat.',
      doneUnloaded: 'Kiriman tersimpan, tetapi stok belum dimuat ulang. Buka Stok lalu tekan Muat ulang.'},
  });
})();

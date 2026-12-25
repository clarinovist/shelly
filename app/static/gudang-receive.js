'use strict';
// Barang masuk: bahan baku diterima, memakai form stok bersama (gudang-form.js).
(() => {
  const G = window.Gudang;
  G.createStockForm({
    prefix: 'receive', view: 'receive', endpoint: 'receipts', openEvent: 'receive-for', outgoing: false,
    isEligible: article => article.kind === 'material' && G.isReady(article),
    extras: [['reference', 'Nota / plat truk'], ['notes', 'Pemasok / catatan']],
    words: {
      lineLabel: 'Bahan', pick: 'Pilih bahan baku', infoEmpty: 'Pilih bahan baku untuk melihat stok sekarang.',
      chooseProblem: 'pilih bahan baku.', positiveProblem: 'jumlah barang masuk harus lebih dari 0.',
      noneReady: 'Belum ada bahan baku yang siap dicatat.', saveLabel: 'Simpan barang masuk', resultWord: 'menjadi', nowLabel: 'stok sekarang',
      doneTitle: 'Barang masuk', doneNote: 'Stok sudah bertambah dan tercatat di Riwayat.',
      doneUnloaded: 'Barang masuk tersimpan, tetapi stok belum dimuat ulang. Buka Stok lalu tekan Muat ulang.'},
  });
})();

'use strict';
// Tampilan baca: daftar stok, riwayat mutasi per barang, dan riwayat dokumen gudang.
(() => {
  const G = window.Gudang, $ = G.$, esc = G.esc;
  const PAGE_SIZE = 25;
  const STOCK_GROUPS = [['product', 'Barang Jadi'], ['material', 'Bahan Baku'], ['afal', 'Afal']];
  const NOT_READY = 'Belum disiapkan';
  let query = '';
  let movements = {id: null, rows: [], total: 0, token: 0};
  let history = {kind: '', rows: [], total: 0, token: 0};

  // Daftar stok
  const matches = (article, text) => !text || (article.name + ' ' + article.code).toLowerCase().includes(text);
  const stockRow = article => '<li><button class="stock-row" type="button" data-article="' + article.id + '">'
    + '<span class="stock-name"><strong>' + esc(article.name) + '</strong><small>' + esc(article.code) + '</small></span>'
    + '<span class="stock-qty">' + esc(G.balanceText(article)) + (G.isReady(article) ? '' : '<em class="tag">' + NOT_READY + '</em>') + '</span></button></li>';
  const stockGroup = ([kind, label], articles) => {
    const rows = articles.filter(article => article.kind === kind);
    return rows.length ? '<section class="stock-group" aria-label="' + label + '"><h2>' + label + ' · ' + rows.length + '</h2><ul>' + rows.map(stockRow).join('') + '</ul></section>' : '';
  };
  function renderStock() {
    const all = G.state?.articles || [];
    const shown = all.filter(article => matches(article, query));
    $('stock-list').innerHTML = STOCK_GROUPS.map(group => stockGroup(group, shown)).join('');
    $('stock-summary').textContent = !all.length ? 'Belum ada barang aktif.'
      : shown.length ? shown.length + ' dari ' + all.length + ' barang · per ' + G.dayLabel(G.state.today)
      : 'Tidak ada barang yang cocok dengan pencarian.';
  }

  // Riwayat mutasi satu barang
  const isNegative = quantity => String(quantity).startsWith('-');
  const movementRow = row => {
    const cancelled = row.document_status === 'cancelled';
    const micro = G.toMicro(row.quantity);
    const tags = (row.reversal_of ? '<span class="badge cancelled">Pembatalan</span>' : '') + (cancelled ? '<span class="badge cancelled">Dibatalkan</span>' : '');
    return '<li class="row-item' + (cancelled ? ' is-cancelled' : '') + '"><div><strong>' + esc(G.movementLabel(row.kind)) + '</strong>' + tags
      + '<p>' + esc(G.dayLabel(row.day)) + ' · ' + esc(G.clock(row.created)) + ' · Dokumen #' + esc(row.document_id) + '</p></div>'
      + '<span class="qty ' + (isNegative(row.quantity) ? 'down' : 'up') + '">' + esc(G.formatMicro(micro, {signed: true})) + ' ' + esc(row.unit) + '</span></li>';
  };
  function renderMovementHead() {
    const article = G.article(movements.id);
    if (!article) return;
    $('movement-code').textContent = article.code;
    $('movement-title').textContent = article.name;
    $('movement-balance').textContent = G.balanceText(article);
    $('movement-receive').hidden = !(article.kind === 'material' && G.isReady(article));
    $('movement-ship').hidden = !(article.kind === 'product' && G.isReady(article));
    $('movement-adjust').hidden = !G.isReady(article);
  }
  function renderMovements() {
    $('movement-list').innerHTML = movements.rows.map(movementRow).join('');
    $('movement-more').hidden = movements.rows.length >= movements.total;
    G.note($('movement-feedback'), movements.total ? '' : 'Belum ada mutasi untuk barang ini.');
  }
  async function loadMovements(reset) {
    const token = movements.token + 1;
    movements = {...movements, token, ...(reset ? {rows: [], total: 0} : {})};
    G.note($('movement-feedback'), 'Memuat mutasi…');
    try {
      const result = await G.api('stock/' + movements.id + '/movements?limit=' + PAGE_SIZE + '&offset=' + movements.rows.length);
      if (token !== movements.token) return;
      const known = new Set(movements.rows.map(row => row.id));
      movements = {...movements, rows: [...movements.rows, ...result.rows.filter(row => !known.has(row.id))], total: result.total};
      renderMovements();
    } catch (error) {
      if (token === movements.token) G.note($('movement-feedback'), error.message, 'error');
    }
  }
  function openMovements(id) {
    movements = {id, rows: [], total: 0, token: movements.token};
    renderMovementHead();
    renderMovements();
    G.go('movements');
    loadMovements(true);
  }

  // Riwayat dokumen gudang
  const lineText = line => esc(line.name) + ' · ' + esc(G.formatMicro(G.toMicro(line.quantity))) + ' ' + esc(line.unit);
  const documentDetail = doc => {
    const payload = doc.payload || {};
    if (doc.kind === 'adjustment') {
      const unit = esc(payload.lines?.[0]?.unit || '');
      return '<p>' + esc(payload.lines?.[0]?.name || '') + ': ' + esc(G.formatMicro(G.toMicro(payload.previous))) + ' → ' + esc(G.formatMicro(G.toMicro(payload.counted))) + ' ' + unit + '</p><p>Alasan: ' + esc(payload.reason) + '</p>';
    }
    const lines = (payload.lines || []).map(line => '<p>' + lineText(line) + '</p>').join('');
    return lines + (payload.customer ? '<p>Pelanggan: ' + esc(payload.customer) + '</p>' : '') + (payload.reference ? '<p>Referensi: ' + esc(payload.reference) + '</p>' : '') + (payload.notes ? '<p>Catatan: ' + esc(payload.notes) + '</p>' : '');
  };
  const documentQuantity = doc => {
    if (doc.kind !== 'adjustment') return '';
    const delta = G.toMicro(doc.payload.delta);
    return '<span class="qty ' + (delta < 0n ? 'down' : 'up') + '">' + esc(G.formatMicro(delta, {signed: true})) + ' ' + esc(doc.payload.lines?.[0]?.unit || '') + '</span>';
  };
  const historyRow = doc => {
    const cancelled = doc.status === 'cancelled';
    return '<li class="row-item' + (cancelled ? ' is-cancelled' : '') + '"><div><strong>' + esc(G.documentLabel(doc.kind)) + ' #' + esc(doc.id) + '</strong>'
      + (cancelled ? '<span class="badge cancelled">Dibatalkan</span>' : '')
      + '<p>' + esc(G.dayLabel(doc.day)) + ' · ' + esc(G.clock(doc.created)) + ' · ' + esc(String(doc.reported_by || '').replace(/^gudang:/, '')) + '</p>'
      + documentDetail(doc) + '</div>' + documentQuantity(doc) + '</li>';
  };
  function renderHistory() {
    $('history-list').innerHTML = history.rows.map(historyRow).join('');
    $('history-more').hidden = history.rows.length >= history.total;
    G.note($('history-feedback'), history.total ? '' : 'Belum ada dokumen dari aplikasi gudang.');
  }
  async function loadHistory(reset) {
    const token = history.token + 1;
    history = {...history, token, ...(reset ? {rows: [], total: 0} : {})};
    G.note($('history-feedback'), 'Memuat riwayat…');
    const filter = history.kind ? '&kind=' + history.kind : '';
    try {
      const result = await G.api('history?limit=' + PAGE_SIZE + '&offset=' + history.rows.length + filter);
      if (token !== history.token) return;
      const known = new Set(history.rows.map(row => row.id));
      history = {...history, rows: [...history.rows, ...result.rows.filter(row => !known.has(row.id))], total: result.total};
      renderHistory();
    } catch (error) {
      if (token === history.token) G.note($('history-feedback'), error.message, 'error');
    }
  }
  function setFilter(kind) {
    history = {...history, kind};
    document.querySelectorAll('#history-filter [data-kind]').forEach(button => button.setAttribute('aria-pressed', String(button.dataset.kind === kind)));
    loadHistory(true);
  }

  $('stock-search').addEventListener('input', event => { query = event.target.value.trim().toLowerCase(); renderStock(); });
  $('stock-refresh').addEventListener('click', async () => {
    G.note($('stock-summary'), 'Memuat ulang…');
    await G.refreshState();
    renderStock();
  });
  $('stock-list').addEventListener('click', event => {
    const button = event.target.closest('[data-article]');
    if (button) openMovements(Number(button.dataset.article));
  });
  $('movement-back').addEventListener('click', () => G.go('stock'));
  $('movement-more').addEventListener('click', () => loadMovements(false));
  $('movement-receive').addEventListener('click', () => G.emit('receive-for', {id: movements.id}));
  $('movement-ship').addEventListener('click', () => G.emit('ship-for', {id: movements.id}));
  $('movement-adjust').addEventListener('click', () => G.emit('adjust-for', {id: movements.id}));
  $('history-filter').addEventListener('click', event => {
    const button = event.target.closest('[data-kind]');
    if (button) setFilter(button.dataset.kind);
  });
  $('history-more').addEventListener('click', () => loadHistory(false));
  G.on('state', () => { renderStock(); renderMovementHead(); });
  G.on('view', ({name}) => { if (name === 'history') loadHistory(true); });
  G.on('reset', () => {
    query = '';
    $('stock-search').value = '';
    movements = {id: null, rows: [], total: 0, token: movements.token + 1};
    history = {kind: '', rows: [], total: 0, token: history.token + 1};
    document.querySelectorAll('#history-filter [data-kind]').forEach(button => button.setAttribute('aria-pressed', String(button.dataset.kind === '')));
    renderStock();
  });
})();

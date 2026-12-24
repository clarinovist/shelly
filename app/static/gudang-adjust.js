'use strict';
// Penyesuaian stok beralasan: hasil hitung fisik -> selisih -> tinjau -> mutasi baru.
(() => {
  const G = window.Gudang, $ = G.$, esc = G.esc;
  const MIN_REASON = 5, MAX_REASON = 500;
  const KIND_GROUPS = [['product', 'Barang Jadi'], ['material', 'Bahan Baku'], ['afal', 'Afal']];
  const pending = G.createPendingMarker('adjust');
  let draft = G.newDraft();
  let snapshot = null;
  let stage = 'form';

  const adjustable = () => (G.state?.articles || []).filter(article => G.isReady(article));
  const selected = () => G.article(Number($('adjust-article').value));
  const optionHtml = article => '<option value="' + article.id + '">' + esc(article.name) + ' (' + esc(article.code) + ')</option>';
  const optionGroups = () => KIND_GROUPS.map(([kind, label]) => {
    const rows = adjustable().filter(article => article.kind === kind);
    return rows.length ? '<optgroup label="' + label + '">' + rows.map(optionHtml).join('') + '</optgroup>' : '';
  }).join('');
  function renderOptions() {
    const previous = $('adjust-article').value;
    $('adjust-article').innerHTML = '<option value="">Pilih barang</option>' + optionGroups();
    if (adjustable().some(article => String(article.id) === previous)) $('adjust-article').value = previous;
  }
  const currentDelta = () => {
    const article = selected(), counted = G.parseQuantity($('adjust-counted').value);
    return article && counted !== null ? counted - G.balanceMicro(article) : null;
  };
  function renderDelta() {
    const article = selected(), delta = currentDelta(), element = $('adjust-delta');
    $('adjust-recorded').textContent = article ? G.balanceText(article) : '—';
    $('adjust-unit').textContent = article?.unit || 'kg';
    element.classList.remove('up', 'down', 'zero');
    if (delta === null) { element.textContent = article ? 'Isi hasil hitung fisik untuk melihat selisih.' : 'Pilih barang lebih dulu.'; return; }
    const tone = delta > 0n ? 'up' : delta < 0n ? 'down' : 'zero';
    element.classList.add(tone);
    element.textContent = delta === 0n ? 'Tidak ada selisih; stok sudah sesuai.'
      : 'Selisih ' + G.formatMicro(delta, {signed: true}) + ' ' + article.unit + (delta > 0n ? ' (stok naik)' : ' (stok turun)');
  }
  function renderAvailability() {
    const ready = G.state?.adjustments_ready === true;
    $('adjust-unavailable').hidden = ready || !G.state;
    $('adjust-fields').disabled = !ready;
  }
  function validate() {
    const article = selected(), counted = G.parseQuantity($('adjust-counted').value), reason = G.oneLine($('adjust-reason').value);
    if (!article) return 'Pilih barang yang disesuaikan.';
    if (counted === null) return 'Hasil hitung harus 0–1.000.000, maksimal 6 desimal, tanpa pemisah ribuan.';
    if (counted === G.balanceMicro(article)) return 'Tidak ada selisih; stok tidak perlu disesuaikan.';
    if (reason.length < MIN_REASON) return 'Alasan wajib diisi, minimal ' + MIN_REASON + ' karakter.';
    if (reason.length > MAX_REASON) return 'Alasan maksimal ' + MAX_REASON + ' karakter.';
    return '';
  }
  const buildSnapshot = () => {
    const article = selected(), counted = G.parseQuantity($('adjust-counted').value), previous = G.balanceMicro(article);
    return {article, version: article.version, expectedBalance: article.balance, previous, counted, delta: counted - previous, reason: G.oneLine($('adjust-reason').value)};
  };
  const payload = data => ({article_id: data.article.id, expected_version: data.version, expected_balance: data.expectedBalance,
    counted: G.dotted(data.counted), reason: data.reason});
  const fact = (label, value, tone = '') => '<div><dt>' + esc(label) + '</dt><dd' + (tone ? ' class="' + tone + '"' : '') + '>' + value + '</dd></div>';
  const deltaFact = data => fact('Selisih', esc(G.formatMicro(data.delta, {signed: true})) + ' ' + esc(data.article.unit), data.delta > 0n ? 'up' : 'down');
  const summary = data => fact('Barang', esc(data.article.name)) + fact('Stok tercatat', esc(G.formatMicro(data.previous)) + ' ' + esc(data.article.unit))
    + fact('Hasil hitung fisik', esc(G.formatMicro(data.counted)) + ' ' + esc(data.article.unit)) + deltaFact(data) + fact('Alasan', esc(data.reason));

  function renderStage() {
    $('adjust-form-panel').hidden = stage !== 'form';
    $('adjust-review-panel').hidden = stage !== 'review';
    $('adjust-done').hidden = stage !== 'done';
  }
  function renderControls() {
    G.renderSaveControls({draft, save: $('adjust-save'), back: $('adjust-back'), uncertain: $('adjust-uncertain'), label: 'Simpan penyesuaian'});
  }
  function refreshForm() {
    renderOptions();
    renderAvailability();
    renderDelta();
  }
  function reset() {
    draft = G.newDraft();
    snapshot = null;
    stage = 'form';
    $('adjust-article').value = '';
    $('adjust-counted').value = '';
    $('adjust-reason').value = '';
    G.note($('adjust-error'));
    G.note($('adjust-save-error'));
    renderStage();
    renderControls();
    refreshForm();
  }
  function review(event) {
    event.preventDefault();
    const problem = validate();
    G.note($('adjust-error'), problem, 'error');
    if (problem) return;
    snapshot = buildSnapshot();
    $('adjust-review-list').innerHTML = summary(snapshot);
    G.note($('adjust-save-error'));
    stage = 'review';
    renderStage();
    renderControls();
    window.scrollTo(0, 0);
    $('adjust-review-title').focus({preventScroll: true});
  }
  function backToForm() {
    stage = 'form';
    renderStage();
    refreshForm();
    $('adjust-review').focus();
  }
  function showDone(document, reloaded) {
    stage = 'done';
    const now = G.article(snapshot.article.id);
    $('adjust-done-title').textContent = 'Penyesuaian #' + document.id + ' tersimpan';
    $('adjust-done-list').innerHTML = summary(snapshot) + fact('Stok sekarang', reloaded ? esc(G.balanceText(now)) : 'belum dimuat ulang');
    G.note($('adjust-done-note'), reloaded ? 'Tercatat sebagai mutasi baru; riwayat lama tidak diubah.' : 'Penyesuaian tersimpan, tetapi stok belum dimuat ulang. Buka Stok lalu tekan Muat ulang.');
    renderStage();
    $('adjust-done').focus({preventScroll: true});
  }
  async function save() {
    if (draft.saving || !G.canSave()) return;
    const {key, uncertain: wasUncertain} = draft;
    draft = {...draft, saving: true};
    G.note($('adjust-save-error'));
    renderControls();
    pending.start();
    const result = await G.submit(draft, 'adjustments', payload(snapshot));
    pending.settle(result, wasUncertain);
    if (draft.key !== key) return; // form dikosongkan selagi menunggu (sesi berakhir): jawaban draf lama diabaikan
    if (result.error) {
      draft = result.draft;
      if (draft.uncertain) {
        G.note($('adjust-save-error'), result.error.message, 'error');
        renderControls();
        return;
      }
      stage = 'form';
      renderStage();
      G.note($('adjust-error'), result.error.message, 'error');
      renderControls();
      await G.refreshState();
      $('adjust-review').focus({preventScroll: true});
      return;
    }
    // Draf tetap "menyimpan" sampai bukti tampil, agar pintasan stok tidak mengosongkannya.
    const reloaded = await G.refreshState();
    if (draft.key !== key) return;
    draft = result.draft;
    renderControls();
    showDone(result.document, reloaded);
  }
  function startWith(id) {
    if (!draft.uncertain && !draft.saving) {
      reset();
      if (adjustable().some(article => article.id === id)) $('adjust-article').value = String(id);
      renderDelta();
    }
    G.go('adjust');
  }

  $('adjust-form').addEventListener('submit', review);
  $('adjust-article').addEventListener('change', () => { renderDelta(); G.note($('adjust-error')); });
  $('adjust-counted').addEventListener('input', renderDelta);
  $('adjust-back').addEventListener('click', backToForm);
  $('adjust-save').addEventListener('click', save);
  $('adjust-check-history').addEventListener('click', () => G.go('history'));
  $('adjust-forget').addEventListener('click', () => {
    if (draft.saving) return;
    pending.clear();
    reset();
    G.go('adjust');
  });
  $('adjust-again').addEventListener('click', () => { reset(); $('adjust-title').focus({preventScroll: true}); });
  $('adjust-done-history').addEventListener('click', () => G.go('history'));
  G.on('adjust-for', ({id}) => startWith(id));
  G.on('change', renderControls);
  G.on('reset', reset);
  G.on('state', () => {
    if (stage === 'form') refreshForm();
    renderControls();
  });
  G.on('view', ({name}) => { if (name === 'adjust') { renderStage(); renderControls(); } });
  reset();
})();

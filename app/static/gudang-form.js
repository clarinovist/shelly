'use strict';
// Form dokumen stok bersama (Kirim dan Masuk): isi baris, tinjau, simpan dengan kunci anti-duplikat, bukti sukses.
(() => {
  const G = window.Gudang, $ = G.$, esc = G.esc;
  const MAX_LINES = 20;
  const emptyLine = () => ({articleId: '', quantity: ''});
  const fact = (label, value, extra = '') => '<div><dt>' + esc(label) + '</dt><dd>' + value + extra + '</dd></div>';

  // config: prefix, endpoint, outgoing, openEvent, isEligible, extras [[kunci, label]], words {...}
  G.createStockForm = config => {
    const {prefix: p, words, outgoing} = config;
    const el = name => $(p + '-' + name);
    const pending = G.createPendingMarker(p);
    let lines = [emptyLine()];
    let draft = G.newDraft();
    let snapshot = null;
    let stage = 'form';

    const eligible = () => (G.state?.articles || []).filter(config.isEligible);
    const readLines = () => Array.from(el('lines').querySelectorAll('.line'), row => ({
      articleId: row.querySelector('[data-field="article"]').value, quantity: row.querySelector('[data-field="qty"]').value}));
    const resulting = (before, quantity) => (outgoing ? before - quantity : before + quantity);

    function lineStatus(line) {
      const article = G.article(Number(line.articleId));
      if (!article) return {text: words.infoEmpty, over: false};
      const before = G.balanceMicro(article), quantity = G.parseQuantity(line.quantity), unit = ' ' + article.unit;
      if (!outgoing) {
        const label = 'Stok sekarang: ' + G.formatMicro(before) + unit;
        return {text: quantity !== null && quantity > 0n ? label + ' → menjadi ' + G.formatMicro(before + quantity) + unit : label, over: false};
      }
      const label = 'Stok tersedia: ' + G.formatMicro(before) + unit;
      return quantity !== null && quantity > before ? {text: label + '. Jumlah melebihi stok tersedia.', over: true} : {text: label, over: false};
    }

    function lineHtml(line, index) {
      const taken = new Set(lines.filter((_, other) => other !== index).map(row => row.articleId));
      const options = eligible().filter(article => !taken.has(String(article.id))).map(article =>
        '<option value="' + article.id + '"' + (String(article.id) === line.articleId ? ' selected' : '') + '>' + esc(article.name) + ' — stok ' + esc(G.balanceText(article)) + '</option>').join('');
      const article = G.article(Number(line.articleId));
      return '<div class="line" data-line="' + index + '"><label for="' + p + '-article-' + index + '">' + words.lineLabel + ' ' + (index + 1) + '</label>'
        + '<select id="' + p + '-article-' + index + '" data-field="article"><option value="">' + words.pick + '</option>' + options + '</select>'
        + '<label for="' + p + '-qty-' + index + '">Jumlah</label><div class="qty-field"><input id="' + p + '-qty-' + index + '" data-field="qty" inputmode="decimal" maxlength="14" autocomplete="off" placeholder="0" value="' + esc(line.quantity) + '"><span>' + esc(article?.unit || 'kg') + '</span></div>'
        + '<p class="hint" data-role="info" role="status"></p>'
        + (lines.length > 1 ? '<button type="button" data-remove="' + index + '">Hapus baris ' + (index + 1) + '</button>' : '') + '</div>';
    }
    function updateInfo() {
      const current = readLines();
      el('lines').querySelectorAll('.line').forEach((row, index) => {
        const status = lineStatus(current[index]);
        const info = row.querySelector('[data-role="info"]');
        info.textContent = status.text;
        info.classList.toggle('over', status.over);
      });
      el('add').disabled = lines.length >= MAX_LINES || lines.length >= eligible().length;
    }
    function renderLines() {
      el('lines').innerHTML = lines.map(lineHtml).join('');
      updateInfo();
    }

    function lineProblem(line, index) {
      const article = G.article(Number(line.articleId)), quantity = G.parseQuantity(line.quantity), name = 'Baris ' + (index + 1);
      if (!article) return name + ': ' + words.chooseProblem;
      if (quantity === null) return name + ': jumlah harus 0–1.000.000, maksimal 6 desimal, tanpa pemisah ribuan.';
      if (quantity <= 0n) return name + ': ' + words.positiveProblem;
      if (outgoing && quantity > G.balanceMicro(article)) return name + ': jumlah melebihi stok tersedia (' + G.balanceText(article) + ').';
      return '';
    }
    function validate() {
      if (!eligible().length) return words.noneReady;
      return readLines().map(lineProblem).find(problem => problem) || '';
    }
    const readExtras = () => Object.fromEntries(config.extras.map(([key]) => [key, G.oneLine(el(key).value)]));
    const buildSnapshot = () => ({
      lines: readLines().map(line => ({article: G.article(Number(line.articleId)), quantity: G.parseQuantity(line.quantity)})),
      extras: readExtras()});
    const payload = data => ({
      lines: data.lines.map(line => ({article_id: line.article.id, quantity: G.dotted(line.quantity)})),
      ...Object.fromEntries(Object.entries(data.extras).filter(([, value]) => value))});

    const reviewLine = line => {
      const before = G.balanceMicro(line.article);
      return fact(line.article.name, esc(G.formatMicro(line.quantity)) + ' ' + esc(line.article.unit),
        '<small>stok ' + esc(G.formatMicro(before)) + ' → ' + words.resultWord + ' ' + esc(G.formatMicro(resulting(before, line.quantity))) + '</small>');
    };
    const extraFacts = data => config.extras.map(([key, label]) => (data.extras[key] ? fact(label, esc(data.extras[key])) : '')).join('');

    function renderStage() {
      el('form-panel').hidden = stage !== 'form';
      el('review-panel').hidden = stage !== 'review';
      el('done').hidden = stage !== 'done';
    }
    function renderControls() {
      G.renderSaveControls({draft, save: el('save'), back: el('back'), uncertain: el('uncertain'), label: words.saveLabel});
    }
    const focusStage = name => el(name).focus({preventScroll: true});

    function reset() {
      lines = [emptyLine()];
      draft = G.newDraft();
      snapshot = null;
      stage = 'form';
      config.extras.forEach(([key]) => { el(key).value = ''; });
      G.note(el('error'));
      G.note(el('save-error'));
      renderStage();
      renderControls();
      renderLines();
    }
    function review(event) {
      event.preventDefault();
      const problem = validate();
      G.note(el('error'), problem, 'error');
      if (problem) return;
      snapshot = buildSnapshot();
      el('review-list').innerHTML = snapshot.lines.map(reviewLine).join('') + extraFacts(snapshot);
      G.note(el('save-error'));
      stage = 'review';
      renderStage();
      renderControls();
      window.scrollTo(0, 0);
      focusStage('review-title');
    }
    function backToForm() {
      stage = 'form';
      lines = snapshot.lines.map(line => ({articleId: String(line.article.id), quantity: G.dotted(line.quantity)}));
      renderStage();
      renderLines();
      focusStage('review');
    }
    function showDone(document, reloaded) {
      stage = 'done';
      el('done-title').textContent = words.doneTitle + ' #' + document.id + ' tersimpan';
      el('done-list').innerHTML = snapshot.lines.map(line => {
        const now = G.article(line.article.id);
        return fact(line.article.name, esc(G.formatMicro(line.quantity)) + ' ' + esc(line.article.unit),
          '<small>' + (reloaded ? words.nowLabel + ' ' + esc(G.balanceText(now)) : words.nowLabel + ' belum dimuat ulang') + '</small>');
      }).join('') + extraFacts(snapshot);
      G.note(el('done-note'), reloaded ? words.doneNote : words.doneUnloaded);
      renderStage();
      focusStage('done');
    }
    async function save() {
      if (draft.saving || !G.canSave()) return;
      const {key, uncertain: wasUncertain} = draft;
      draft = {...draft, saving: true};
      G.note(el('save-error'));
      renderControls();
      pending.start();
      const result = await G.submit(draft, config.endpoint, payload(snapshot));
      pending.settle(result, wasUncertain);
      if (draft.key !== key) return; // form dikosongkan selagi menunggu (sesi berakhir): jawaban draf lama diabaikan
      if (result.error) {
        draft = result.draft;
        G.note(el('save-error'), result.error.message, 'error');
        renderControls();
        if (!draft.uncertain) await G.refreshState();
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
        lines = [{articleId: eligible().some(article => article.id === id) ? String(id) : '', quantity: ''}];
        renderLines();
      }
      G.go(config.view);
    }

    el('form').addEventListener('submit', review);
    el('add').addEventListener('click', () => {
      lines = [...readLines(), emptyLine()];
      renderLines();
      el('lines').querySelector('.line:last-child select').focus();
    });
    el('lines').addEventListener('change', event => {
      if (!event.target.matches('[data-field="article"]')) return;
      lines = readLines();
      renderLines();
      G.note(el('error'));
    });
    el('lines').addEventListener('input', event => { if (event.target.matches('[data-field="qty"]')) updateInfo(); });
    el('lines').addEventListener('click', event => {
      const button = event.target.closest('[data-remove]');
      if (!button) return;
      lines = readLines().filter((_, index) => index !== Number(button.dataset.remove));
      renderLines();
      el('add').focus();
    });
    el('back').addEventListener('click', backToForm);
    el('save').addEventListener('click', save);
    el('check-history').addEventListener('click', () => G.go('history'));
    el('forget').addEventListener('click', () => {
      if (draft.saving) return;
      pending.clear();
      reset();
      G.go(config.view);
    });
    el('again').addEventListener('click', () => { reset(); focusStage('title'); });
    el('done-history').addEventListener('click', () => G.go('history'));
    G.on(config.openEvent, ({id}) => startWith(id));
    G.on('change', renderControls);
    G.on('reset', reset);
    G.on('state', () => {
      if (stage !== 'form') { renderControls(); return; }
      lines = readLines().map(line => (eligible().some(article => String(article.id) === line.articleId) ? line : {...line, articleId: ''}));
      renderLines();
      renderControls();
    });
    G.on('view', ({name}) => { if (name === config.view) { renderStage(); renderControls(); } });
    reset();
  };
})();

'use strict';
// Aplikasi Gudang: helper bersama, klien API, status sesi, router tampilan, dan pola anti-duplikat.
(() => {
  const API_ROOT = '/shelly/api/gudang/';
  const API_TIMEOUT_MS = 25000;
  const SCALE = 6;
  const MICRO = 10n ** 6n;
  const MAX_QUANTITY = 1000000n * MICRO;
  const QUANTITY_PATTERN = /^\d{1,7}(?:[.,]\d{1,6})?$/;
  const UNCERTAIN_MESSAGE = 'Koneksi terputus atau respons tidak jelas, jadi data mungkin sudah tersimpan. Jangan ubah isian. Periksa Riwayat dulu, lalu tekan "Coba simpan kembali" hanya bila belum ada.';
  const MOVEMENT_LABELS = {receipt: 'Barang Masuk', production: 'Hasil Produksi', shipment: 'Kirim Stok', adjustment: 'Penyesuaian'};
  const DOCUMENT_LABELS = {receipt: 'Barang Masuk', shipment: 'Kiriman', adjustment: 'Penyesuaian'};
  const VIEW_NAV = {stock: 'stock', movements: 'stock', receive: 'receive', ship: 'ship', adjust: 'adjust', history: 'history'};
  const VIEW_TITLES = {stock: 'Stok', movements: 'Mutasi', receive: 'Masuk', ship: 'Kirim', adjust: 'Sesuaikan', history: 'Riwayat'};
  const dateFormat = new Intl.DateTimeFormat('id-ID', {timeZone: 'Asia/Jakarta', day: '2-digit', month: 'short', year: 'numeric'});
  const clockFormat = new Intl.DateTimeFormat('id-ID', {timeZone: 'Asia/Jakarta', hour: '2-digit', minute: '2-digit', hourCycle: 'h23'});
  const ESCAPES = {'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'};

  const G = window.Gudang = {session: {user: null}, state: null, online: navigator.onLine, view: 'stock'};
  G.$ = id => document.getElementById(id);
  G.esc = value => String(value ?? '').replace(/[&<>"']/g, char => ESCAPES[char]);
  G.emit = (name, detail) => document.dispatchEvent(new CustomEvent('gudang:' + name, {detail}));
  G.on = (name, handler) => document.addEventListener('gudang:' + name, event => handler(event.detail));
  G.movementLabel = kind => MOVEMENT_LABELS[kind] || 'Mutasi';
  G.documentLabel = kind => DOCUMENT_LABELS[kind] || 'Dokumen';

  // Jumlah dihitung sebagai bilangan bulat mikro (6 desimal) agar tidak ada galat pecahan.
  G.toMicro = text => {
    const negative = String(text).startsWith('-');
    const [whole, fraction = ''] = String(text).replace(/^-/, '').replace(',', '.').split('.');
    const value = BigInt(whole || '0') * MICRO + BigInt(fraction.slice(0, SCALE).padEnd(SCALE, '0'));
    return negative ? -value : value;
  };
  G.parseQuantity = text => {
    const value = String(text ?? '').trim();
    if (!QUANTITY_PATTERN.test(value)) return null;
    const micro = G.toMicro(value);
    return micro > MAX_QUANTITY ? null : micro;
  };
  G.formatMicro = (micro, {signed = false} = {}) => {
    const absolute = micro < 0n ? -micro : micro;
    const whole = (absolute / MICRO).toString().replace(/\B(?=(\d{3})+(?!\d))/g, '.');
    const fraction = (absolute % MICRO).toString().padStart(SCALE, '0').replace(/0+$/, '');
    const sign = micro < 0n ? '−' : signed && micro > 0n ? '+' : '';
    return sign + whole + (fraction ? ',' + fraction : '');
  };
  G.dotted = micro => G.formatMicro(micro).replace(/\./g, '').replace(',', '.');
  G.article = id => (G.state?.articles || []).find(article => article.id === id) || null;
  G.balanceMicro = article => (article && article.balance !== null ? G.toMicro(article.balance) : null);
  G.balanceText = article => {
    const balance = G.balanceMicro(article);
    return balance === null ? '—' : G.formatMicro(balance) + (article.unit ? ' ' + article.unit : '');
  };
  G.isReady = article => article.ready && article.balance !== null && Boolean(article.unit);
  G.oneLine = text => String(text ?? '').replace(/\p{C}+/gu, ' ').replace(/\s{2,}/g, ' ').trim();
  G.dayLabel = day => (/^\d{4}-\d{2}-\d{2}$/.test(day || '') ? dateFormat.format(new Date(day + 'T12:00:00+07:00')) : '—');
  G.clock = seconds => (Number.isFinite(seconds) ? clockFormat.format(new Date(seconds * 1000)) + ' WIB' : '');
  G.note = (element, message = '', tone = '') => {
    element.textContent = message;
    element.classList.toggle('error', tone === 'error');
  };

  const readJson = async response => {
    try { return await response.json(); } catch { return null; }
  };
  const failure = (status, payload) => {
    const detail = Array.isArray(payload?.detail) ? payload.detail.map(item => item.msg).join(' · ') : payload?.detail;
    return Object.assign(new Error(detail || 'Permintaan gagal. Coba lagi.'), {status});
  };
  G.api = async (path, options = {}) => {
    const isWrite = Boolean(options.method) && options.method !== 'GET';
    const headers = {...(isWrite ? {'Content-Type': 'application/json'} : {}), ...(G.session.user ? {'X-CSRF-Token': G.session.user.csrf} : {})};
    const response = await fetch(API_ROOT + path, {...options, headers, credentials: 'same-origin', signal: AbortSignal.timeout(API_TIMEOUT_MS)});
    const payload = await readJson(response);
    if (!response.ok) {
      if (response.status === 401 && path !== 'login' && path !== 'me') G.emit('unauthorized');
      throw failure(response.status, payload);
    }
    if (payload === null) throw new Error('Respons server tidak terbaca.');
    return payload;
  };

  G.loadState = async () => {
    G.state = await G.api('state');
    G.emit('state', G.state);
    return G.state;
  };
  G.refreshState = async () => {
    const banner = G.$('state-error');
    try {
      await G.loadState();
      banner.hidden = true;
      return true;
    } catch (error) {
      banner.textContent = 'Stok gagal dimuat: ' + error.message;
      banner.hidden = false;
      return false;
    }
  };
  G.canSave = () => G.online && G.state?.posting_enabled === true;

  // Pola anti-duplikat: kunci dibuat sekali per draf dan dipakai ulang saat mencoba lagi.
  const newKey = () => 'gudang:' + Array.from(crypto.getRandomValues(new Uint8Array(16)), byte => byte.toString(16).padStart(2, '0')).join('');
  G.UNCERTAIN_MESSAGE = UNCERTAIN_MESSAGE;
  G.newDraft = () => ({key: newKey(), saving: false, uncertain: false});
  const isUncertain = error => error.status === undefined || (error.status >= 500 && error.status !== 503);
  G.submit = async (draft, path, payload) => {
    try {
      const document = await G.api(path, {method: 'POST', body: JSON.stringify({...payload, request_key: draft.key})});
      return {draft: {...draft, saving: false, uncertain: false}, document};
    } catch (error) {
      const uncertain = isUncertain(error);
      return {draft: {...draft, saving: false, uncertain}, error: uncertain ? Object.assign(new Error(UNCERTAIN_MESSAGE), {status: error.status}) : error};
    }
  };
  // Penanda "simpanan belum terkonfirmasi" bertahan saat muat ulang atau sesi habis; isinya hanya waktu mulai.
  const PENDING_PREFIX = 'gudang-pending-';
  const UNRELATED_STATUSES = [401, 403, 503]; // pada percobaan ulang tidak menjelaskan nasib percobaan pertama
  const withStorage = action => {
    try { return action(window.localStorage); } catch { return null; /* penyimpanan dinonaktifkan: tanpa penanda */ }
  };
  G.createPendingMarker = form => {
    const key = PENDING_PREFIX + form;
    const banner = () => G.$(form + '-pending');
    const clear = () => {
      withStorage(store => store.removeItem(key));
      banner().hidden = true;
    };
    G.on('enter', () => { banner().hidden = !withStorage(store => store.getItem(key)); });
    G.on('reset', () => { banner().hidden = true; });
    G.$(form + '-pending-dismiss').addEventListener('click', clear);
    G.$(form + '-pending-history').addEventListener('click', () => G.go('history'));
    return {
      clear,
      start: () => { withStorage(store => store.setItem(key, String(Date.now()))); },
      settle: ({draft, error}, wasUncertain) => {
        if (draft.uncertain || (wasUncertain && error && UNRELATED_STATUSES.includes(error.status))) return;
        clear();
      },
    };
  };
  G.renderSaveControls = ({draft, save, back, uncertain, label}) => {
    save.disabled = draft.saving || !G.canSave();
    save.textContent = draft.saving ? 'Menyimpan…' : draft.uncertain ? 'Coba simpan kembali' : label;
    back.disabled = draft.saving || draft.uncertain;
    uncertain.hidden = !draft.uncertain;
  };

  G.go = (name, {focus = true} = {}) => {
    document.querySelectorAll('.view').forEach(view => { view.hidden = view.dataset.view !== name; });
    document.querySelectorAll('[data-nav]').forEach(button => {
      if (button.dataset.nav === VIEW_NAV[name]) button.setAttribute('aria-current', 'page');
      else button.removeAttribute('aria-current');
    });
    G.view = name;
    document.title = VIEW_TITLES[name] + ' — Gudang Shelly';
    G.emit('view', {name});
    window.scrollTo(0, 0);
    if (focus) document.querySelector('[data-view="' + name + '"] [data-heading]')?.focus({preventScroll: true});
  };

  const syncOnline = () => { G.online = navigator.onLine; G.emit('change'); };
  window.addEventListener('online', syncOnline);
  window.addEventListener('offline', syncOnline);
})();

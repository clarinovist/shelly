'use strict';
const $ = (id) => document.getElementById(id);
const state = { user: null, page: 'overview', device: '', period: '24h', paused: false, busy: false, dashboard: null, history: null, powerChart: null, dailyChart: null, refreshWanted: false, settingsLoaded: false, settingsBaseline: null };
const num = (v, digits = 2) => v == null ? '—' : new Intl.NumberFormat('id-ID', { maximumFractionDigits: digits, minimumFractionDigits: digits }).format(v);
const money = (v) => v == null ? '—' : new Intl.NumberFormat('id-ID', { style: 'currency', currency: 'IDR', maximumFractionDigits: 0 }).format(v);
const date = (ts, options = {}) => ts == null ? '—' : new Intl.DateTimeFormat('id-ID', { timeZone: 'Asia/Jakarta', day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit', ...options }).format(new Date(ts * 1000));
const esc = (v) => String(v ?? '').replace(/[&<>"']/g, (s) => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[s]));
const qs = (params = {}) => new URLSearchParams({ ...(state.device ? { device: state.device } : {}), ...params }).toString();
let toastTimer;
function toast(message, error = false) {
  $('toast').textContent = message; $('toast').classList.toggle('error', error); $('toast').hidden = false;
  clearTimeout(toastTimer); toastTimer = setTimeout(() => $('toast').hidden = true, 5000);
}
async function api(path, options = {}) {
  const headers = { ...(options.method && options.method !== 'GET' ? { 'Content-Type': 'application/json' } : {}), ...(state.user ? { 'X-CSRF-Token': state.user.csrf } : {}) };
  const response = await fetch('/shelly/api/' + path, { ...options, headers, credentials: 'same-origin', signal: AbortSignal.timeout(25000) });
  const data = await response.json().catch(() => null);
  if (!response.ok) {
    if (response.status === 401 && path !== 'login') showLogin();
    const detail = Array.isArray(data?.detail) ? data.detail.map((d) => `${d.loc?.slice(1).join('.') || 'Input'}: ${d.msg}`).join(' · ') : data?.detail;
    const fallback = response.status >= 500 ? `Server sedang bermasalah (HTTP ${response.status}). Coba lagi sebentar.` : 'Permintaan gagal. Coba lagi.';
    throw Object.assign(new Error(detail || fallback), {status: response.status});
  }
  if (data === null) throw new Error('Respons server tidak terbaca.');
  return data;
}
function showLogin() {
  state.user = null; state.settingsLoaded = false;
  document.querySelectorAll('[data-page]').forEach(el => { el.hidden = false; });
  if (state.powerChart) { state.powerChart.destroy(); state.powerChart = null; }
  if (state.dailyChart) { state.dailyChart.destroy(); state.dailyChart = null; }
  $('app-screen').hidden = true; $('login-screen').hidden = false;
  $('login-form').reset(); $('settings-form').reset(); $('password-form').reset(); clearSettingsDirtyState();
  window.productionPage?.reset();
  window.productionWorkflow?.reset();
  window.ownersPage?.reset();
  window.alertsPage?.reset();
  syncReimburseNav(false);
  resetReimburseAccounts();
  document.title = 'Masuk — Suryakita Energy Monitor';
  window.scrollTo({ top: 0, left: 0, behavior: 'instant' });
}
// Reimburse-only accounts have no dashboard. Redirect only while allowed, so a revoked account cannot loop.
function openReimburseOnly(user) {
  if (user.reimburse) { location.replace('/shelly/reimburse/'); return; }
  showLogin();
  $('login-error').textContent = 'Akses Reimburse untuk akun ini sudah dicabut. Hubungi admin.';
}
function syncReimburseNav(allowed, restrictedMenu = false) {
  $('nav-reimburse').hidden = !allowed;
  // Seven phone items need their own grid; the restricted Inventory Control menu stays short.
  document.documentElement.classList.toggle('nav-seven', Boolean(allowed) && !restrictedMenu);
}
async function showApp(user) {
  if (user.role === 'reimburse') return openReimburseOnly(user);
  state.user = user; state.settingsLoaded = false; state.paused = false; clearSettingsDirtyState();
  const inventoryControl = user.role === 'inventory';
  $('save-settings').disabled = true;
  $('settings-feedback').textContent = 'Memuat pengaturan…';
  $('pause').textContent = 'Ⅱ Jeda tampilan'; $('pause').setAttribute('aria-pressed', 'false');
  $('login-screen').hidden = true; $('app-screen').hidden = false;
  $('profile-name').textContent = user.username;
  $('profile-role').textContent = user.role === 'admin' ? 'Administrator' : inventoryControl ? 'Inventory Control' : 'Viewer · read-only';
  $('avatar').textContent = user.username.charAt(0).toUpperCase();
  document.querySelectorAll('[data-page]').forEach(el => {
    el.hidden = inventoryControl && !['production', 'inventory'].includes(el.dataset.page);
  });
  syncReimburseNav(user.reimburse, inventoryControl);
  $('settings-form').hidden = user.role !== 'admin'; $('viewer-settings-note').hidden = user.role === 'admin';
  document.querySelectorAll('[data-settings-admin]').forEach(el => { el.hidden = user.role !== 'admin'; });
  selectSection('settings', user.role === 'admin' ? 'energy' : 'account');
  selectSection('production', 'report');
  $('password-target').innerHTML = user.role === 'admin' ? '<option value="admin">admin</option><option value="viewer">viewer</option><option value="operator-produksi">operator-produksi</option><option value="inventory-control">inventory-control</option><option value="admin-gudang">admin-gudang</option>' : `<option value="${esc(user.username)}">${esc(user.username)}</option>`;
  await goPage(inventoryControl ? 'inventory' : 'overview');
}
const pages = {
  overview: ['Ringkasan', 'Ringkasan energi', 'ENERGI DALAM PANTAUAN', 'Gambaran pemakaian listrik Anda, dalam satu tempat.'],
  inventory: ['Stok', 'Stok', 'BARANG & PERGERAKAN', 'Sisa stok dan riwayat keluar masuk barang. Pencatatan dilakukan di Aplikasi Gudang.'],
  production: ['Produksi', 'Energi untuk setiap kg', 'PRODUKSI PELET', 'Hasil produk jadi dan biaya listrik pabrik, per shift.'],
  history: ['Histori energi', 'Setiap kWh, tercatat', 'PAHAMI POLA PEMAKAIAN', 'Dari pembacaan meter menjadi catatan yang bermakna.'],
  thermo: ['Suhu', 'Suhu tetap terkendali', 'PANTAUAN SUHU MESIN', 'Suhu aktual dan target pengontrol TK4S, hanya untuk dilihat.'],
  alerts: ['Notifikasi', 'Tetap satu langkah di depan', 'SAAT ENERGI PERLU PERHATIAN', 'Pantau kejadian penting tanpa terus melihat dashboard.'],
  settings: ['Pengaturan', 'Pengaturan website', 'PREFERENSI WORKSPACE', 'Kelola energi, notifikasi, dan akun dari satu tempat.'],
};
// Section navigation only changes visibility; drafts and form ownership stay intact.
function selectSection(group, section) {
  const canWriteProduction = ['admin', 'inventory'].includes(state.user?.role);
  if (!canWriteProduction && group === 'production' && !['report', 'history'].includes(section)) return;
  if (state.user?.role !== 'admin' && group === 'production' && section === 'manage') return;
  if (state.user?.role !== 'admin' && group === 'settings' && section !== 'account') return;
  document.querySelectorAll(`[data-section-group="${group}"]`).forEach(el => {
    el.hidden = !el.dataset.section.split(' ').includes(section);
  });
  document.querySelectorAll(`.section-button[data-section-target^="${group}:"]`).forEach(button => {
    button.setAttribute('aria-pressed', String(button.dataset.sectionTarget === `${group}:${section}`));
  });
}
function revealField(input) {
  const section = input.closest('[data-section-group]');
  if (section) selectSection(section.dataset.sectionGroup, section.dataset.section.split(' ')[0]);
  for (let parent = input.parentElement; parent; parent = parent.parentElement) {
    if (parent.tagName === 'DETAILS') parent.open = true;
  }
}
document.addEventListener('click', event => {
  const button = event.target.closest('[data-section-target]');
  if (!button) return;
  const [group, section] = button.dataset.sectionTarget.split(':');
  selectSection(group, section);
  if (button.dataset.openDisclosure) {
    const disclosure = $(button.dataset.openDisclosure);
    disclosure.open = true;
    disclosure.querySelector('summary').focus({ preventScroll: true });
    disclosure.scrollIntoView({ block: 'start' });
  } else if (button.classList.contains('section-button')) {
    button.closest('.workspace-sections').scrollIntoView({ block: 'start' });
  } else {
    const input = document.querySelector(`[data-section-group="${group}"][data-section="${section}"] input:not([type="hidden"])`);
    if (input) { revealField(input); input.focus({ preventScroll: true }); input.scrollIntoView({ block: 'center' }); }
  }
});
async function goPage(page, context = {}) {
  if (!state.user || !pages[page]) return;
  if (state.user.role === 'inventory' && !['production', 'inventory'].includes(page)) page = 'inventory';
  if (!canLeaveSettings(page)) return;
  const user = state.user;
  state.page = page;
  document.querySelector('.device-strip').hidden = ['settings', 'production', 'inventory', 'thermo'].includes(page);
  $('pause').hidden = page === 'settings' || page === 'inventory';
  $('refresh').hidden = page === 'settings' || page === 'inventory';
  document.querySelectorAll('.page-content').forEach((el) => el.hidden = el.id !== 'page-' + page);
  document.querySelectorAll('[data-page]').forEach((el) => { el.classList.toggle('active', el.dataset.page === page); if (el.dataset.page === page) el.setAttribute('aria-current', 'page'); else el.removeAttribute('aria-current'); });
  const [crumb, title, eyebrow, description] = pages[page];
  $('breadcrumb-page').textContent = crumb; $('page-title').textContent = title + '.';
  $('page-eyebrow').textContent = eyebrow; $('page-description').textContent = description;
  document.title = crumb + ' — Suryakita Energy Monitor';
  // Navigation, not background refresh, owns scroll and focus restoration.
  $('page-title').focus({ preventScroll: true });
  window.scrollTo({ top: 0, left: 0, behavior: 'instant' });
  if (page === 'settings' && state.user.role === 'admin') {
    try { if (!state.settingsLoaded) await loadSettings(); await window.ownersPage?.load(); }
    catch (e) { $('settings-feedback').textContent = 'Gagal memuat pengaturan. Buka ulang menu ini untuk mencoba lagi.'; toast(e.message, true); }
    await loadReimburseAccounts();
  }
  if (page === 'production') {
    await window.productionPage?.open();
    if (state.user !== user || state.page !== page) return;
    if (context.day) {
      $('production-day').value = context.day;
      selectSection('production', 'report');
    }
  }
  if (page === 'inventory') window.productionWorkflow?.open(context);
  if (page === 'thermo') window.thermoPage?.open();
  if (state.user === user && state.page === page) await refresh();
}
function renderDashboard(d) {
  state.dashboard = d;
  $('site-label').textContent = d.site_name;
  const sample = d.sample, totals = d.totals;
  const billing = d.billing || { tariff_mode: 'flat', configured: d.tariff != null };
  const tou = billing.tariff_mode === 'tou';
  const options = d.devices.map((v) => `<option value="${esc(v.id)}">${esc(v.model)} · …${esc(v.id.slice(-6))}</option>`).join('');
  if ($('device-select').innerHTML !== options && d.devices.length) $('device-select').innerHTML = options;
  if (sample) { state.device = sample.id; $('device-select').value = sample.id; }
  $('device-select').disabled = d.devices.length < 2;
  $('live-status').className = 'badge ' + (sample?.fresh ? 'live' : 'warning');
  $('live-status').textContent = sample?.fresh ? 'Online' : sample ? 'Data usang / offline' : 'Menunggu data';
  $('last-update').textContent = sample ? 'Data meter · ' + date(sample.ts) + ' WIB' : 'Menunggu pembacaan pertama';
  $('power-value').textContent = num(sample ? sample.power / 1000 : null);
  $('power-note').textContent = sample?.fresh ? 'Total daya aktif · 3 fasa' : 'Pembacaan terakhir · bukan data terkini';
  const daily = d.daily_summary;
  $('today-value').textContent = num(daily?.today_kwh);
  $('today-note').textContent = daily?.today_kwh != null ? `Hari berjalan · tercakup ${num(daily.today_seconds / 3600, 2)} jam` : 'Belum ada selisih counter hari ini';
  $('today-cost-value').textContent = money(daily?.today_cost);
  $('today-cost-note').textContent = daily?.today_kwh == null ? 'Belum ada selisih counter hari ini; bukan Rp0.'
    : !billing.configured ? 'Atur tarif untuk melihat estimasi.'
    : daily.today_cost == null ? 'Detail waktu tarif belum lengkap; biaya belum dapat dihitung.'
    : `${num(daily.today_seconds / 3600, 2)} jam tercakup · hari berjalan, bukan biaya 24 jam. Belum termasuk pajak.`;
  renderDailyAverage(daily, 'daily', billing);
  $('month-value').textContent = num(totals?.month_kwh);
  $('month-note').textContent = totals ? `${num(totals.month_coverage, 1)}% waktu bulan berjalan tercakup` : 'Berdasarkan data tercatat';
  $('cost-value').textContent = money(totals?.month_cost);
  $('cost-note').textContent = (!billing.configured ? 'Atur tarif untuk melihat estimasi' : tou ? 'LWBP + WBP · belum termasuk pajak' : `${money(d.tariff)} / kWh · belum termasuk pajak`) + (totals?.month_unpriced_days ? ` · ${totals.month_unpriced_days} hari belum dapat dihargai` : '');
  $('forecast-value').textContent = totals?.forecast_cost != null ? money(totals.forecast_cost) : !billing.configured && totals?.forecast_kwh != null ? 'Atur tarif dahulu' : 'Belum cukup data';
  $('tou-summary').hidden = !tou;
  if (tou) {
    $('tou-schedule').textContent = `WBP ${billing.wbp_start || '—'}–${billing.wbp_end || '—'} WIB setiap hari · di luar jam tersebut LWBP`;
    $('active-tariff-band').textContent = billing.active_band ? `Jadwal saat ini: ${billing.active_band.toUpperCase()}` : 'Belum diatur';
    $('lwbp-energy').textContent = num(totals?.month_lwbp_kwh) + ' kWh';
    $('wbp-energy').textContent = num(totals?.month_wbp_kwh) + ' kWh';
    $('lwbp-cost').textContent = `${money(totals?.month_lwbp_cost)} · ${num(billing.tariff_lwbp)} Rp/kWh`;
    $('wbp-cost').textContent = `${money(totals?.month_wbp_cost)} · ${num(billing.tariff_wbp)} Rp/kWh`;
    $('tou-quality').textContent = totals?.month_tariff_unknown_seconds > .01 ? 'Rincian hanya mencakup interval yang tersedia. Sebagian histori tidak memiliki detail waktu; total biaya belum dapat dihitung.' : `Dari data tercatat; ${num((totals?.month_tariff_estimated_seconds || 0) / 3600, 2)} jam memerlukan alokasi estimasi (batas tarif/hari atau jeda data). Proyeksi memakai rata-rata biaya gabungan yang teramati.`;
  }
  $('budget-value').textContent = d.monthly_budget == null ? 'Belum diatur' : money(d.monthly_budget);
  const percent = d.monthly_budget && totals?.month_cost != null ? totals.month_cost / d.monthly_budget * 100 : 0;
  $('budget-progress').value = Math.min(100, percent);
  $('budget-note').textContent = d.monthly_budget && totals?.month_cost != null ? `${num(percent, 1)}% anggaran terpakai dari data tercatat.${totals.month_unpriced_days ? ` ${totals.month_unpriced_days} hari belum dapat dihargai.` : ''}` : !billing.configured || !d.monthly_budget ? 'Atur tarif dan anggaran di Pengaturan.' : 'Detail waktu belum cukup untuk menghitung biaya.';
  $('nav-alert-count').textContent = d.active_alerts > 99 ? '99+' : String(d.active_alerts);
  $('nav-alert-count').hidden = !d.active_alerts;
  document.querySelector('[data-page="alerts"]').setAttribute('aria-label', d.active_alerts ? `Notifikasi, ${d.active_alerts} alarm aktif` : 'Notifikasi');
  $('active-alert-number').textContent = d.active_alerts;
  $('telegram-status').textContent = d.telegram_enabled ? 'Aktif' : 'Belum aktif';
  $('backup-date').textContent = d.backup_day || 'Menunggu backup pertama';
  const warnings = [];
  if (d.collector_error) warnings.push(d.collector_error);
  if (tou && totals?.month_tariff_unknown_seconds > .01) warnings.push('Sebagian histori tidak memiliki detail waktu LWBP/WBP. Total biaya tidak ditampilkan agar tidak menyesatkan.');
  if (sample && !sample.fresh) warnings.push('Data yang ditampilkan adalah pembacaan terakhir. Koneksi atau kesegaran data perangkat perlu diperiksa.');
  if (totals?.month_resets) warnings.push(`Counter meter mengalami ${totals.month_resets} reset bulan ini; konsumsi saat reset tidak dapat direkonstruksi.`);
  $('global-error').textContent = warnings.join(' '); $('global-error').hidden = ['settings', 'inventory'].includes(state.page) || !warnings.length;
  $('temperature-value').textContent = num(sample?.temperature, 1) + ' °C';
  $('counter-value').textContent = num(sample ? sample.energy_wh / 1000 : null) + ' kWh';
  $('recording-note').textContent = `Histori mulai ${date(d.first_sample, { year: 'numeric' })} WIB. Pemakaian sebelum pencatatan tidak ditambahkan. Energi harian memakai selisih counter; jeda data atau pembagian tengah malam dapat memerlukan alokasi estimasi.`;
  if (sample) {
    $('phase-table').innerHTML = sample.phases.map((p) => `<tr><td><span class="phase-tag ${esc(p.phase.toLowerCase())}">${esc(p.phase)}</span><strong>Fasa ${esc(p.phase)}</strong></td><td><strong>${num(p.power == null ? null : p.power / 1000)} <span class="muted">kW</span></strong></td><td>${num(p.voltage, 1)} <span class="muted">V</span></td><td>${num(p.current)} <span class="muted">A</span></td><td>${num(p.pf)}</td><td>${num(p.frequency, 1)} <span class="muted">Hz</span></td></tr>`).join('');
    const currents = sample.phases.map((p) => p.current).filter((v) => v != null);
    const avg = currents.reduce((a, b) => a + Math.abs(b), 0) / (currents.length || 1);
    const imbalance = avg >= 1 ? Math.max(...currents.map((v) => Math.abs(Math.abs(v) - avg))) / avg * 100 : 0;
    $('insight-text').textContent = !sample.fresh ? 'Data perangkat sedang tidak terkini. Periksa koneksi sebelum menilai kondisi beban.' : `Deviasi arus antar-fasa saat ini ${num(imbalance, 1)}% terhadap rata-rata. Pantau polanya sebelum mengevaluasi pembagian beban bersama teknisi.`;
  }
  $('export-csv').href = '/shelly/api/export?' + qs({ days: 30 });
}
function chartOptions() {
  const phone = window.matchMedia('(max-width: 767px)').matches;
  return { responsive: true, maintainAspectRatio: false, animation: false, interaction: { mode: 'index', intersect: false }, plugins: { legend: { display: false }, tooltip: { backgroundColor: '#173c34', padding: 12, titleFont: { size: 12 }, bodyFont: { size: 12 } } }, scales: { x: { grid: { display: false }, border: { display: false }, ticks: { color: '#637460', font: { size: phone ? 12 : 10 }, maxTicksLimit: phone ? 4 : 7, maxRotation: 0 } }, y: { beginAtZero: true, border: { display: false }, grid: { color: '#edf0e9', drawTicks: false }, ticks: { color: '#637460', font: { size: phone ? 12 : 10 }, padding: 10, maxTicksLimit: 5 } } } };
}
function smoothPowerPoints(points, bucketSeconds, windowSize) {
  const radius = Math.floor(windowSize / 2), keys = ['power', 'a', 'b', 'c'], result = [];
  for (let start = 0; start < points.length;) {
    let end = start + 1;
    while (end < points.length && points[end].ts - points[end - 1].ts <= bucketSeconds * 1.5) end++;
    for (let i = start; i < end; i++) {
      const point = { ...points[i] };
      for (const key of keys) {
        if (point[key] == null) continue;
        const values = points.slice(Math.max(start, i - radius), Math.min(end, i + radius + 1)).map((p) => p[key]).filter((value) => value != null);
        point[key] = values.reduce((sum, value) => sum + value, 0) / values.length;
      }
      result.push(point);
    }
    start = end;
  }
  return result;
}
function renderPower(history) {
  state.history = history;
  if (!window.Chart) { toast('Pustaka grafik belum termuat. Silakan muat ulang.', true); return; }
  const points = history.points;
  $('chart-empty').hidden = points.length >= 2;
  const smoothWindow = { '24h': 5, '7d': 7, '30d': 5 }[state.period] || 5;
  const visualPoints = smoothPowerPoints(points, history.bucket_seconds, smoothWindow), expanded = [];
  visualPoints.forEach((p, i) => { if (i && p.ts - visualPoints[i - 1].ts > history.bucket_seconds * 1.5) expanded.push({ ts: visualPoints[i - 1].ts + history.bucket_seconds, power: null, a: null, b: null, c: null }); expanded.push(p); });
  const datasets = [['power', 'Total', '#167568', []], ['a', 'Fasa A', '#ba8b48', [5, 4]], ['b', 'Fasa B', '#6787ae', [2, 3]], ['c', 'Fasa C', '#b389a7', [8, 4]]].map(([key, label, color, dash], index) => ({ label, data: expanded.map((p) => ({ x: p.ts * 1000, y: p[key] == null ? null : p[key] / 1000 })), borderColor: color, backgroundColor: index ? color : '#1675680d', borderDash: dash, borderWidth: index ? 1.5 : 2.5, borderCapStyle: 'round', borderJoinStyle: 'round', pointRadius: points.length < 10 ? 2 : 0, pointHoverRadius: 4, fill: index === 0, cubicInterpolationMode: 'monotone', spanGaps: false }));
  const options = chartOptions();
  options.scales.x.type = 'linear';
  options.scales.x.ticks.callback = (v) => new Intl.DateTimeFormat('id-ID', { timeZone: 'Asia/Jakarta', ...(state.period === '24h' ? { hour: '2-digit', minute: '2-digit' } : { day: '2-digit', month: 'short' }) }).format(new Date(v));
  options.plugins.tooltip.callbacks = { title: (items) => date(items[0].parsed.x / 1000) + ' WIB', label: (item) => `${item.dataset.label}: ${num(item.parsed.y)} kW` };
  if (state.powerChart) { state.powerChart.data.datasets = datasets; state.powerChart.options = options; state.powerChart.update(); }
  else state.powerChart = new Chart($('power-chart'), { type: 'line', data: { datasets }, options });
  $('chart-data').innerHTML = '<table><thead><tr><th>Waktu WIB</th><th>Total kW</th><th>A kW</th><th>B kW</th><th>C kW</th></tr></thead><tbody>' + points.map((p) => `<tr><td>${date(p.ts)}</td><td>${num(p.power / 1000)}</td><td>${num(p.a == null ? null : p.a / 1000)}</td><td>${num(p.b == null ? null : p.b / 1000)}</td><td>${num(p.c == null ? null : p.c / 1000)}</td></tr>`).join('') + '</tbody></table>';
}
const dailyDayFormat = new Intl.DateTimeFormat('id-ID', {timeZone:'Asia/Jakarta', weekday:'short', day:'numeric', month:'short', year:'numeric'});
const formatDailyDay = day => dailyDayFormat.format(new Date(`${day}T00:00:00+07:00`));
const AVERAGE_WAITING_TEXT = 'Menunggu data untuk rata-rata.';
function averageShortSentence(summary, billing) {
  const days = summary.complete_days ? `Rata-rata dari ${summary.complete_days} hari selesai` : 'Rata-rata belum tersedia';
  const priceNote = !billing?.configured ? 'tarif belum diatur'
    : summary.complete_days && summary.average_cost == null ? 'biaya sebagian hari belum dapat dihitung'
    : 'biaya memakai tarif saat ini, belum pajak';
  return `${days} · ${priceNote}.`;
}
function setAverageNote(prefix, shortText, fullText) {
  const note = $(prefix+'-average-note');
  note.querySelector('[data-average-short]').textContent = shortText;
  note.querySelector('[data-average-full]').textContent = fullText;
}
function renderDailyAverage(summary, prefix, billing) {
  $(prefix+'-average-energy').textContent = num(summary?.average_kwh);
  $(prefix+'-average-cost').textContent = money(summary?.average_cost);
  if (!summary) { setAverageNote(prefix, AVERAGE_WAITING_TEXT, AVERAGE_WAITING_TEXT); return; }
  const basis = summary.complete_days
    ? `Rata-rata dari ${summary.complete_days} hari selesai dengan cakupan 24 jam, tanpa reset (${summary.start_day}–${summary.end_day} WIB).`
    : `Belum ada hari selesai dengan cakupan 24 jam tanpa reset pada ${summary.start_day}–${summary.end_day} WIB; rata-rata belum tersedia.`;
  const quality = `${summary.recorded_days}/${summary.calendar_days} hari memiliki data; ${summary.partial_days} hari lampau parsial dan ${summary.missing_days} hari tanpa cakupan tidak menjadi pembagi. Hari ini juga tidak dihitung dalam rata-rata.`;
  const estimates = summary.estimated_complete_days ? ` ${summary.estimated_complete_days} hari dalam rata-rata memiliki alokasi estimasi; cakupan bukan uptime jaringan.` : '';
  const price = !billing?.configured ? ' Tarif belum diatur; estimasi rupiah belum tersedia.'
    : summary.complete_days && summary.average_cost == null ? ' Biaya sebagian hari belum dapat dihitung; rata-rata Rp tidak memakai subset hari.'
    : ' Estimasi memakai tarif saat ini, belum termasuk pajak, rekening minimum, dan biaya reaktif.';
  setAverageNote(prefix, averageShortSentence(summary, billing), `${basis} ${quality}${estimates}${price}`);
}
// Kolom hasil produksi di Histori: kg, Rp/kg dan kWh/kg per hari produksi dan per bulan.
(() => {
  const empty = '<td>—</td><td>—</td><td>—</td>';
  const RATINGS = { efficient: ['good', 'Efisien'], attention: ['warning', 'Perlu perhatian'], wasteful: ['danger', 'Boros'] };
  const rating = (value) => RATINGS[value] ? ` <span class="badge ${RATINGS[value][0]}">${RATINGS[value][1]}</span>` : '';
  const efficiencyCell = (p) => `<td>${num(p.kwh_per_kg, 3)}${rating(p.rating)}</td>`;
  // Inline (bukan blok) agar tinggi baris harian tetap ringkas.
  const note = (text) => text ? ` <span class="daily-reason">${esc(text)}</span>` : '';
  const monthNote = (text) => text ? `<small class="daily-quality">${esc(text)}</small>` : '';

  function dayNote(p) {
    if (p.open_periods) return 'Shift masih berjalan';
    if (p.missing_periods) return `${p.reported_periods}/${p.period_count} shift dilaporkan`;
    if (p.kg != null && !p.ratio_ready) return 'Energi shift belum lengkap';
    return '';
  }

  function dayCells(p) {
    if (!p) return empty;
    const kg = p.kg == null ? '—' : `<strong>${num(p.kg, 1)} kg</strong>`;
    return `<td>${kg}${note(dayNote(p))}</td><td>${money(p.rp_per_kg)}</td>${efficiencyCell(p)}`;
  }

  function monthCells(p) {
    if (!p) return empty;
    const kg = p.kg == null ? '—' : `<strong>${num(p.kg, 0)} kg</strong>`;
    const shifts = [p.missing_shifts ? `${p.reported_shifts}/${p.expected_shifts} shift dilaporkan` : '',
      p.ratio_ready ? `Rp/kg & kWh/kg dari ${p.ratio_shifts} shift` : ''].filter(Boolean).join(' · ');
    return `<td>${kg}${monthNote(shifts)}</td><td>${money(p.rp_per_kg)}</td>${efficiencyCell(p)}`;
  }

  function efficiencyNote(targets) {
    return targets
      ? `Penilaian kWh/kg: Efisien ≤ ${num(targets.target, 3)} · Perlu perhatian ≤ ${num(targets.limit, 3)} · Boros > ${num(targets.limit, 3)}. Diatur admin di Pengaturan → Energi & biaya.`
      : 'Penilaian efisiensi belum diatur. Admin dapat mengisi target dan batas kWh/kg di Pengaturan → Energi & biaya.';
  }

  window.historyProduction = { dayCells, monthCells, efficiencyNote, columns: 3 };
})();
function renderHistory(h) {
  const tou = h.billing?.tariff_mode === 'tou';
  const summary = h.daily_summary;
  $('history-total-energy').textContent = num(summary?.total_kwh);
  $('history-total-cost').textContent = money(summary?.total_cost);
  $('daily-history-range').textContent = summary ? `${summary.start_day}–${summary.end_day} WIB · meter terpilih · ${summary.calendar_days} tanggal kalender` : '30 tanggal terakhir · WIB';
  renderDailyAverage(summary, 'history', h.billing);
  $('history-efficiency-note').textContent = window.historyProduction.efficiencyNote(h.efficiency);
  document.querySelectorAll('[data-tou-column]').forEach(el => el.hidden = !tou);
  $('history-table').innerHTML = h.daily.length ? [...h.daily].reverse().map((d) => {
    const missing = tou && d.tariff_unknown_seconds > .01;
    const estimated = d.estimated_seconds || d.tariff_estimated_seconds;
    const observed = d.seconds > 0;
    const status = {complete:'Lengkap · 24 jam',partial:'Hari parsial',ongoing:'Hari berjalan',missing:'Tanpa cakupan'}[d.day_status] || 'Cakupan tercatat';
    const quality = [d.resets ? 'Counter reset' : '', missing ? 'Detail waktu tarif tidak lengkap' : '', estimated ? 'Ada alokasi estimasi' : ''].filter(Boolean).join(' · ');
    const reasons = [d.resets ? 'Counter reset' : '', missing ? 'Detail waktu tarif tidak lengkap' : ''].filter(Boolean);
    return `<tr><td><time datetime="${esc(d.day)}">${esc(formatDailyDay(d.day))}</time></td><td><strong>${num(observed ? d.kwh : null)} kWh</strong></td>${tou ? `<td>${num(observed ? d.lwbp_kwh : null)} kWh</td><td>${num(observed ? d.wbp_kwh : null)} kWh</td>` : ''}<td>${money(observed ? d.cost : null)}</td>${window.historyProduction.dayCells(d.production)}<td><span class="badge ${d.day_status !== 'complete' || quality ? 'warning' : 'neutral'}">${esc(status)}</span> <span class="daily-hours">${num(d.seconds / 3600, 2)} jam</span>${reasons.map(r => ` <span class="daily-reason">${esc(r)}</span>`).join('')}${estimated ? ' <span class="daily-quality-note" role="img" aria-label="Ada alokasi estimasi" title="Ada alokasi estimasi">ⓘ</span>' : ''}</td></tr>`;
  }).join('') : `<tr><td colspan="${tou ? 9 : 7}" class="empty-state"><div class="empty-state-body"><strong>Histori Anda dimulai di sini.</strong>Energi akan tercatat setelah dua pembacaan meter yang berbeda. Tidak ada data contoh yang ditampilkan.</div></td></tr>`;
  if (!window.Chart) return;
  const datasets = [{ label: 'Energi', data: h.daily.map((d) => d.seconds > 0 ? d.kwh : null), backgroundColor: '#6a9682', borderRadius: 5, maxBarThickness: 46 }];
  const options = chartOptions(); options.scales.y.title = {display:true,text:'kWh'};
  options.plugins.tooltip.callbacks = { label: (item) => `${num(item.parsed.y)} kWh` };
  if (state.dailyChart) { state.dailyChart.data = { labels: h.daily.map((d) => d.day), datasets }; state.dailyChart.update(); }
  else state.dailyChart = new Chart($('daily-chart'), { type: 'bar', data: { labels: h.daily.map((d) => d.day), datasets }, options });
}
const monthName = (tag) => new Intl.DateTimeFormat('id-ID', { timeZone: 'Asia/Jakarta', month: 'long', year: 'numeric' }).format(new Date(Date.UTC(+tag.slice(0, 4), +tag.slice(5, 7) - 1, 1)));
function renderMonthly(data) {
  const tou = data.billing?.tariff_mode === 'tou';
  document.querySelectorAll('[data-tou-column]').forEach(el => el.hidden = !tou);
  const months = data.months || [];
  $('monthly-span').textContent = months.length ? `${months.length} bulan` : '—';
  $('monthly-range').textContent = months.length
    ? `${monthName(months[0].month)} – ${monthName(months[months.length - 1].month)} · meter terpilih · WIB`
    : 'Sejak pencatatan pertama · WIB';
  $('monthly-table').innerHTML = months.length ? months.map((m) => {
    const observed = m.recorded_days > 0;
    const expected = m.ongoing ? m.elapsed_days : m.day_count;
    const allRecorded = observed && m.recorded_days === expected;
    const dirty = !!m.resets || !!(m.estimated_seconds || m.tariff_estimated_seconds) || !!m.unpriced_days;
    const status = !observed ? 'Tanpa cakupan' : m.ongoing ? 'Bulan berjalan' : allRecorded ? 'Lengkap' : 'Sebagian tercatat';
    const quality = [
      `${m.recorded_days}/${expected} hari tercatat`,
      m.resets ? `${m.resets}× counter reset` : '',
      m.estimated_seconds || m.tariff_estimated_seconds ? `${num((m.estimated_seconds + m.tariff_estimated_seconds) / 3600, 2)} jam alokasi estimasi` : '',
      m.unpriced_days ? `${m.unpriced_days} hari tanpa harga` : '',
    ].filter(Boolean).join(' · ');
    const unseen = !allRecorded || dirty;
    return `<tr><td>${esc(monthName(m.month))}</td><td><strong>${num(observed ? m.kwh : null)} kWh</strong></td>${tou ? `<td>${num(observed ? m.lwbp_kwh : null)} kWh</td><td>${num(observed ? m.wbp_kwh : null)} kWh</td>` : ''}<td>${money(observed ? m.cost : null)}</td>${window.historyProduction.monthCells(m.production)}<td>${num(m.coverage, 1)}%</td><td><span class="badge ${unseen ? 'warning' : 'neutral'}">${esc(status)}</span>${quality ? `<small class="daily-quality">${esc(quality)}</small>` : ''}</td></tr>`;
  }).join('') : `<tr><td colspan="${tou ? 10 : 8}" class="empty-state"><div class="empty-state-body"><strong>Menunggu data.</strong> Rekap bulanan muncul setelah ada hari yang tercatat.</div></td></tr>`;
  $('monthly-note').textContent = months.length
    ? `Rekap ${months.length} bulan dari hari yang tercatat; bulan berjalan belum final. Semua biaya memakai tarif yang saat ini dikonfigurasi, bukan rekonstruksi tarif masa lalu.` + (!data.billing?.configured ? ' Tarif belum diatur, estimasi biaya belum tersedia.' : ' Belum termasuk pajak, rekening minimum, dan biaya reaktif.')
    : 'Bulan akan muncul setelah meter mencatat hari pertama.';
  $('monthly-export').href = '/shelly/api/monthly/export?' + qs();
}
// Data meter untuk halaman aktif. Jawaban untuk meter/rentang yang sudah diganti tidak digambar.
async function refreshEnergy(currentPage) {
  const requested = state.device;
  const d = await api('dashboard?' + qs());
  if (!state.user || state.device !== requested) return;
  renderDashboard(d);
  const device = state.device, period = state.period;
  const isStale = () => !state.user || state.device !== device || state.period !== period;
  if (currentPage === 'overview') {
    const history = await api('history?' + qs({ period }));
    if (!isStale()) renderPower(history);
  }
  if (currentPage === 'history') {
    const history = await api('history?' + qs({ period: '30d', production: 'true' }));
    if (isStale()) return;
    renderHistory(history);
    const monthly = await api('monthly?' + qs());
    if (!isStale()) renderMonthly(monthly);
  }
  if (currentPage === 'alerts') await window.alertsPage?.refresh();
  if (currentPage === 'production') await window.productionPage?.refresh();
}
async function refresh() {
  if (!state.user) return;
  // Permintaan saat masih memuat dicatat, lalu dijalankan sesudahnya.
  if (state.busy) { state.refreshWanted = true; return; }
  state.busy = true; state.refreshWanted = false; $('refresh').disabled = true;
  const currentPage = state.page;
  try {
    if (currentPage === 'inventory') await window.productionWorkflow?.refresh();
    if (!state.user) return;
    // Inventory Control tidak boleh membaca dashboard/monitoring, tetapi laporan produksinya tetap dimuat.
    if (state.user.role === 'inventory') { if (currentPage === 'production') await window.productionPage?.refresh(); return; }
    if (currentPage === 'thermo') { $('global-error').hidden = true; await window.thermoPage?.refresh(); return; }
    await refreshEnergy(currentPage);
  } catch (e) {
    $('global-error').textContent = 'Pembaruan gagal: ' + e.message + ' Data sebelumnya mungkin tidak terkini.';
    $('global-error').hidden = false;
  } finally {
    state.busy = false; $('refresh').disabled = false;
    if (state.user && (state.refreshWanted || currentPage !== state.page)) refresh();
  }
}
function updateTariffFields() {
  const tou = $('tariff_mode').value === 'tou';
  $('tou-tariff-fields').hidden = !tou;
  $('flat-tariff-fields').hidden = tou;
  $('tariff').disabled = tou;
  for (const id of ['tariff_lwbp', 'tariff_wbp', 'wbp_start', 'wbp_end']) {
    $(id).disabled = !tou;
    $(id).required = tou;
  }
}
$('tariff_mode').addEventListener('change', updateTariffFields);
async function loadSettings() {
  const config = await api('settings');
  for (const [key, value] of Object.entries(config)) {
    const input = $(key); if (!input) continue;
    if (input.type === 'checkbox') input.checked = !!value; else input.value = value ?? '';
  }
  $('telegram_token').value = ''; $('clear_telegram').checked = false;
  $('token-note').textContent = config.telegram_configured ? 'Token sudah tersimpan terenkripsi. Kosongkan kolom ini untuk mempertahankannya.' : 'Token belum diatur. Disimpan terenkripsi dan tidak ditampilkan kembali.';
  updateTariffFields();
  state.settingsLoaded = true;
  $('save-settings').disabled = false;
  $('settings-feedback').textContent = '';
  captureSettingsBaseline();
}
// Unsaved-change markers for Pengaturan. The baseline is the form as loadSettings() left it.
const SETTINGS_DIRTY_NOTE = 'Ada perubahan yang belum disimpan.';
const SETTINGS_LEAVE_NOTE = 'Ada perubahan pengaturan yang belum disimpan. Tinggalkan halaman?';
function settingsFields() {
  return [...document.querySelectorAll('#settings-form input[name], #settings-form select[name]')];
}
// Normalized the way the save payload is: trimmed text, numeric value, checkbox state.
function settingsFieldValue(input) {
  if (input.type === 'checkbox') return input.checked;
  if (input.type === 'number') return input.value === '' ? '' : String(Number(input.value));
  return input.value.trim();
}
function settingsCategoryOf(input) {
  return input.closest('[data-section-group="settings"][data-section]')?.dataset.section;
}
function changedSettingsCategories() {
  const baseline = state.settingsBaseline;
  if (!baseline) return new Set();
  return new Set(settingsFields()
    .filter(input => settingsFieldValue(input) !== baseline[input.name])
    .map(settingsCategoryOf));
}
function isSettingsDirty() {
  return changedSettingsCategories().size > 0;
}
function captureSettingsBaseline() {
  state.settingsBaseline = Object.fromEntries(settingsFields().map(input => [input.name, settingsFieldValue(input)]));
  renderSettingsDirtyState();
}
function clearSettingsDirtyState() {
  state.settingsBaseline = null;
  renderSettingsDirtyState();
}
function restoreSettingsBaseline() {
  const saved = state.settingsBaseline;
  for (const input of settingsFields()) {
    if (input.type === 'checkbox') input.checked = saved[input.name];
    else input.value = saved[input.name];
  }
  updateTariffFields();
  renderSettingsDirtyState();
}
function renderSettingsDirtyState() {
  const changed = changedSettingsCategories();
  const isDirty = changed.size > 0;
  renderSettingsBar(isDirty);
  renderSettingsTabs(changed);
  syncLeaveWarning(isDirty);
  syncDirtyNote(isDirty);
}
const SETTINGS_BAR_TITLE = 'Pengaturan sistem';
function renderSettingsBar(isDirty) {
  document.querySelector('#settings-form .save-bar').classList.toggle('is-dirty', isDirty);
  $('settings-bar-title').textContent = isDirty ? SETTINGS_DIRTY_NOTE : SETTINGS_BAR_TITLE;
  $('settings-reset').hidden = !isDirty;
}
function renderSettingsTabs(marked) {
  document.querySelectorAll('.section-button[data-section-target^="settings:"]').forEach(button => {
    const isMarked = marked.has(button.dataset.sectionTarget.split(':')[1]);
    button.classList.toggle('has-changes', isMarked);
    if (isMarked) button.setAttribute('aria-label', `${button.textContent.trim()}, ada perubahan`);
    else button.removeAttribute('aria-label');
  });
}
function warnBeforeUnload(event) {
  event.preventDefault();
  event.returnValue = '';
}
// The listener exists only while there are unsaved edits, so a clean page reloads without a prompt.
function syncLeaveWarning(isDirty) {
  if (isDirty) window.addEventListener('beforeunload', warnBeforeUnload);
  else window.removeEventListener('beforeunload', warnBeforeUnload);
}
function syncDirtyNote(isDirty) {
  const feedback = $('settings-feedback');
  if (isDirty) feedback.textContent = SETTINGS_DIRTY_NOTE;
  else if (feedback.textContent === SETTINGS_DIRTY_NOTE) feedback.textContent = '';
}
// Leaving Pengaturan with unsaved edits asks first; accepting drops them back to the saved values.
function canLeaveSettings(nextPage) {
  if (nextPage === state.page || state.page !== 'settings' || !isSettingsDirty()) return true;
  if (!window.confirm(SETTINGS_LEAVE_NOTE)) return false;
  restoreSettingsBaseline();
  return true;
}
async function discardUnsavedSettings() {
  try { await loadSettings(); $('settings-feedback').textContent = 'Perubahan dibatalkan.'; }
  catch (error) { $('settings-feedback').textContent = error.message; toast(error.message, true); }
}
// Pengaturan: Akses Reimburse (admin only). The admin table helpers load after this file, so build on first use.
const GRANTABLE_ROLES = ['viewer', 'inventory', 'reimburse'];
const ROLE_LABELS = { admin: 'Administrator', viewer: 'Viewer', inventory: 'Inventory Control', kiosk: 'Ruang Produksi', gudang: 'Admin gudang', reimburse: 'Khusus Reimburse' };
let accountsUi;
function reimburseUi() {
  accountsUi ||= {
    table: adminTables.create('reimburse-accounts', {
      label: 'Akun', columns: ['Akun', 'Akses Reimburse'], search: a => a.username, status: a => a.reimburse ? 'yes' : 'no',
      filters: [['yes', 'Bisa membuka'], ['no', 'Tidak bisa']], empty: 'Belum ada akun.',
      cells: a => [`<strong>${esc(a.username)}</strong><small>${esc(ROLE_LABELS[a.role] || a.role)}</small>`, accessCell(a)],
    }),
    editor: adminTables.editor('reimburse-editor', { title: '+ Tambah akun Reimburse', field: 'reimburse-username', cancel: 'reimburse-reset', reset: () => $('reimburse-form').reset() }),
  };
  return accountsUi;
}
function accessCell(account) {
  if (account.role === 'admin') return '<span class="badge live">Selalu bisa</span>';
  if (!GRANTABLE_ROLES.includes(account.role)) return '<span class="badge neutral">Tidak bisa</span>';
  const name = esc(account.username);
  const remove = account.role === 'reimburse' ? `<button class="button danger-button" type="button" data-account-delete="${name}" aria-label="Hapus akun ${name}">Hapus akun</button>` : '';
  return `<div class="account-actions"><label class="check-label"><input type="checkbox" data-account-access="${name}" aria-label="Akses Reimburse untuk ${name}"${account.reimburse ? ' checked' : ''}> ${account.reimburse ? 'Diizinkan' : 'Tidak diizinkan'}</label>${remove}</div>`;
}
// Reimburse-only accounts are added after the built-in ones in the existing password form.
function addPasswordTargets(names) {
  const select = $('password-target'), selected = select.value;
  select.querySelectorAll('[data-reimburse]').forEach(option => option.remove());
  select.append(...names.map(name => {
    const option = new Option(name, name);
    option.dataset.reimburse = '';
    return option;
  }));
  if ([...select.options].some(option => option.value === selected)) select.value = selected;
}
function showReimburseStatus(message, error = false) {
  $('reimburse-feedback').textContent = message;
  $('reimburse-feedback').classList.toggle('form-error', error);
}
async function loadReimburseAccounts() {
  const user = state.user;
  if (user?.role !== 'admin') return;
  const { table } = reimburseUi();
  try {
    const accounts = await api('accounts');
    if (state.user !== user) return;
    table.set(accounts);
    addPasswordTargets(accounts.filter(a => a.role === 'reimburse').map(a => a.username));
  } catch (error) {
    if (state.user === user) showReimburseStatus(`Daftar akun gagal dimuat: ${error.message}`, true);
  }
}
function resetReimburseAccounts() {
  $('reimburse-delete-dialog').close();
  $('reimburse-delete-form').reset(); $('reimburse-form').reset(); showReimburseStatus('');
  accountsUi?.table.reset(); accountsUi?.editor.close(false);
}
async function changeReimburseAccess(box) {
  const user = state.user, name = box.dataset.accountAccess, allowed = box.checked;
  box.disabled = true;
  try {
    await api(`accounts/${name}/reimburse`, { method: 'PUT', body: JSON.stringify({ allowed }) });
    if (state.user === user) showReimburseStatus(`Akses Reimburse ${name} ${allowed ? 'diberikan' : 'dicabut'}.`);
  } catch (error) {
    if (state.user === user) { showReimburseStatus(error.message, true); toast(error.message, true); }
  }
  if (state.user !== user) return;
  // Reload from the server either way, so the switches never show an unsaved state.
  await loadReimburseAccounts();
  document.querySelector(`[data-account-access="${name}"]`)?.focus({ preventScroll: true });
}
$('reimburse-accounts').addEventListener('change', event => {
  const box = event.target.closest('[data-account-access]');
  if (box) changeReimburseAccess(box);
});
$('reimburse-accounts').addEventListener('click', event => {
  const button = event.target.closest('[data-account-delete]');
  if (!button) return;
  const name = button.dataset.accountDelete;
  $('reimburse-delete-form').reset(); $('reimburse-delete-feedback').textContent = '';
  $('reimburse-delete-context').textContent = `Akun "${name}" akan dihapus permanen dan langsung keluar dari semua perangkat.`;
  $('reimburse-delete-dialog').dataset.username = name;
  $('reimburse-delete-dialog').showModal();
});
$('reimburse-delete-close').addEventListener('click', () => $('reimburse-delete-dialog').close());
$('reimburse-delete-form').addEventListener('submit', async (e) => {
  e.preventDefault();
  const user = state.user, name = $('reimburse-delete-dialog').dataset.username, button = $('reimburse-delete-submit');
  button.disabled = true; $('reimburse-delete-feedback').textContent = '';
  try {
    await api(`accounts/${name}`, { method: 'DELETE', body: JSON.stringify({ current_password: $('reimburse-delete-password').value }) });
    if (state.user !== user) return;
    $('reimburse-delete-dialog').close(); $('reimburse-delete-form').reset();
    showReimburseStatus(`Akun ${name} dihapus.`); toast('Akun Reimburse dihapus.');
    await loadReimburseAccounts(); reimburseUi().table.focus();
  } catch (error) {
    if (state.user === user) $('reimburse-delete-feedback').textContent = error.message;
  } finally { button.disabled = false; }
});
$('reimburse-form').addEventListener('submit', async (e) => {
  e.preventDefault();
  const user = state.user, button = $('reimburse-save'), { editor } = reimburseUi();
  const username = $('reimburse-username').value.trim();
  button.disabled = true; editor.busy(true);
  try {
    await api('accounts', { method: 'POST', body: JSON.stringify({ username, password: $('reimburse-password').value, current_password: $('reimburse-admin-password').value }) });
    if (state.user !== user) return;
    $('reimburse-form').reset(); editor.close();
    showReimburseStatus(`Akun ${username} dibuat dan diberi akses Reimburse.`); toast('Akun Reimburse dibuat.');
    await loadReimburseAccounts();
  } catch (error) {
    if (state.user === user) { showReimburseStatus(error.message, true); toast(error.message, true); }
  } finally { button.disabled = false; editor.busy(false); }
});
$('login-form').addEventListener('submit', async (e) => {
  e.preventDefault(); const button = e.target.querySelector('button'); button.disabled = true; $('login-error').textContent = '';
  try {
    await api('login', { method: 'POST', body: JSON.stringify({ username: $('username').value.trim(), password: $('password').value }) });
    $('password').value = ''; await showApp(await api('me'));
  }
  catch (error) { $('login-error').textContent = error.message; }
  finally { button.disabled = false; }
});
$('logout').addEventListener('click', async () => { try { await api('logout', { method: 'POST' }); showLogin(); } catch (e) { toast(e.message, true); } });
document.querySelectorAll('[data-page]').forEach((b) => b.addEventListener('click', () => goPage(b.dataset.page)));
document.querySelectorAll('[data-go]').forEach((b) => b.addEventListener('click', () => goPage(b.dataset.go)));
document.querySelectorAll('[data-period]').forEach((b) => b.addEventListener('click', () => { state.period = b.dataset.period; document.querySelectorAll('[data-period]').forEach((el) => { el.classList.toggle('selected', el === b); el.setAttribute('aria-pressed', String(el === b)); }); refresh(); }));
$('device-select').addEventListener('change', () => { state.device = $('device-select').value; refresh(); });
$('refresh').addEventListener('click', refresh);
$('pause').addEventListener('click', () => { state.paused = !state.paused; $('pause').textContent = state.paused ? '▶ Lanjutkan tampilan' : 'Ⅱ Jeda tampilan'; $('pause').setAttribute('aria-pressed', String(state.paused)); toast(state.paused ? 'Pembaruan tampilan dijeda. Backend tetap mencatat energi.' : 'Pembaruan tampilan dilanjutkan.'); if (!state.paused) refresh(); });
$('toggle-data').addEventListener('click', () => { $('chart-data').hidden = !$('chart-data').hidden; $('toggle-data').setAttribute('aria-expanded', String(!$('chart-data').hidden)); $('toggle-data').textContent = $('chart-data').hidden ? 'Lihat tabel data ↗' : 'Sembunyikan tabel ↑'; });
for (const type of ['input', 'change']) {
  $('settings-form').addEventListener(type, () => { if (state.settingsLoaded) renderSettingsDirtyState(); });
}
$('settings-reset').addEventListener('click', discardUnsavedSettings);
// Validate one field at a time after revealing its category, including closed help.
$('settings-form').noValidate = true;
$('settings-form').addEventListener('submit', async (e) => {
  e.preventDefault();
  if (!state.settingsLoaded) return;
  const invalid = e.target.querySelector('input:invalid, select:invalid');
  if (invalid) { revealField(invalid); renderSettingsTabs(new Set([...changedSettingsCategories(), settingsCategoryOf(invalid)])); invalid.focus(); invalid.reportValidity(); return; }
  const button = $('save-settings'); button.disabled = true;
  button.textContent = 'Menyimpan…';
  const body = {};
  for (const input of e.target.querySelectorAll('input, select')) {
    // Keep inactive tariff values in the backend; don't validate hidden fields.
    if (input.disabled || !input.name) continue;
    body[input.name] = input.type === 'checkbox' ? input.checked : input.type === 'number' ? (input.value === '' ? null : Number(input.value)) : input.type === 'time' ? (input.value || null) : input.value.trim();
  }
  try { await api('settings', { method: 'PUT', body: JSON.stringify(body) }); await loadSettings(); $('settings-feedback').textContent = 'Pengaturan berhasil disimpan.'; toast('Pengaturan berhasil disimpan.'); await refresh(); }
  catch (error) { $('settings-feedback').textContent = error.message; toast(error.message, true); }
  finally { button.disabled = !state.settingsLoaded; button.textContent = 'Simpan pengaturan'; }
});
$('test-telegram').addEventListener('click', async () => {
  if (!confirm('Kirim satu pesan tes ke chat Telegram yang sudah disimpan?')) return;
  $('test-telegram').disabled = true;
  try { await api('telegram/test', { method: 'POST' }); toast('Pesan tes berhasil dikirim.'); } catch (e) { toast(e.message, true); } finally { $('test-telegram').disabled = false; }
});
$('password-form').addEventListener('submit', async (e) => {
  e.preventDefault(); const button = e.target.querySelector('button'); button.disabled = true;
  try {
    const result = await api('password', { method: 'POST', body: JSON.stringify({ current_password: $('current-password').value, new_password: $('new-password').value, target: $('password-target').value }) });
    e.target.reset(); toast('Kata sandi diperbarui. Sesi akun tujuan telah dikeluarkan.'); if (result.logout) showLogin();
  } catch (error) { $('password-feedback').textContent = error.message; toast(error.message, true); } finally { button.disabled = false; }
});
// Tick yang jatuh saat masih memuat dilewati; hanya permintaan pengguna yang diantrekan.
setInterval(() => { if (!document.hidden && !state.paused && !state.busy) refresh(); }, 30000);
(async () => { try { await showApp(await api('me')); } catch { showLogin(); } })();

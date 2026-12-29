import puppeteer from 'puppeteer-core';
import assert from 'node:assert/strict';

const base = process.env.TEST_URL, day = process.env.TEST_DAY;
assert.match(base, /^http:\/\/localhost:\d+$/);
const browser = await puppeteer.connect({browserURL:'http://127.0.0.1:9223'});
const context = await browser.createBrowserContext(), page = await context.newPage();
const errors = [], external = [], saved = [];
let mode = 'ready', held = null, settingsOverride = null, monthMode = 'real', heldMonth = null;
let settingsMode = 'ok', heldSettings = null, settingsReads = 0, settingsWrites = 0, reportReads = 0;

const at = (date, clock) => Date.parse(`${date}T${clock}:00+07:00`) / 1000;
const shiftDay = (date, offset) => new Date(Date.parse(`${date}T00:00:00Z`) + offset * 86400000).toISOString().slice(0, 10);
const span = (start, end) => ({start, end, minutes:(end - start) / 60});

// Contoh sesuai kontrak GET production/ratings.
function sample(date) {
  const start = at(date, '07:00'), middle = start + 12 * 3600, end = start + 24 * 3600;
  const stops1 = [span(at(date, '08:04'), at(date, '10:19')), span(at(date, '13:00'), at(date, '13:04'))];
  const stops2 = [span(at(date, '19:01'), at(date, '19:23'))];
  const breaks = [{start:at(date, '12:00'), end:at(date, '13:00')}, {start:at(shiftDay(date, 1), '00:00'), end:at(shiftDay(date, 1), '01:00')}];
  const quiet = [...stops1, ...stops2, ...breaks];
  const points = [];
  for (let ts = start, i = 0; ts <= end; ts += 600, i++) {
    if (ts > start + 16 * 3600 && ts < start + 16.7 * 3600) continue; // jeda data meter
    const idle = quiet.some(s => ts >= s.start && ts < s.end);
    points.push({ts, kw:idle ? 19 + (i % 3) : 42 + 9 * Math.sin(i / 3) + (i % 4)});
  }
  const shift = (number, from, kg, ratio, rating, stops, stopMinutes) => ({start:from, end:from + 12 * 3600, shift_number:number, kg, kwh_per_kg:ratio,
    finished:true, in_progress:false, status:'active', rating, stop_minutes:stopMinutes, unobserved_minutes:number === 2 ? 42 : 0, stops});
  const ratio = (index, row) => [.544, .51, .497, .466, .585, .601, .587, .638, .471, .473, .517, .52, .598, .771][(index + row * 5) % 14];
  const history = Array.from({length:14}, (_, i) => ({day:shiftDay(date, i - 13), shifts:[1, 2].map(number => {
    const value = i === 9 && number === 2 ? null : i === 13 ? [.771, .529][number - 1] : ratio(i, number);
    return {shift_number:number, start:at(shiftDay(date, i - 13), number === 1 ? '07:00' : '19:00'), kg:value == null ? null : 800,
      kwh_per_kg:value, rating:value == null ? null : value > .6 ? 'poor' : value <= .5 ? 'excellent' : 'normal', stop_minutes:30};
  })}));
  return {day:date, ready:true, criteria:{target:.5, limit:.6, min_kg:800, max_stop_minutes:60, stop_power_kw:25, stop_min_minutes:10,
    breaks:[['12:00', '13:00'], ['00:00', '01:00']]}, rating:'poor', kg:1450, kwh_per_kg:.617, stop_minutes:161,
    shifts:[shift(1, start, 525, .771, 'poor', stops1, 139), shift(2, middle, 925, .529, 'normal', stops2, 22)],
    points, breaks, history, counts:{excellent:4, normal:13, poor:8}};
}

const variants = {
  ready: sample,
  noMeter: date => ({...variants.notReady(date), criteria:sample(date).criteria, shifts:[], points:[], breaks:[], history:[], stop_minutes:null}),
  notReady: date => {
    const data = sample(date);
    return {...data, ready:false, rating:null, criteria:{...data.criteria, target:null, limit:null},
      shifts:data.shifts.map(s => ({...s, rating:null})), counts:{excellent:0, normal:0, poor:0}};
  },
  running: date => {
    const data = sample(date), [first, second] = data.shifts;
    return {...data, rating:null, kg:null, kwh_per_kg:null, shifts:[
      {...first, kg:null, kwh_per_kg:null, rating:null, status:'missing', stops:[], stop_minutes:0},
      {...second, kg:null, kwh_per_kg:null, rating:null, status:'missing', finished:false, in_progress:true}]};
  },
  hostile: date => ({...sample(date), shifts:sample(date).shifts.map(s => ({...s, shift_number:'<img src=x onerror=alert(1)>'}))}),
};

// Contoh sesuai kontrak GET production/month-total.
const monthSample = changes => ({month:'2026-12', kg:12345.5, expected_shifts:40, reported_shifts:38, missing_shifts:2, ...changes});
const months = {
  full: monthSample(),
  empty: monthSample({kg:null, expected_shifts:3, reported_shifts:0, missing_shifts:3}),
  first: monthSample({kg:null, expected_shifts:0, reported_shifts:0, missing_shifts:0}),
};

const json = (request, body, status = 200) => request.respond({status, contentType:'application/json', body:JSON.stringify(body)});
function intercept(request) {
  const url = new URL(request.url());
  if (url.origin !== base && url.protocol !== 'data:') { external.push(url.href); return request.abort(); }
  if (url.pathname.endsWith('/api/production/month-total') && monthMode !== 'real') {
    if (monthMode === 'fail') return json(request, {detail:'Total belum dapat dihitung.'}, 500);
    if (monthMode === 'hold') { heldMonth = () => json(request, months.full); return; }
    return json(request, months[monthMode]);
  }
  if (url.pathname.endsWith('/api/production/ratings') && mode !== 'real') {
    const asked = url.searchParams.get('day');
    if (mode === 'fail') return json(request, {detail:'Nilai belum dapat dihitung.'}, 500);
    if (mode === 'hold' && asked === day) { held = () => json(request, sample(asked)); return; }
    return json(request, (variants[mode] || sample)(asked));
  }
  if (url.pathname.endsWith('/api/production/report')) reportReads++;
  if (url.pathname.endsWith('/api/settings')) return interceptSettings(request);
  return request.continue();
}
function interceptSettings(request) {
  const write = request.method() === 'PUT';
  if (write) settingsWrites++; else settingsReads++;
  const answer = () => {
    if (!settingsOverride) return request.continue();
    if (write) { saved.push(JSON.parse(request.postData())); settingsOverride = {...settingsOverride, ...saved.at(-1)}; }
    return json(request, settingsOverride);
  };
  if (settingsMode === 'hold' && !write) {
    heldSettings = fail => fail ? json(request, {detail:'Pengaturan belum dapat dibaca.'}, 500) : answer();
    return;
  }
  if (settingsMode === 'reject' && write) return json(request, {detail:'Penyimpanan ditolak.'}, 400);
  return answer();
}

page.on('pageerror', error => errors.push(error.message));
page.on('console', message => { if (message.type() === 'error' && !message.text().startsWith('Failed to load resource')) errors.push(message.text()); });
// Dialog hanya sah bila test menyiapkan jawabannya lebih dulu.
let dialogReply = null;
const dialogs = [];
page.on('dialog', async dialog => {
  if (dialogReply === null) errors.push('unexpected dialog ' + dialog.message());
  dialogs.push(dialog.message());
  await (dialogReply ? dialog.accept() : dialog.dismiss());
});
await page.setRequestInterception(true);
page.on('request', intercept);

const ready = () => page.waitForFunction(() => !document.getElementById('refresh').disabled);
const settle = () => new Promise(resolve => setTimeout(resolve, 300));
const text = selector => page.$eval(selector, e => e.textContent.replace(/\s+/g, ' ').trim());
const texts = selector => page.$$eval(selector, all => all.map(e => e.textContent.replace(/\s+/g, ' ').trim()));
const click = async selector => { await page.$eval(selector, e => e.scrollIntoView({block:'center'})); await page.click(selector); await settle(); };
async function login(user) {
  await page.type('#username', user); await page.type('#password', `isolated-${user}-password`);
  await page.click('#login-form button'); await page.waitForSelector('#app-screen:not([hidden])'); await ready();
}
async function openReport(date) {
  await click('[data-page="production"]'); await ready();
  await showDay(date);
}
async function showDay(date) {
  await page.$eval('#production-day', (e, value) => { e.value = value; }, date);
  await click('#production-filter button[type="submit"]'); await ready(); await settle();
  if (mode === 'fail' || mode === 'hold') return;
  // Tunggu panel benar-benar menampilkan tanggal ini, bukan sisa tanggal sebelumnya.
  await page.waitForFunction(asked => {
    const expected = new Intl.DateTimeFormat('id-ID', {timeZone:'Asia/Jakarta', weekday:'long', day:'numeric', month:'long'}).format(new Date(`${asked}T00:00:00+07:00`));
    return !document.getElementById('shift-rating-body').hidden && document.getElementById('shift-rating-day-label').textContent.endsWith(expected);
  }, {}, date);
}
// Dibandingkan dengan lebar viewport: pada emulasi ponsel innerWidth ikut melebar bila konten meluap.
const noOverflow = async () => assert.ok(await page.evaluate(() => document.documentElement.scrollWidth) <= page.viewport().width, 'page overflows horizontally');
const smallText = (selector = '#shift-rating *:not(canvas), #shift-rating-history-section *') => page.$$eval(selector, all => all.filter(e => e.checkVisibility()
  && [...e.childNodes].some(n => n.nodeType === 3 && n.textContent.trim()) && parseFloat(getComputedStyle(e).fontSize) < 12)
  .map(e => e.tagName + ':' + e.textContent.trim()));
const colors = selector => page.$eval(selector, e => [getComputedStyle(e).backgroundColor, getComputedStyle(e).color]);

const longDay = date => new Intl.DateTimeFormat('id-ID', {timeZone:'Asia/Jakarta', weekday:'long', day:'numeric', month:'long'}).format(new Date(`${date}T00:00:00+07:00`));
// Angka dari production/report untuk TEST_DAY: 1.600 kg, 960 kWh, tarif Rp1.000.
async function checkReportFigures() {
  assert.equal(await text('#production-kg'), '1.600,000');
  assert.equal(await text('#production-intensity'), '0,600');
  assert.match(await text('#production-unit-cost'), /^Rp\s600$/);
  assert.ok((await text('#production-count')).startsWith('2 shift dilaporkan · 0 belum diisi'));
}
const ratingParts = () => Promise.all(['#shift-rating-day-chip', '#production-target-note', '#production-stop', '#production-stop-note'].map(text));
const sections = () => page.$$eval('#shift-rating-body, #shift-rating-history-section', all => all.map(e => e.hidden));

async function setMonth(next) {
  monthMode = next;
  await page.$eval('#refresh', e => e.click()); await ready(); await settle();
}
const monthCard = () => Promise.all(['#production-month-title', '#production-month-kg', '#production-month-note'].map(text));

async function checkMonthCard() {
  // Backend asli dulu: tanggal contoh bisa jatuh di bulan sebelumnya, jadi dibandingkan dengan API.
  const data = await page.evaluate(async () => (await fetch('/shelly/api/production/month-total')).json());
  const name = new Intl.DateTimeFormat('id-ID', {timeZone:'UTC', month:'long', year:'numeric'}).format(new Date(`${data.month}-01T00:00:00Z`));
  assert.equal(await text('#production-month-title'), `Total produksi ${name}`);
  assert.equal(await text('#production-month-kg'), data.kg == null ? '—' : new Intl.NumberFormat('id-ID', {maximumFractionDigits:3}).format(data.kg));
  if (data.expected_shifts) assert.ok((await text('#production-month-note')).includes(`${data.reported_shifts} dari ${data.expected_shifts} shift selesai sudah dilaporkan.`));
  await setMonth('empty');
  assert.deepEqual(await monthCard(), ['Total produksi Desember 2026', '—', 'Belum ada laporan produksi bulan ini. 0 dari 3 shift selesai sudah dilaporkan.']);
  await setMonth('first');
  assert.equal(await text('#production-month-note'), 'Belum ada laporan produksi bulan ini. Belum ada shift selesai bulan ini.');
  await setMonth('full');
  assert.deepEqual(await monthCard(), ['Total produksi Desember 2026', '12.345,5', '38 dari 40 shift selesai sudah dilaporkan.']);
  // Gagal hanya mengenai kartu ini; laporan harian tetap utuh.
  await setMonth('fail');
  assert.equal(await text('#production-month-note'), 'Total bulan ini gagal dimuat: Total belum dapat dihitung. Angka yang tampil mungkin tidak terkini.');
  assert.equal(await text('#production-month-kg'), '12.345,5');
  assert.equal(await text('#production-error'), '');
  assert.ok(!(await text('#global-error')).includes('Total belum dapat dihitung'));
  await checkReportFigures();
  await setMonth('real');
}

async function checkReady(width) {
  await noOverflow();
  assert.equal(await text('#shift-rating-error'), '');
  assert.equal(await text('#shift-rating-day-chip'), 'Jelek');
  assert.deepEqual(await colors('#shift-rating-day-chip .rating-chip'), ['rgb(243, 203, 168)', 'rgb(95, 42, 5)']);
  // Angka dari laporan, bukan dari ratings tiruan (1.450 kg, 0,617); chip, berhenti, catatan target dari ratings.
  await checkReportFigures();
  assert.deepEqual(await ratingParts(), ['Jelek', 'Di atas batas 0,600', '2 j 41 mnt', 'Shift 1: 2 j 19 mnt · Shift 2: 22 mnt']);
  assert.deepEqual(await texts('.shift-rating-card dt'), ['Berhenti', 'Berhenti']);
  assert.deepEqual(await texts('.shift-rating-card .rating-chip'), ['Jelek', 'Normal']);
  assert.ok((await texts('.shift-rating-stops li')).includes('08.04–10.19 · 2 j 15 mnt'));
  assert.ok((await text('#shift-rating-shifts')).includes('42 mnt tanpa data meter'));
  assert.equal(await text('#shift-rating-breaks'), 'Waktu berhenti tidak termasuk istirahat 12.00–13.00 dan 00.00–01.00 WIB.');
  assert.equal(await page.$$eval('#shift-rating-history-body tr', rows => rows.length), 2);
  assert.equal(await page.$$eval('#shift-rating-history-head th', cells => cells.length), 15);
  assert.equal((await texts('.shift-rating-cell.is-empty')).length, 1);
  assert.deepEqual(await texts('#shift-rating-counts li'), ['Excellent 4 shift', 'Normal 13 shift', 'Jelek 8 shift']);
  assert.deepEqual(await colors('#shift-rating-counts .rating-excellent'), ['rgb(22, 117, 104)', 'rgb(255, 255, 255)']);
  assert.deepEqual(await smallText(), []);
  const chart = await page.$eval('#shift-rating-chart', canvas => {
    const c = Chart.getChart(canvas);
    return {points:c.data.datasets[0].data.length, hasGap:c.data.datasets[0].data.some(p => p.y === null), hours:c.scales.x.ticks.map(t => t.label), width:c.width};
  });
  assert.ok(chart.points > 100 && chart.hasGap && chart.width > 200, JSON.stringify(chart));
  assert.equal(chart.hours[0], '07.00');
  assert.ok((await text('#shift-rating-chart-summary')).startsWith('3 kali berhenti di luar istirahat'));
  if (width < 768) assert.ok(await page.$eval('#shift-rating-history', e => e.scrollWidth > e.clientWidth && e.scrollLeft > 0), 'newest days not shown');
  const order = await page.evaluate(() => ['production-month-card', 'production-filter', 'shift-rating-day', 'shift-rating-chart', 'shift-rating-shifts',
    'production-table', 'shift-rating-history', 'operator-recap', 'production-calculation-help'].map(id => document.getElementById(id).getBoundingClientRect().top));
  assert.ok(order.every((top, i) => i === 0 || order[i - 1] < top), 'panel position ' + order);
  const columns = await page.$$eval('.production-day-figures > div', all => new Set(all.map(e => Math.round(e.getBoundingClientRect().left))).size);
  assert.equal(columns, width < 768 ? 2 : 4);
}

// Angka ringkasan tidak boleh terpotong ke baris kedua, termasuk hasil belasan ton.
async function checkFigureLines() {
  for (const [width, columns] of [[320, 2], [820, 2], [1024, 4], [1210, 4], [1440, 4]]) {
    await page.setViewport({width, height:1000}); await settle();
    const lines = await page.$$eval('.production-day-figures strong', all => all.map(e => {
      const shown = e.textContent;
      if (e.id === 'production-kg') e.textContent = '12.500,000';
      const count = e.getClientRects().length;
      e.textContent = shown;
      return count;
    }));
    assert.deepEqual(lines, [1, 1, 1, 1], `summary figure wraps at ${width}`);
    assert.equal(await page.$$eval('.production-day-figures > div', all => new Set(all.map(e => Math.round(e.getBoundingClientRect().left))).size), columns, `columns at ${width}`);
    await noOverflow();
  }
}

// Backend asli: dua shift oleh satu operator, 1.600 kg dan 960 kWh.
async function checkOperatorRecap() {
  assert.equal(await text('#operator-recap-body'), '', 'recap must not load before it is opened');
  await click('#operator-recap > summary');
  await page.waitForFunction(() => document.getElementById('operator-recap-status').textContent.includes('shift dilaporkan'));
  await page.evaluate(value => { for (const id of ['operator-recap-start', 'operator-recap-end']) document.getElementById(id).value = value; }, day);
  await click('#operator-recap-form [type="submit"]');
  await page.waitForFunction(value => document.getElementById('operator-recap-status').textContent.startsWith(`${value} – ${value}`), {}, day);
  assert.equal(await text('#operator-recap-status'), `${day} – ${day} · 2 shift dilaporkan · 0 shift tanpa laporan`);
  assert.deepEqual(await texts('#operator-recap-body tr > *'),
    ['Budi', '0,600', '1.600', '960', '2', '2', '800', '60 mnt', 'Excellent 0 · Normal 1 · Jelek 1']);
  assert.ok((await page.$eval('#operator-recap-export', e => e.href)).endsWith(`export?start_day=${day}&end_day=${day}`));
  for (const width of [390, 1440]) {
    await page.setViewport({width, height:1000}); await settle(); // tanpa isMobile: mengubahnya memuat ulang halaman
    await noOverflow();
    await (await page.$('#operator-recap')).screenshot({path:`private/operator-recap-${width}.png`});
  }
}

// Muat ulang tidak boleh membuat ulang grafik, menggeser layar, atau mereset guliran kisi.
async function checkQuietRefresh() {
  const left = await page.$eval('#shift-rating-history', e => { e.scrollLeft = 40; return e.scrollLeft; });
  await page.evaluate(() => scrollTo(0, 500));
  const before = await page.evaluate(() => ({chart:Chart.getChart(document.getElementById('shift-rating-chart')).id,
    cell:(window.keptCell = document.querySelector('.shift-rating-cell')) && true, y:scrollY}));
  await page.$eval('#refresh', e => e.click()); await ready(); await settle();
  const after = await page.evaluate(() => ({chart:Chart.getChart(document.getElementById('shift-rating-chart')).id,
    cell:window.keptCell === document.querySelector('.shift-rating-cell'), y:scrollY, left:document.getElementById('shift-rating-history').scrollLeft}));
  assert.deepEqual(after, {...before, left});
}

const RULE_NAMES = ['efficiency_target_kwh_per_kg', 'efficiency_limit_kwh_per_kg', 'rating_min_kg', 'rating_max_stop_minutes',
  'stop_power_kw', 'stop_min_minutes', 'break_day_start', 'break_day_end', 'break_night_start', 'break_night_end'];
const LEAVE_NOTE = 'Ada perubahan pengaturan yang belum disimpan. Tinggalkan halaman?';
const inputValue = id => page.$eval('#' + id, e => e.value);
const ruleValues = () => page.$$eval('#production-rules-form input[name]', all => Object.fromEntries(all.map(e => [e.name, e.value])));
const setField = (id, value) => page.$eval('#' + id, (e, next) => { e.value = next; e.dispatchEvent(new Event('input', {bubbles:true})); }, value);
const leaveWarned = () => page.evaluate(() => {
  const event = new Event('beforeunload', {cancelable:true});
  window.dispatchEvent(event);
  return event.defaultPrevented;
});
const rulesState = () => page.evaluate(() => ({locked:document.getElementById('production-rules-fields').disabled,
  save:document.getElementById('production-rules-save').disabled, reset:document.getElementById('production-rules-reset').hidden}));
const LOCKED = {locked:true, save:true, reset:true}, CLEAN = {locked:false, save:false, reset:true};
const rulesLoaded = () => page.waitForFunction(() => !document.getElementById('production-rules-save').disabled);
const rulesSaid = part => page.waitForFunction(p => document.getElementById('production-rules-feedback').textContent.includes(p), {}, part);
const toggleRules = () => click('#production-rules-panel > summary');
const hidden = id => page.$eval('#' + id, e => e.hidden);
const settingsReady = () => page.waitForFunction(() => !document.getElementById('save-settings').disabled);
async function openSettings() { await click('[data-page="settings"]'); await settingsReady(); }
async function saveSettings() {
  await click('#save-settings');
  await page.waitForFunction(() => document.getElementById('settings-feedback').textContent.includes('berhasil'));
}
async function openManage() {
  await click('[data-page="production"]'); await ready();
  await click('.section-button[data-section-target="production:manage"]');
}
async function logout() { await click('#logout'); await page.waitForSelector('#login-screen:not([hidden])'); }
async function assertRulesCleared() {
  assert.deepEqual(Object.values(await ruleValues()), RULE_NAMES.map(() => ''));
  assert.deepEqual(await rulesState(), LOCKED);
  assert.equal(await page.$eval('#production-rules-panel', e => e.open), false);
  assert.equal(await text('#production-rules-feedback'), '');
  assert.equal(await leaveWarned(), false);
}

// Tautan lompat (fixed, di atas layar) ikut terpotret saat elemen lebih tinggi dari layar; sembunyikan sementara.
async function shootRules(width) {
  await page.$eval('.skip-link', e => { e.style.visibility = 'hidden'; });
  await (await page.$('#production-rules-panel')).screenshot({path:`private/tahap2-rules-${width}.png`});
  await page.$eval('.skip-link', e => { e.style.visibility = ''; });
}

// Tautan di Energi & biaya membuka panel; simpan terkunci sampai nilai termuat, dan gagal muat bisa diulang.
async function checkRulesLoading() {
  await openSettings();
  // Tautan tidak melewati pertanyaan perubahan belum disimpan milik Pengaturan.
  await setField('monthly_budget', '123');
  dialogReply = false; await click('#production-rules-link');
  assert.deepEqual(dialogs.splice(0), [LEAVE_NOTE]);
  assert.equal(await hidden('page-settings'), false);
  assert.equal(await inputValue('monthly_budget'), '123');
  assert.equal(await page.$eval('#production-rules-panel', e => e.open), false);
  dialogReply = null;
  await page.evaluate(() => restoreSettingsBaseline());
  settingsMode = 'hold';
  await click('#production-rules-link'); await ready(); await settle();
  assert.equal(await hidden('page-production'), false);
  assert.equal(await page.evaluate(() => document.activeElement === document.querySelector('#production-rules-panel > summary')), true);
  const top = await page.$eval('#production-rules-panel', e => e.getBoundingClientRect().top);
  assert.ok(top >= -1 && top < page.viewport().height / 2, 'panel scrolled into view: ' + top);
  assert.equal(await page.$eval('#production-rules-panel', e => e.open && e.checkVisibility()), true);
  assert.deepEqual(await rulesState(), LOCKED);
  await heldSettings(true); await rulesSaid('Gagal memuat');
  assert.deepEqual(await rulesState(), LOCKED);
  settingsMode = 'ok';
  await toggleRules(); await toggleRules(); await rulesLoaded();
  assert.deepEqual(await rulesState(), CLEAN);
  assert.equal(await inputValue('break_night_start'), '00:00');
  assert.equal(await inputValue('rating_min_kg'), '800');
  assert.equal(await text('#production-rules-feedback'), '');
  await noOverflow();
  assert.deepEqual(await smallText('#production-rules-panel *'), []);
  await shootRules(390);
}

async function checkRulesDraft() {
  await setField('rating_min_kg', '900');
  assert.equal(await text('#production-rules-feedback'), 'Ada perubahan yang belum disimpan.');
  assert.deepEqual(await rulesState(), {...CLEAN, reset:false});
  assert.equal(await leaveWarned(), true);
  const reads = settingsReads;
  await page.$eval('#refresh', e => e.click()); await ready(); await settle();
  await toggleRules(); await toggleRules();
  assert.equal(settingsReads, reads, 'draft must not be reloaded');
  assert.equal(await inputValue('rating_min_kg'), '900');
  dialogReply = false; await click('[data-page="settings"]');
  assert.deepEqual(dialogs.splice(0), [LEAVE_NOTE]);
  assert.equal(await hidden('page-production'), false);
  assert.equal(await inputValue('rating_min_kg'), '900');
  dialogReply = true; await click('[data-page="settings"]');
  assert.deepEqual(dialogs.splice(0), [LEAVE_NOTE]);
  assert.equal(await hidden('page-settings'), false);
  assert.equal(await leaveWarned(), false);
  dialogReply = null;
  await click('[data-page="production"]'); await ready();
  assert.equal(await inputValue('rating_min_kg'), '800');
  await rulesLoaded();
}

// Satu peringatan untuk dua form: membersihkan yang satu tidak boleh melepas milik yang lain.
async function checkBothDrafts() {
  await setField('stop_power_kw', '30');
  await page.evaluate(() => captureSettingsBaseline());
  assert.equal(await leaveWarned(), true);
  await setField('power_limit_kw', '77');
  await click('#production-rules-reset');
  assert.equal(await inputValue('stop_power_kw'), '25');
  assert.equal(await inputValue('power_limit_kw'), '77');
  assert.equal(await text('#production-rules-feedback'), 'Perubahan dibatalkan.');
  assert.equal(await leaveWarned(), true);
  await page.evaluate(() => restoreSettingsBaseline());
  assert.equal(await leaveWarned(), false);
}

async function checkRulesSave(siteName) {
  const writes = settingsWrites;
  await setField('rating_min_kg', '0'); await click('#production-rules-save');
  assert.equal(settingsWrites, writes, 'out of range value must not be sent');
  await setField('rating_min_kg', '900');
  settingsMode = 'reject';
  await click('#production-rules-save'); await rulesSaid('Penyimpanan ditolak.');
  assert.equal(await inputValue('rating_min_kg'), '900');
  assert.deepEqual(await rulesState(), {...CLEAN, reset:false});
  settingsMode = 'ok';
  await setField('rating_max_stop_minutes', '');
  await setField('break_day_start', '11:45');
  const reports = reportReads;
  await click('#production-rules-save'); await rulesSaid('tersimpan'); await ready();
  assert.deepEqual(saved.at(-1), {site_name:siteName, efficiency_target_kwh_per_kg:.5, efficiency_limit_kwh_per_kg:.6,
    rating_min_kg:900, rating_max_stop_minutes:null, stop_power_kw:25, stop_min_minutes:10,
    break_day_start:'11:45', break_day_end:'13:00', break_night_start:'00:00', break_night_end:'01:00'});
  assert.ok(reportReads > reports, 'report refreshed after saving');
  assert.deepEqual(await rulesState(), CLEAN);
  assert.equal(await leaveWarned(), false);
}

// Menyimpan pengaturan listrik tidak mengirim dan tidak menimpa isian produksi.
async function checkEnergySaveLeavesRules() {
  await openSettings();
  const kept = await inputValue('rating_min_kg');
  await page.$eval('#rating_min_kg', e => { e.value = '123'; });
  await setField('monthly_budget', '5000000');
  await saveSettings();
  assert.equal(saved.at(-1).monthly_budget, 5000000);
  assert.deepEqual(Object.keys(saved.at(-1)).filter(key => RULE_NAMES.includes(key)), []);
  assert.equal(await inputValue('rating_min_kg'), '123');
  await setField('rating_min_kg', kept);
  assert.equal(await leaveWarned(), false);
}

async function checkRulesReal() {
  await openSettings();
  await click('#production-rules-link'); await ready(); await rulesLoaded();
  assert.equal(await inputValue('stop_power_kw'), '25');
  assert.equal(await inputValue('break_day_start'), '12:00');
  await setField('efficiency_target_kwh_per_kg', '0.5');
  await setField('efficiency_limit_kwh_per_kg', '0.6');
  await setField('rating_min_kg', '500');
  await setField('stop_min_minutes', '');
  await click('#production-rules-save'); await rulesSaid('tersimpan'); await ready();
  assert.deepEqual([await inputValue('rating_min_kg'), await inputValue('stop_min_minutes')], ['500', '10']);
  await setField('efficiency_limit_kwh_per_kg', '');
  await click('#production-rules-save'); await rulesSaid('Isi target dan batas efisiensi sekaligus');
  assert.deepEqual([await inputValue('efficiency_target_kwh_per_kg'), await inputValue('efficiency_limit_kwh_per_kg')], ['0.5', '']);
  await click('#production-rules-reset');
  assert.equal(await inputValue('efficiency_limit_kwh_per_kg'), '0.6');
  await noOverflow();
  assert.deepEqual(await smallText('#production-rules-panel *'), []);
  await shootRules(1440);
  await openSettings();
  await saveSettings();
  const stored = await page.evaluate(async () => (await fetch('/shelly/api/settings')).json());
  assert.deepEqual([stored.efficiency_target_kwh_per_kg, stored.efficiency_limit_kwh_per_kg, stored.rating_min_kg], [.5, .6, 500]);
}

// Peran tanpa hak admin tidak pernah membaca pengaturan.
async function checkNoSettingsReads(reads) {
  assert.equal(await page.$eval('#production-rules-panel', e => e.hidden), true);
  await page.$eval('#production-rules-panel', e => { e.open = true; }); await settle();
  assert.equal(settingsReads, reads);
  assert.deepEqual(await rulesState(), LOCKED);
  await page.$eval('#production-rules-panel', e => { e.open = false; });
}

// Logout tanpa dialog (sama seperti Pengaturan); balasan yang terlambat tidak mengisi atau mengirim apa pun.
async function checkRulesLogout() {
  await login('admin'); await openManage();
  settingsMode = 'hold';
  await toggleRules();
  await logout();
  await heldSettings(); settingsMode = 'ok'; await settle();
  await assertRulesCleared();
  await login('admin'); await openManage(); await toggleRules(); await rulesLoaded();
  await setField('rating_min_kg', '950');
  assert.equal(await leaveWarned(), true);
  const writes = settingsWrites;
  settingsMode = 'hold';
  await click('#production-rules-save');
  await logout();
  await heldSettings(); settingsMode = 'ok'; await settle();
  assert.equal(settingsWrites, writes, 'save pending at logout must not be sent');
  await assertRulesCleared();
}

try {
  await page.setViewport({width:1440, height:1000});
  await page.goto(base + '/shelly/', {waitUntil:'networkidle0'});
  await login('admin');
  await openReport(day);
  await checkReady(1440);
  await checkMonthCard();
  await checkQuietRefresh();
  await page.evaluate(() => scrollTo(0, 0));
  await page.screenshot({path:'private/shift-rating-1440.png', fullPage:true});

  mode = 'fail';
  await page.$eval('#refresh', e => e.click()); await ready(); await settle();
  assert.equal(await text('#shift-rating-error'), 'Nilai shift gagal dimuat: Nilai belum dapat dihitung. Nilai yang tampil mungkin tidak terkini.');
  assert.deepEqual(await sections(), [false, false]);
  assert.equal(await text('#shift-rating-day-chip'), 'Jelek');
  await showDay(shiftDay(day, -1));
  assert.equal(await text('#shift-rating-error'), 'Nilai shift gagal dimuat: Nilai belum dapat dihitung.');
  assert.deepEqual(await sections(), [true, true], 'stale day must be hidden');
  assert.deepEqual(await ratingParts(), ['', '', '—', '']);
  // Ratings gagal tidak boleh menghilangkan angka laporan maupun label tanggal.
  await showDay(day);
  await checkReportFigures();
  assert.ok((await text('#shift-rating-day-label')).endsWith(longDay(day)));
  assert.deepEqual(await ratingParts(), ['', '', '—', '']);
  await showDay(shiftDay(day, -1));
  assert.equal(await text('#production-error'), '');
  assert.ok((await text('#production-report-title')).startsWith('Produksi per shift'));
  await noOverflow();

  mode = 'ready'; await showDay(day);
  assert.equal(await text('#shift-rating-error'), '');
  mode = 'notReady'; await page.$eval('#refresh', e => e.click()); await ready(); await settle();
  assert.equal(await page.$eval('#shift-rating-setup', e => e.checkVisibility()), true);
  assert.ok((await text('#shift-rating-setup')).includes('Produksi → Pengaturan produksi → Target & nilai shift'));
  assert.equal(await text('#shift-rating-day-chip'), 'Belum dinilai');
  assert.deepEqual(await texts('.shift-rating-card .rating-chip'), ['Belum dinilai', 'Belum dinilai']);
  mode = 'noMeter'; await page.$eval('#refresh', e => e.click()); await ready(); await settle();
  assert.ok((await text('#shift-rating-setup')).includes('meter pabrik belum dipilih'));
  assert.equal(await text('#shift-rating-history-body'), 'Belum ada shift pada rentang ini.');
  assert.equal(await page.$eval('#shift-rating-chart-empty', e => e.checkVisibility()), true);
  mode = 'running'; await page.$eval('#refresh', e => e.click()); await ready(); await settle();
  assert.deepEqual(await texts('.shift-rating-card > .shift-rating-state:not(.is-alert)'), ['Belum dilaporkan', 'Tidak ada berhenti tercatat.', 'Sedang berjalan']);
  mode = 'hostile'; await page.$eval('#refresh', e => e.click()); await ready(); await settle();
  assert.equal(await page.$$eval('#shift-rating img, #shift-rating-history-section img', all => all.length), 0);

  // Jawaban lama untuk tanggal sebelumnya tidak boleh menimpa tanggal baru.
  mode = 'ready'; await showDay(shiftDay(day, -2));
  mode = 'hold'; await showDay(day);
  assert.equal(await text('#shift-rating-loading'), 'Memuat nilai shift…');
  await showDay(shiftDay(day, -3));
  const head = await text('#shift-rating-history-head');
  await held(); await settle();
  assert.equal(await text('#shift-rating-history-head'), head);
  assert.ok((await text('#shift-rating-day-label')).endsWith(longDay(shiftDay(day, -3))));

  mode = 'ready';
  for (const width of [390, 1440]) {
    await page.setViewport({width, height:width < 768 ? 844 : 1000, isMobile:width < 768, hasTouch:width < 768});
    await page.waitForSelector('#app-screen:not([hidden])'); await ready();
    await openReport(shiftDay(day, -4)); await showDay(day);
    await checkReady(width);
    if (width < 768) {
      await page.evaluate(() => scrollTo(0, 0));
      await page.screenshot({path:'private/shift-rating-390.png', fullPage:true});
      await checkQuietRefresh();
    }
  }
  await checkFigureLines();

  // Target & nilai shift: nilai dimuat di Produksi dan tersimpan dengan tipe yang benar.
  const current = await page.evaluate(async () => (await fetch('/shelly/api/settings')).json());
  settingsOverride = {...current, efficiency_target_kwh_per_kg:.5, efficiency_limit_kwh_per_kg:.6,
    rating_min_kg:800, rating_max_stop_minutes:60, stop_power_kw:25, stop_min_minutes:10,
    break_day_start:'12:00', break_day_end:'13:00', break_night_start:'00:00', break_night_end:'01:00'};
  await page.setViewport({width:390, height:844, isMobile:true, hasTouch:true});
  await page.reload({waitUntil:'networkidle0'}); await ready();
  await checkRulesLoading();
  await checkRulesDraft();
  await checkBothDrafts();
  await checkRulesSave(current.site_name);
  await checkEnergySaveLeavesRules();
  settingsOverride = null;

  // Backend asli: pengaturan tersimpan (termasuk kolom kosong -> bawaan) lalu nilai dibaca tanpa tiruan.
  mode = 'real';
  await page.setViewport({width:1440, height:1000});
  await page.reload({waitUntil:'networkidle0'}); await ready();
  await checkRulesReal();
  await click('[data-page="production"]'); await ready();
  await click('.section-button[data-section-target="production:report"]');
  await openReport(day);
  assert.equal(await text('#shift-rating-error'), '');
  assert.equal(await page.$eval('#shift-rating-setup', e => e.hidden), true);
  // Shift 1: rasio 0,48 tetapi berhenti 2 jam (> 60 menit) -> Normal; shift 2: 0,8 di atas batas -> Jelek.
  assert.deepEqual(await texts('.shift-rating-card .rating-chip'), ['Normal', 'Jelek']);
  assert.deepEqual(await texts('.shift-rating-stops li'), ['08.00–10.00 · 2 j']);
  assert.equal(await text('#shift-rating-day-chip'), 'Normal');
  assert.equal(await page.$$eval('#shift-rating-history-head th', cells => cells.length), 15);
  assert.ok(await page.$eval('#shift-rating-chart', canvas => Chart.getChart(canvas).data.datasets[0].data.length > 100));
  await checkOperatorRecap();
  await page.evaluate(() => scrollTo(0, 0));
  await page.screenshot({path:'private/shift-rating-real-1440.png', fullPage:true});

  // Total bulan yang masih dimuat saat logout tidak boleh mengisi kartu sesudahnya.
  await setMonth('hold');
  await click('#logout'); await page.waitForSelector('#login-screen:not([hidden])');
  monthMode = 'real';
  await heldMonth(); await settle();
  assert.deepEqual(await monthCard(), ['Total produksi bulan ini', '—', 'Menunggu data…']);
  assert.deepEqual(await Promise.all(['#production-kg', '#production-count', '#production-intensity', '#production-unit-cost'].map(text)), ['—', 'Menunggu laporan', '—', '—']);
  assert.deepEqual(await ratingParts(), ['', '', '—', '']);
  assert.deepEqual(await sections(), [true, true]);
  assert.equal(await page.evaluate(() => !!Chart.getChart(document.getElementById('shift-rating-chart'))), false);
  assert.equal(await page.$eval('#shift-rating-body', e => e.hidden && !document.getElementById('shift-rating-shifts').textContent), true);
  assert.equal(await page.$eval('#operator-recap', e => !e.open && !document.getElementById('operator-recap-body').textContent), true);
  let reads = settingsReads;
  await login('viewer'); await openReport(day);
  assert.equal(await text('#shift-rating-day-chip'), 'Normal');
  await checkNoSettingsReads(reads);
  await logout();
  reads = settingsReads;
  await login('inventory-control'); await click('[data-page="production"]'); await ready(); await settle();
  await checkNoSettingsReads(reads);
  await logout();
  await checkRulesLogout();

  assert.deepEqual(errors, []); assert.deepEqual(external, []);
  console.log(JSON.stringify({passed:true, widths:[390, 1440], errors, external}));
} finally {
  await context.close();
  await browser.disconnect();
}

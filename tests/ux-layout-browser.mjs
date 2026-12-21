import puppeteer from '/Users/nugroho/.pi/agent/skills/browser-tools/node_modules/puppeteer-core/lib/puppeteer/puppeteer-core.js';
import assert from 'node:assert/strict';

// UX Plan A layout contract (UX-PLAN-A-CSS.md). Read-only: logs in, navigates, measures. No business mutations.
const base = process.env.TEST_URL;
assert.equal(base, 'http://localhost:8121', 'Disposable local server only');

const DESKTOP_VIEWPORTS = [[1440, 900], [1024, 768]];
const PHONE_WIDTH = 390;
const EMPTY_VIEWPORTS = [[320, 844, true], [390, 844, true], [1440, 900, false]];
const KIOSK_VIEWPORTS = [[1280, 800], [1024, 768]];
const KIOSK_WORKER_COUNT = 4;
const KIOSK_ITEM_COUNT = 6;
const DESKTOP_MIN_PX = 11;
const PHONE_MIN_PX = 10;
const KIOSK_MIN_PX = 12;
const TOUCH_MIN_PX = 44;
const KPI_MAX_TOP_PX = 320;
const SETTLE_MS = 400;
const WAIT_MS = 5000;
const WAIT_OPTIONS = {timeout: WAIT_MS, polling: 100};
const MAX_DETAIL_CHARS = 20000;
const CHECK_TIMEOUT_MS = 90000;
const EMPTY_SHIFT_DAYS_BACK = 30;
const DAY_MS = 24 * 60 * 60 * 1000;
// Within the report's 366-day window and before the fixture schedule's start, so no shift rows exist.
const EMPTY_SHIFT_DAY = new Date(Date.now() - EMPTY_SHIFT_DAYS_BACK * DAY_MS).toISOString().slice(0, 10);
const ADMIN_PASSWORD = 'isolated-admin-password';
const KIOSK_PASSWORD = 'isolated-kiosk-password';

const DESKTOP_VIEWS = [
  {page: 'overview'}, {page: 'history'},
  {page: 'production', section: 'report'}, {page: 'production', section: 'history'},
  {page: 'production', section: 'entry'}, {page: 'production', section: 'manage'},
  {page: 'alerts'},
  {page: 'settings', section: 'energy'}, {page: 'settings', section: 'alarms'},
  {page: 'settings', section: 'telegram'}, {page: 'settings', section: 'account'},
];
const PHONE_VIEWS = [
  {page: 'overview'}, {page: 'history'}, {page: 'production', section: 'report'},
  {page: 'alerts'}, {page: 'settings', section: 'telegram'},
];

const settle = () => new Promise(resolve => setTimeout(resolve, SETTLE_MS));
const pause = ms => new Promise(resolve => setTimeout(resolve, ms));
const viewLabel = view => (view.section ? view.page + ':' + view.section : view.page);
const useViewport = (page, width, height, mobile = false) =>
  page.setViewport({width, height, isMobile: mobile, hasTouch: mobile});

const browser = await puppeteer.connect({browserURL: 'http://127.0.0.1:9223'});
const errors = [], external = [], results = [];

async function newPage(context) {
  const page = await context.newPage();
  await page.bringToFront();
  page.on('pageerror', error => errors.push(error.message));
  page.on('dialog', dialog => dialog.accept());
  await page.setRequestInterception(true);
  page.on('request', async request => {
    const url = new URL(request.url());
    if (url.protocol === 'data:') return request.continue();
    if (url.origin !== base) { external.push(url.origin); return request.abort(); }
    await maybeDelay(page, request.url());
    return request.continue();
  });
  return page;
}

async function click(page, selector) {
  await page.$eval(selector, node => node.scrollIntoView({block: 'center'}));
  const hit = await page.$eval(selector, node => {
    const r = node.getBoundingClientRect(), x = r.x + r.width / 2, y = r.y + r.height / 2;
    const target = document.elementFromPoint(x, y);
    return {x, y, reachable: target === node || node.contains(target)};
  });
  assert.ok(hit.reachable, selector + ' obstructed or off-screen');
  await page.mouse.click(hit.x, hit.y);
  await pause(100);
}

async function setValue(page, id, value) {
  await page.$eval('#' + id, (node, next) => {
    node.value = next;
    node.dispatchEvent(new Event('input', {bubbles: true}));
    node.dispatchEvent(new Event('change', {bubbles: true}));
  }, value);
}

async function waitForText(page, selector, text, label) {
  await page.waitForFunction((s, t) => document.querySelector(s)?.textContent.includes(t), WAIT_OPTIONS, selector, text)
    .catch(() => { throw new Error(label + ': "' + text + '" tidak muncul di ' + selector); });
}

async function waitForSelectorOrFail(page, selector, label) {
  await page.waitForSelector(selector, WAIT_OPTIONS)
    .catch(() => { throw new Error(label + ': ' + selector + ' tidak ada'); });
}

// Navigation uses the DOM click the app listens for; hit-testing is covered by the tap-target gates, not here.
async function openPage(page, name) {
  const selector = '[data-page="' + name + '"]';
  await page.$eval(selector, node => node.click());
  await page.waitForFunction(n => !document.getElementById('page-' + n).hidden, WAIT_OPTIONS, name)
    .catch(async error => {
      const state = await page.evaluate(() => ({login: document.getElementById('login-screen')?.hidden, app: document.getElementById('app-screen')?.hidden, active: document.querySelector('.nav-item.active')?.dataset.page}));
      throw new Error('navigasi ke ' + name + ' gagal: ' + JSON.stringify(state) + ' ' + error.message);
    });
  await settle();
}

async function openView(page, view) {
  console.error('[ux]   view ' + viewLabel(view) + ' w=' + page.viewport().width);
  await openPage(page, view.page);
  if (!view.section) return;
  const selector = '.section-button[data-section-target="' + view.page + ':' + view.section + '"]';
  await page.$eval(selector, node => node.click());
  await page.waitForFunction(s => document.querySelector(s).getAttribute('aria-pressed') === 'true', WAIT_OPTIONS, selector);
  await settle();
}

async function loginAdmin(page) {
  await page.type('#username', 'admin');
  await page.type('#password', ADMIN_PASSWORD);
  await click(page, '#login-form [type="submit"]');
  await page.waitForSelector('#app-screen:not([hidden])', WAIT_OPTIONS);
  await settle();
}

// Runs in the page: visible text nodes whose element font is below minPx. Self-contained (serialized).
function collectSmallText(page, minPx) {
  return page.evaluate(min => {
    const describe = node => node.tagName.toLowerCase() + (node.id ? '#' + node.id : '')
      + (typeof node.className === 'string' && node.className.trim() ? '.' + node.className.trim().split(/\s+/).join('.') : '');
    return [...document.querySelectorAll('body *')].flatMap(node => {
      const texts = [...node.childNodes].filter(child => child.nodeType === Node.TEXT_NODE && child.textContent.trim());
      if (!texts.length || !node.checkVisibility({visibilityProperty: true})) return [];
      const rect = node.getBoundingClientRect();
      const px = parseFloat(getComputedStyle(node).fontSize);
      if (rect.width < 2 || rect.height < 2 || px >= min) return [];
      return [{el: describe(node), px, text: texts.map(t => t.textContent.trim()).join(' ').slice(0, 40)}];
    });
  }, minPx);
}

async function smallTextOffenders(page, minPx, label) {
  const offenders = await collectSmallText(page, minPx);
  return offenders.map(offender => ({label, ...offender}));
}

// Groups identical offenders across views so the failure lists each element once with its places.
function groupOffenders(list) {
  const grouped = new Map();
  for (const {label, el, px, text} of list) {
    const key = el + '|' + px + '|' + text;
    const entry = grouped.get(key) ?? {el, px, text, where: []};
    grouped.set(key, {...entry, where: [...entry.where, label]});
  }
  return [...grouped.values()];
}

async function assertDesktopText(page) {
  const offenders = [];
  for (const [width, height] of DESKTOP_VIEWPORTS) {
    await useViewport(page, width, height);
    for (const view of DESKTOP_VIEWS) {
      await openView(page, view);
      offenders.push(...await smallTextOffenders(page, DESKTOP_MIN_PX, width + 'x' + height + ' ' + viewLabel(view)));
    }
  }
  assert.equal(offenders.length, 0, offenders.length + ' teks di bawah 11px: ' + JSON.stringify(groupOffenders(offenders)));
}

async function assertPhoneText(page) {
  await useViewport(page, PHONE_WIDTH, 844, true);
  const offenders = [];
  for (const view of PHONE_VIEWS) {
    await openView(page, view);
    offenders.push(...await smallTextOffenders(page, PHONE_MIN_PX, PHONE_WIDTH + 'x844 ' + viewLabel(view)));
  }
  assert.equal(offenders.length, 0, offenders.length + ' teks di bawah 10px: ' + JSON.stringify(groupOffenders(offenders)));
}

async function assertOverviewKpiAndActions(page) {
  await useViewport(page, PHONE_WIDTH, 844, true);
  await openView(page, {page: 'overview'});
  await waitForSelectorOrFail(page, '#page-overview .metric-card', 'precondition Ringkasan');
  await page.evaluate(() => window.scrollTo(0, 0));
  const banner = await page.$eval('#global-error', el => ({hidden: el.hidden, text: el.textContent.trim().slice(0, 160)}));
  assert.ok(banner.hidden, 'precondition: banner error tampil (data fixture tidak segar?): ' + JSON.stringify(banner));
  const kpiTop = await page.evaluate(() => {
    const card = [...document.querySelectorAll('#page-overview .metric-card')].find(node => node.checkVisibility());
    return card ? card.getBoundingClientRect().top : null;
  });
  assert.notEqual(kpiTop, null, 'precondition: kartu KPI Ringkasan tidak tampil');
  assert.ok(kpiTop <= KPI_MAX_TOP_PX, 'KPI pertama mulai ' + kpiTop + 'px di 390x844, harus <= ' + KPI_MAX_TOP_PX + 'px');
  const actions = await page.$$eval('.page-heading .heading-actions button', nodes => nodes
    .filter(node => node.checkVisibility())
    .map(node => ({text: node.textContent.trim(), height: node.getBoundingClientRect().height})));
  assert.ok(actions.length >= 2, 'precondition: tombol Jeda/Perbarui tampil, ditemukan ' + JSON.stringify(actions));
  for (const action of actions) assert.ok(action.height >= TOUCH_MIN_PX, 'tombol header terlalu pendek: ' + JSON.stringify(action));
}

// Runs in the page: horizontal extent of the empty-state text compared with its scrolling table container.
function fitInsideScroller(selector) {
  const cell = document.querySelector(selector);
  if (!cell) return {ok: false, reason: 'empty-state tidak ada'};
  let scroller = cell.parentElement;
  while (scroller && !['auto', 'scroll'].includes(getComputedStyle(scroller).overflowX)) scroller = scroller.parentElement;
  if (!scroller) return {ok: false, reason: 'tidak ada kontainer overflow-x auto/scroll'};
  scroller.scrollLeft = 0;
  const box = scroller.getBoundingClientRect();
  const walker = document.createTreeWalker(cell, NodeFilter.SHOW_TEXT);
  let left = Infinity, right = -Infinity;
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    if (!node.textContent.trim()) continue;
    const range = document.createRange();
    range.selectNodeContents(node);
    for (const rect of range.getClientRects()) {
      left = Math.min(left, rect.left);
      right = Math.max(right, rect.right);
    }
  }
  const ok = left >= box.left - 0.5 && right <= box.right + 0.5;
  return {ok, textLeft: Math.round(left), textRight: Math.round(right), scrollerLeft: Math.round(box.left), scrollerRight: Math.round(box.right)};
}

async function prepareShiftEmpty(page) {
  await openView(page, {page: 'production', section: 'report'});
  await setValue(page, 'production-day', EMPTY_SHIFT_DAY);
  await page.$eval('#production-filter', form => form.requestSubmit());
  try {
    await waitForText(page, '#production-table', 'Belum ada shift untuk tanggal ini', 'precondition shift kosong');
  } catch (error) {
    const snapshot = await page.evaluate(() => ({
      table: document.getElementById('production-table').textContent.trim().slice(0, 90),
      min: document.getElementById('production-day').min,
      max: document.getElementById('production-day').max,
      error: document.getElementById('production-error')?.textContent.trim().slice(0, 200),
      day: document.getElementById('production-day').value,
      count: document.getElementById('production-count').textContent.slice(0, 200),
    }));
    throw new Error(error.message + ' ' + JSON.stringify(snapshot));
  }
}

async function prepareAlertsEmpty(page) {
  await openView(page, {page: 'alerts'});
  try {
    await waitForText(page, '#alert-list', 'Tidak ada notifikasi', 'precondition notifikasi kosong');
  } catch (error) {
    const snapshot = await page.evaluate(() => ({
      list: document.getElementById('alert-list').textContent.trim().slice(0, 200),
      feedback: document.getElementById('alert-feedback')?.textContent.trim().slice(0, 120),
      busy: document.getElementById('alert-list').getAttribute('aria-busy'),
      page: document.getElementById('page-alerts').hidden,
    }));
    throw new Error(error.message + ' ' + JSON.stringify(snapshot));
  }
}

async function prepareOwnersEmpty(page) {
  await openView(page, {page: 'settings', section: 'telegram'});
  await waitForSelectorOrFail(page, '#owners-list .empty-state', 'precondition owner kosong');
}

async function prepareHistoryEmpty(page) {
  await openView(page, {page: 'production', section: 'history'});
  // Fixture reports fill the default 30-day range; an old single day has none.
  await setValue(page, 'production-history-start', EMPTY_SHIFT_DAY);
  await setValue(page, 'production-history-end', EMPTY_SHIFT_DAY);
  await page.$eval('#production-history-filter', form => form.requestSubmit());
  await waitForText(page, '#production-history-list', 'Belum ada laporan yang cocok', 'precondition riwayat kosong');
}

const EMPTY_STATES = [
  {name: 'shift', selector: '#production-table .empty-state', prepare: prepareShiftEmpty},
  {name: 'notifikasi', selector: '#alert-list .empty-state', prepare: prepareAlertsEmpty},
  {name: 'owner', selector: '#owners-list .empty-state', prepare: prepareOwnersEmpty},
  {name: 'riwayat', selector: '#production-history-list .empty-state', prepare: prepareHistoryEmpty},
];

async function emptyStateProblems(page, label) {
  const problems = [];
  for (const empty of EMPTY_STATES) {
    try {
      await empty.prepare(page);
      const fit = await page.evaluate(fitInsideScroller, empty.selector);
      if (!fit.ok) problems.push({label, empty: empty.name, ...fit});
    } catch (error) {
      problems.push({label, empty: empty.name, error: String(error.message).slice(0, 1500)});
    }
  }
  return problems;
}

async function assertEmptyStatesFit(page) {
  const problems = [];
  for (const [width, height, mobile] of EMPTY_VIEWPORTS) {
    await useViewport(page, width, height, mobile);
    problems.push(...await emptyStateProblems(page, width + 'x' + height));
  }
  assert.equal(problems.length, 0, JSON.stringify(problems));
}

async function assertLoginLayout(context) {
  const page = await newPage(context);
  for (const width of [320, PHONE_WIDTH]) {
    await useViewport(page, width, 844, true);
    await page.goto(base + '/shelly/', {waitUntil: 'networkidle0'});
    await waitForSelectorOrFail(page, '#login-form', 'precondition login');
    const layout = await page.evaluate(() => ({
      scrollWidth: document.documentElement.scrollWidth,
      innerWidth,
      heading: document.querySelector('.login-heading h1').innerText,
    }));
    assert.ok(layout.scrollWidth <= layout.innerWidth, width + 'px: scrollWidth ' + layout.scrollWidth + ' > ' + layout.innerWidth);
    assert.match(layout.heading, /Kendalikan\s+pengeluaran/, width + 'px: judul login ' + JSON.stringify(layout.heading));
  }
}

async function assertKiosk(context) {
  const page = await newPage(context);
  const problems = [];
  let loggedIn = false;
  for (const [width, height] of KIOSK_VIEWPORTS) {
    await useViewport(page, width, height);
    await page.goto(base + '/shelly/kiosk/', {waitUntil: 'networkidle0'});
    if (!loggedIn) {
      await setValue(page, 'kiosk-username', 'operator-produksi');
      await setValue(page, 'kiosk-password', KIOSK_PASSWORD);
      await click(page, '#kiosk-login-form button');
      loggedIn = true;
    }
    await page.waitForSelector('#kiosk-app:not([hidden])', WAIT_OPTIONS);
    await page.waitForFunction((w, i) => document.querySelectorAll('#kiosk-workers [data-choice]').length === w
      && document.querySelectorAll('#kiosk-items [data-choice]').length === i, WAIT_OPTIONS, KIOSK_WORKER_COUNT, KIOSK_ITEM_COUNT)
      .catch(() => { throw new Error('precondition kiosk: operator/barang fixture tidak lengkap'); });
    const label = width + 'x' + height + ' kiosk';
    problems.push(...await smallTextOffenders(page, KIOSK_MIN_PX, label));
    const layout = await page.evaluate(() => {
      const box = id => document.getElementById(id).getBoundingClientRect();
      return {kg: box('kiosk-kg'), review: box('kiosk-review'), viewportHeight: innerHeight};
    });
    for (const [name, rect] of [['kiosk-kg', layout.kg], ['kiosk-review', layout.review]]) {
      if (rect.bottom > layout.viewportHeight || rect.top < 0) problems.push({label, element: name, top: rect.top, bottom: rect.bottom, viewportHeight: layout.viewportHeight});
    }
  }
  assert.equal(problems.length, 0, JSON.stringify(groupOffenders(problems.filter(p => p.el)).concat(problems.filter(p => !p.el))));
}

// UX Plan B1: shift table becomes cards on phones; Aksi is the last column on desktop.
const SHIFT_DAY = process.env.TEST_DAY;
const SHIFT_DESKTOP_WIDTH = 1440;
const SHIFT_MIN_ROWS = 2;
const PHONE_SHIFT_LABELS = ['Produk jadi', 'kWh pabrik', 'Rp/kg listrik'];

async function openSeededShiftDay(page) {
  assert.ok(SHIFT_DAY, 'precondition: TEST_DAY dari runner tidak ada');
  await openView(page, {page: 'production', section: 'report'});
  await setValue(page, 'production-day', SHIFT_DAY);
  await page.$eval('#production-filter', form => form.requestSubmit());
  await page.waitForFunction(n => document.querySelectorAll('#production-table tr').length >= n, WAIT_OPTIONS, SHIFT_MIN_ROWS)
    .catch(() => { throw new Error('precondition shift: laporan fixture tidak muncul untuk ' + SHIFT_DAY); });
  await settle();
}

// Runs in the page: labelled cell extents of the first shift row, plus overflow of region and page.
function shiftCardLayout(labels) {
  const region = document.getElementById('production-table-region');
  const row = document.querySelector('#production-table tr');
  const cells = Object.fromEntries(labels.map(label => {
    const rect = row?.querySelector('td[data-label="' + label + '"]')?.getBoundingClientRect();
    return [label, rect ? {left: rect.left, right: rect.right} : null];
  }));
  return {
    regionFits: region.scrollWidth <= region.clientWidth + 1,
    pageFits: document.documentElement.scrollWidth <= innerWidth,
    innerWidth, cells,
  };
}

async function assertShiftCardsOnPhone(page) {
  for (const width of [320, PHONE_WIDTH]) {
    await useViewport(page, width, 844, true);
    await openSeededShiftDay(page);
    const layout = await page.evaluate(shiftCardLayout, PHONE_SHIFT_LABELS);
    assert.ok(layout.regionFits, width + 'px: tabel shift masih bisa digeser horizontal');
    assert.ok(layout.pageFits, width + 'px: halaman melebar melebihi viewport');
    for (const label of PHONE_SHIFT_LABELS) {
      const cell = layout.cells[label];
      assert.ok(cell && cell.left >= 0 && cell.right <= layout.innerWidth,
        width + 'px: sel "' + label + '" di luar viewport ' + JSON.stringify(cell));
    }
  }
}

async function assertShiftTableDesktop(page) {
  await useViewport(page, SHIFT_DESKTOP_WIDTH, 900);
  await openSeededShiftDay(page);
  const table = await page.evaluate(() => {
    const region = document.getElementById('production-table-region');
    const headers = [...region.querySelectorAll('thead th')].filter(th => !th.hidden);
    return {
      last: headers.at(-1)?.textContent.trim(),
      scrollWidth: region.scrollWidth, clientWidth: region.clientWidth,
      columns: headers.map(th => th.textContent.trim() + ':' + Math.round(th.getBoundingClientRect().width)),
    };
  });
  assert.equal(table.last, 'Aksi', '1440px: kolom terakhir tabel shift harus Aksi, ditemukan ' + table.last);
  assert.ok(table.scrollWidth <= table.clientWidth + 1,
    '1440px: tabel shift masih terpotong horizontal, scrollWidth ' + table.scrollWidth + ' > clientWidth ' + table.clientWidth + ' kolom ' + table.columns.join(' | '));
}

// UX Plan B2: report loads on day change; history rows are cards on phones; reporter labels are readable.
const REPORT_TITLE = 'Produksi per shift';
const PHONE_HISTORY_MAX_TOP_PX = 600;
const HISTORY_CARD_LABELS = ['Operator', 'Total kg', 'Status'];
const REPORTER_CASES = [
  ['Telegram · Budi Purnama', 'telegram:123 (Budi Purnama)'],
  ['Kiosk ruang produksi', 'web:operator-produksi'],
  ['Website · admin', 'web:admin'],
];

// Holds the next matching report response, so a stale answer can arrive after a newer one.
function delayNextReport(page, query, ms) {
  page.delayRule = {path: 'production/report', query, ms};
}
async function maybeDelay(page, url) {
  const rule = page.delayRule;
  if (!rule || !url.includes(rule.path) || !url.includes(rule.query)) return;
  page.delayRule = null;
  await pause(rule.ms);
}

async function assertReportLoadsOnDayChange(page) {
  await useViewport(page, 1440, 900);
  await openView(page, {page: 'production', section: 'report'});
  delayNextReport(page, 'day=' + EMPTY_SHIFT_DAY, 900);
  await setValue(page, 'production-day', EMPTY_SHIFT_DAY);
  await setValue(page, 'production-day', SHIFT_DAY);
  await page.waitForFunction(day => document.getElementById('production-report-title').dataset.day === day, WAIT_OPTIONS, SHIFT_DAY)
    .catch(() => { throw new Error('ganti tanggal tanpa submit tidak memuat laporan ' + SHIFT_DAY); });
  await pause(1200);
  const state = await page.evaluate(() => ({
    day: document.getElementById('production-report-title').dataset.day,
    text: document.getElementById('production-report-title').textContent,
    emptyShown: document.getElementById('production-table').textContent.includes('Belum ada shift'),
    rows: document.querySelectorAll('#production-table tr').length,
  }));
  assert.equal(state.day, SHIFT_DAY, 'respons usang menimpa tanggal terakhir: ' + JSON.stringify(state));
  assert.ok(!state.emptyShown && state.rows >= SHIFT_MIN_ROWS, 'respons usang menimpa tabel: ' + JSON.stringify(state));
  assert.ok(state.text.startsWith(REPORT_TITLE + ' · '), 'judul laporan harus memuat tanggal: ' + state.text);
}

async function assertInventoryLinkInFilterCard(page) {
  await useViewport(page, 1440, 900);
  await openView(page, {page: 'production', section: 'report'});
  const placed = await page.evaluate(() => {
    const link = document.getElementById('production-inventory-link'), exported = document.getElementById('production-export');
    const a = link.getBoundingClientRect(), b = exported.getBoundingClientRect();
    return {inFilter: document.getElementById('production-filter').contains(link), sameRow: Math.abs((a.top + a.height / 2) - (b.top + b.height / 2)) < 24};
  });
  assert.deepEqual(placed, {inFilter: true, sameRow: true}, 'tautan transaksi harus ada di kartu filter sejajar Ekspor CSV');
}

async function assertReporterLabels(page) {
  await useViewport(page, 1440, 900);
  await openSeededShiftDay(page);
  const tableTitles = await page.$$eval('#production-table [title]', els => els.map(el => [el.getAttribute('title'), el.textContent.trim()]));
  assert.ok(tableTitles.some(([raw, text]) => raw.includes('telegram:123 (Budi Purnama)') && text.includes('Telegram · Budi Purnama')), 'detail shift belum memakai nama Telegram ramah: ' + JSON.stringify(tableTitles.slice(0, 3)));
  await openView(page, {page: 'production', section: 'history'});
  await page.waitForFunction(() => document.querySelectorAll('#production-history-list [data-history-detail]').length > 0, WAIT_OPTIONS);
  const count = await page.$$eval('#production-history-list [data-history-detail]', els => els.length);
  const seen = new Map(), versionRows = [];
  for (let index = 0; index < count && seen.size < REPORTER_CASES.length; index++) {
    await page.$$eval('#production-history-list [data-history-detail]', (els, i) => els[i].click(), index);
    await page.waitForFunction(() => document.getElementById('production-detail-dialog').open, WAIT_OPTIONS);
    const detail = await page.$eval('#production-detail-content', el => ({
      dts: [...el.querySelectorAll('dt')].map(dt => dt.textContent.trim()),
      dds: [...el.querySelectorAll('dd')].map(dd => ({text: dd.textContent.trim(), title: dd.querySelector('[title]')?.getAttribute('title') ?? null})),
    }));
    versionRows.push(detail.dts.includes('Versi'));
    for (const dd of detail.dds) if (dd.title) seen.set(dd.title, dd.text);
    await page.$eval('#production-detail-close', button => button.click());
    await page.waitForFunction(() => !document.getElementById('production-detail-dialog').open, WAIT_OPTIONS);
  }
  for (const [text, raw] of REPORTER_CASES) assert.equal(seen.get(raw), text, 'pelapor ' + raw + ' harus tampil ' + JSON.stringify(text) + ', terlihat: ' + JSON.stringify([...seen.entries()]));
  assert.ok(versionRows.length > 0 && versionRows.every(has => !has), 'versi 1 tidak boleh menampilkan baris Versi');
}

async function assertHistoryPhoneCards(page) {
  await useViewport(page, PHONE_WIDTH, 844, true);
  await openView(page, {page: 'production', section: 'history'});
  await page.waitForFunction(() => document.querySelectorAll('#production-history-list [data-history-detail]').length > 0, WAIT_OPTIONS);
  await page.evaluate(() => window.scrollTo(0, 0));
  await settle();
  const layout = await page.evaluate(labels => {
    const rowEl = document.querySelector('#production-history-list tr');
    const docTop = node => node.getBoundingClientRect().top + window.scrollY;
    const values = labels.every(label => { const r = rowEl.querySelector('[data-label="' + label + '"]')?.getBoundingClientRect(); return !!r && r.left >= 0 && r.right <= innerWidth; });
    const region = document.getElementById('production-history-table').parentElement;
    return {
      rowTop: Math.round(docTop(rowEl)),
      exportBelowList: docTop(document.getElementById('production-history-export')) >= docTop(region) + region.getBoundingClientRect().height - 1,
      presetsInFilterRow: Math.abs(document.querySelector('[data-history-days="1"]').getBoundingClientRect().top - document.querySelector('#production-history-filters > summary').getBoundingClientRect().top) < 12,
      topPagerHidden: !document.querySelector('#production-history-pages-top > div')?.checkVisibility(),
      regionFits: region.scrollWidth <= region.clientWidth + 1,
      values,
    };
  }, HISTORY_CARD_LABELS);
  assert.ok(layout.rowTop <= PHONE_HISTORY_MAX_TOP_PX, 'baris riwayat pertama mulai ' + layout.rowTop + 'px, harus <= ' + PHONE_HISTORY_MAX_TOP_PX + ' ' + JSON.stringify(layout));
  assert.ok(layout.presetsInFilterRow && layout.exportBelowList && layout.topPagerHidden, 'tata letak riwayat ponsel: ' + JSON.stringify(layout));
  assert.ok(layout.regionFits && layout.values, 'kartu riwayat ponsel: operator, kg, status harus terlihat tanpa geser: ' + JSON.stringify(layout));
}

async function assertAlertPagerHiddenWhenSinglePage(page) {
  await useViewport(page, 1440, 900);
  await openView(page, {page: 'alerts'});
  await waitForText(page, '#alert-list', 'Tidak ada notifikasi', 'precondition notifikasi kosong');
  const hidden = await page.evaluate(() => ['alert-pages-top', 'alert-pages-bottom'].map(id => document.querySelector('#' + id + ' > div')?.hidden === true));
  assert.deepEqual(hidden, [true, true], 'paginasi notifikasi dengan 0 hasil harus disembunyikan');
}

// UX Plan B3: one visible average sentence with the full method in a closed disclosure; merged coverage cell; compact daily rows.
const AVERAGE_SHORT_MAX_CHARS = 120;
const AVERAGE_DISCLOSURE_LABEL = 'Cara menghitung';
const HISTORY_ROW_MAX_PX = 52;
const CARD_GAP_MIN_PX = 16;
const DAY_LABEL_PATTERN = /^[A-Za-z]{3}, \d{1,2} [A-Za-z]{3} \d{4}$/;

async function assertAverageNoteDisclosure(page, prefix) {
  const note = await page.$eval('#' + prefix + '-average-note', el => {
    const details = el.querySelector('details'), short = el.querySelector('[data-average-short]');
    return {
      hasDetails: !!details,
      open: details ? details.open : null,
      summary: details?.querySelector('summary')?.textContent.trim() ?? '',
      shortVisible: !!short && short.checkVisibility(),
      shortText: short?.textContent.trim() ?? '',
      fullInDom: !!el.querySelector('[data-average-full]')?.textContent.trim(),
    };
  });
  assert.deepEqual(
    {hasDetails: note.hasDetails, open: note.open, summary: note.summary, shortVisible: note.shortVisible, fullInDom: note.fullInDom},
    {hasDetails: true, open: false, summary: AVERAGE_DISCLOSURE_LABEL, shortVisible: true, fullInDom: true},
    prefix + ': catatan rata-rata harus punya ringkasan terlihat dan rincian "' + AVERAGE_DISCLOSURE_LABEL + '" tertutup');
  assert.ok(note.shortText.length > 0 && note.shortText.length <= AVERAGE_SHORT_MAX_CHARS, prefix + ': kalimat ringkas terlalu panjang: ' + note.shortText.length);
}

async function assertAverageNotes(page) {
  for (const width of [PHONE_WIDTH, 1440]) {
    await useViewport(page, width, 900, width < 768);
    await openView(page, {page: 'overview'});
    await assertAverageNoteDisclosure(page, 'daily');
    await openView(page, {page: 'history'});
    await assertAverageNoteDisclosure(page, 'history');
  }
}

async function assertHistoryDailyRows(page) {
  await useViewport(page, 1440, 900);
  await openView(page, {page: 'history'});
  await page.waitForFunction(() => document.querySelectorAll('#history-table tr').length > 0, WAIT_OPTIONS);
  const layout = await page.evaluate(() => {
    const head = [...document.querySelectorAll('article.history-table thead th')].map(th => th.textContent.trim());
    const rows = [...document.querySelectorAll('#history-table tr')].filter(tr => !tr.querySelector('.empty-state'));
    return {
      head,
      rowCount: rows.length,
      maxRowHeight: Math.max(0, ...rows.map(tr => Math.round(tr.getBoundingClientRect().height))),
      dayLabels: rows.map(tr => tr.querySelector('time')?.textContent.trim() ?? null),
      dayValues: rows.map(tr => tr.querySelector('time')?.getAttribute('datetime') ?? null),
    };
  });
  assert.ok(layout.rowCount > 0, 'precondition: baris harian riwayat tidak ada');
  assert.ok(!layout.head.includes('Kualitas data') && layout.head.includes('Cakupan & kualitas'), 'kolom Cakupan dan Kualitas harus digabung: ' + JSON.stringify(layout.head));
  assert.ok(layout.maxRowHeight <= HISTORY_ROW_MAX_PX, 'tinggi baris riwayat harian ' + layout.maxRowHeight + 'px, harus <= ' + HISTORY_ROW_MAX_PX + 'px');
  assert.ok(layout.dayLabels.every(label => label && DAY_LABEL_PATTERN.test(label)), 'tanggal harus tampil seperti "Sen, 7 Des 2026": ' + JSON.stringify(layout.dayLabels.slice(0, 2)));
  assert.ok(layout.dayValues.every(value => /^\d{4}-\d{2}-\d{2}$/.test(value || '')), 'atribut datetime harus tetap ISO: ' + JSON.stringify(layout.dayValues.slice(0, 2)));
}

async function assertMonthlyNoteInsideCard(page) {
  for (const width of [PHONE_WIDTH, 1440]) {
    await useViewport(page, width, 900, width < 768);
    await openView(page, {page: 'history'});
    const gap = await page.evaluate(() => {
      const card = document.getElementById('monthly-recap').getBoundingClientRect();
      const note = document.getElementById('monthly-note').getBoundingClientRect();
      return {left: Math.round(note.left - card.left), right: Math.round(card.right - note.right)};
    });
    assert.ok(gap.left >= CARD_GAP_MIN_PX && gap.right >= CARD_GAP_MIN_PX, width + 'px: catatan rekap bulanan harus berada di dalam padding kartu: ' + JSON.stringify(gap));
  }
}

function withTimeout(name, promise) {
  let timer;
  const expired = new Promise((_, reject) => {
    timer = setTimeout(() => reject(new Error('timeout ' + CHECK_TIMEOUT_MS + 'ms: ' + name)), CHECK_TIMEOUT_MS);
  });
  return Promise.race([promise, expired]).finally(() => clearTimeout(timer));
}

async function check(name, run) {
  console.error('[ux] start: ' + name);
  try {
    await withTimeout(name, run());
    results.push({name, ok: true});
  } catch (error) {
    results.push({name, ok: false, detail: String(error.message).slice(0, MAX_DETAIL_CHARS)});
  }
  console.error('[ux] end: ' + name + ' -> ' + results.at(-1).ok);
}

const adminContext = await browser.createBrowserContext();
const loginContext = await browser.createBrowserContext();
const kioskContext = await browser.createBrowserContext();
try {
  const admin = await newPage(adminContext);
  await useViewport(admin, DESKTOP_VIEWPORTS[0][0], DESKTOP_VIEWPORTS[0][1]);
  await admin.goto(base + '/shelly/', {waitUntil: 'networkidle0'});
  await loginAdmin(admin);
  await check('desktop 1440/1024: teks terlihat >= 11px di Ringkasan, Histori, Produksi, Notifikasi, Pengaturan', () => assertDesktopText(admin));
  await check('ponsel 390: teks terlihat >= 10px di halaman utama', () => assertPhoneText(admin));
  await check('ponsel 390: KPI pertama <= 320px dan tombol header >= 44px', () => assertOverviewKpiAndActions(admin));
  await check('login 320/390: tanpa overflow dan judul memuat "Kendalikan pengeluaran"', () => assertLoginLayout(loginContext));
  await check('empty state di 320/390/1440 terbaca penuh tanpa geser tabel', () => assertEmptyStatesFit(admin));
  await check('B1 ponsel 320/390: tabel shift jadi kartu tanpa geser horizontal, kg/kWh/Rp-kg terlihat', () => assertShiftCardsOnPhone(admin));
  await check('B1 desktop 1440: kolom Aksi paling kanan dan tabel shift tidak terpotong', () => assertShiftTableDesktop(admin));
  await check('B2 ganti tanggal produksi memuat laporan tanpa submit; respons usang dibuang', () => assertReportLoadsOnDayChange(admin));
  await check('B2 tautan transaksi berada di kartu filter tanggal', () => assertInventoryLinkInFilterCard(admin));
  await check('B2 pelapor awal ramah dengan nilai mentah di title; versi 1 tanpa baris Versi', () => assertReporterLabels(admin));
  await check('B2 riwayat ponsel 390: baris pertama <= 600px, paginasi atas hilang, kartu tanpa geser', () => assertHistoryPhoneCards(admin));
  await check('B2 notifikasi 0 hasil: paginasi tidak tampil', () => assertAlertPagerHiddenWhenSinglePage(admin));
  await check('B3 catatan rata-rata: kalimat ringkas terlihat, "Cara menghitung" tertutup (390 dan 1440)', () => assertAverageNotes(admin));
  await check('B3 riwayat harian 1440: kolom Cakupan+Kualitas digabung, tanggal Sen, 7 Des 2026, baris <= 52px', () => assertHistoryDailyRows(admin));
  await check('B3 catatan rekap bulanan berada di dalam padding kartu (390 dan 1440)', () => assertMonthlyNoteInsideCard(admin));
  await check('kiosk 1280x800/1024x768: teks >= 12px, kg dan tinjau terlihat', () => assertKiosk(kioskContext));
  assert.deepEqual(errors, [], 'pageerror');
  assert.deepEqual(external, [], 'permintaan eksternal');
} finally {
  await adminContext.close();
  await loginContext.close();
  await kioskContext.close();
  await browser.disconnect();
}

const failed = results.filter(result => !result.ok);
console.log(JSON.stringify({passed: failed.length === 0, checks: results.map(({name, ok}) => ({name, ok}))}, null, 1));
for (const result of failed) console.error('FAILED: ' + result.name + '\n' + result.detail);
assert.equal(failed.length, 0, failed.length + ' pemeriksaan gagal');
console.log(JSON.stringify({passed: true, checks: results.length, errors, external}));

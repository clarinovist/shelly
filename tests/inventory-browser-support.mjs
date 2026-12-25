// Shared helpers for the history-only Stok browser harnesses (disposable local server only).
import puppeteer from 'puppeteer-core';
import assert from 'node:assert/strict';

export const BASE = process.env.TEST_URL;
assert.equal(BASE, 'http://localhost:8113', 'Disposable local server only');
export const HISTORY_NOTE = 'Stok bertambah otomatis dari laporan Produksi. Barang masuk, kiriman, dan penyesuaian dicatat di Aplikasi Gudang.';
export const WIDTHS = [320, 390, 768, 1440];
export const MOVE_KINDS = ['stock', 'receipt', 'shipment', 'adjustment', 'production'];
export const WRITE_CONTROL_IDS = ['wf-operator-home', 'wf-source-open', 'wf-sources-panel', 'wf-resume', 'wf-create', 'wf-manual-help',
  'wf-editor', 'wf-form', 'wf-save', 'wf-new', 'wf-kind-dialog', 'wf-edit'];
const CHROME = (process.env.CHROME_PATH || '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome');
const READ_BUDGET = 140; // the server answers 180 workflow reads per minute per session; stay well under
const WINDOW_MS = 60000;
const PASSWORD_ENV = {admin: 'ADMIN_PASSWORD', viewer: 'VIEWER_PASSWORD', 'inventory-control': 'INVENTORY_CONTROL_PASSWORD'};
const DOCUMENT_WRITE = /\/workflow\/documents(\/\d+)?$/;
const STATUS_CHANGE = /\/workflow\/documents\/\d+\/(cancel|post)$/;
const delay = ms => new Promise(resolve => setTimeout(resolve, ms));

export async function start({intercept = null} = {}) {
  const browser = await puppeteer.launch({executablePath: CHROME, headless: true});
  const page = await browser.newPage();
  const errors = [], requests = [], notFound = [], readTimes = [], flags = {dismissNext: false};
  page.setDefaultTimeout(10000);
  page.on('pageerror', e => errors.push(e.message));
  const responses = [];
  page.on('response', r => {
    const path = new URL(r.url()).pathname;
    if (r.status() === 404 && new URL(r.url()).origin === BASE) notFound.push(path);
    if (path.startsWith('/shelly/api/')) responses.push(r.status() + ' ' + r.request().method() + ' ' + path);
  });
  page.on('dialog', d => {
    if (flags.dismissNext) {flags.dismissNext = false; return d.dismiss();}
    return d.accept(d.type() === 'prompt' ? 'Alasan pengujian lokal' : undefined);
  });
  await page.setRequestInterception(true);
  page.on('request', async r => {
    const url = new URL(r.url()), path = url.pathname;
    if (url.origin !== BASE && !r.url().startsWith('data:')) return r.abort();
    if (path.startsWith('/shelly/api/')) {
      requests.push({method: r.method(), path});
      if (r.method() === 'GET' && path.includes('/workflow/')) readTimes.push(Date.now());
    }
    if (intercept && await intercept(r, path)) return;
    return r.continue();
  });

  async function budget() {
    const recent = () => readTimes.filter(t => t > Date.now() - WINDOW_MS);
    while (recent().length >= READ_BUDGET) await delay(1000);
  }
  async function click(selector, {minHeight = 0} = {}) {
    await budget();
    await page.$eval(selector, e => e.scrollIntoView({block: 'center', inline: 'center'}));
    const box = await page.$eval(selector, e => {
      const r = e.getBoundingClientRect(), x = r.x + r.width / 2, y = r.y + r.height / 2;
      return {x, y, height: r.height, hit: e.contains(document.elementFromPoint(x, y))};
    });
    assert.ok(box.hit, selector + ' must be reachable');
    assert.ok(box.height >= minHeight, selector + ' touch target ' + box.height);
    if (page.viewport().hasTouch) await page.touchscreen.tap(box.x, box.y); else await page.mouse.click(box.x, box.y);
    await delay(120);
  }
  const set = (selector, value) => page.$eval(selector, (e, v) => {e.value = v; e.dispatchEvent(new Event('change', {bubbles: true}));}, value);
  const idle = () => page.waitForFunction(() => !state.busy && !document.getElementById('wf-refresh').disabled);
  async function openInventory() {
    await page.waitForFunction(() => !document.getElementById('refresh').disabled);
    await click('[data-page="inventory"]');
    await page.waitForFunction(() => state.page === 'inventory' && !state.busy && !document.getElementById('wf-body').hidden);
  }
  async function login(user) {
    await page.type('#username', user);
    await page.type('#password', process.env[PASSWORD_ENV[user]]);
    await click('#login-form button');
    await page.waitForSelector('#app-screen:not([hidden])');
    await page.waitForFunction(() => !state.busy);
    if (user !== 'inventory-control') await openInventory();
    else await page.waitForFunction(() => state.page === 'inventory' && !document.getElementById('wf-body').hidden);
  }
  async function tab(name) {
    await click('[data-wf-tab="' + name + '"]');
    await idle();
  }
  // Opening "Keluar masuk stok" always starts from the default filter; other kinds are applied through the form.
  async function moves(kind = 'stock') {
    await tab('moves');
    if (kind !== 'stock') await filter({'#wf-filter-kind': kind});
  }
  async function filter(values, {reset = false} = {}) {
    if (!await page.$eval('#wf-filter', e => e.closest('details').open)) await click('details:has(> #wf-filter) > summary');
    if (reset) await click('#wf-filter-reset');
    for (const [selector, value] of Object.entries(values)) await set(selector, value);
    await click('#wf-filter [type="submit"]');
    await idle();
  }
  const read = path => page.evaluate(p => api(p), path);
  // innerWidth grows with the content on phone emulation, so compare against the configured viewport.
  const noOverflow = label => page.evaluate(width => document.documentElement.scrollWidth > width, page.viewport().width).then(over => assert.equal(over, false, 'horizontal overflow ' + label));
  const text = selector => page.$eval(selector, e => e.textContent);
  async function resize(width, height = 950) {
    await page.setViewport({width, height, isMobile: width < 768, hasTouch: width < 768});
    await page.waitForSelector('#app-screen:not([hidden])');
  }
  const since = (mark, predicate) => requests.slice(mark).filter(predicate);
  const writes = {
    documentWrites: (mark = 0) => since(mark, r => ['POST', 'PUT', 'PATCH', 'DELETE'].includes(r.method) && DOCUMENT_WRITE.test(r.path)),
    statusChanges: (mark = 0) => since(mark, r => r.method === 'POST' && STATUS_CHANGE.test(r.path)),
    configLoads: (mark = 0) => since(mark, r => r.path.endsWith('/api/production/config')),
    mark: () => requests.length,
  };
  async function assertReadOnlyPage() {
    for (const id of WRITE_CONTROL_IDS) assert.equal(await page.$('#' + id), null, '#' + id + ' must not exist');
    assert.equal(await page.$$eval('[data-wf-quick],[data-wf-quick-view],[data-wf-kind],[data-source-entry]', es => es.length), 0);
    assert.equal(await text('#wf-history-note'), HISTORY_NOTE);
    assert.equal(await page.$eval('#wf-history-note', e => e.checkVisibility()), true);
  }
  async function diagnose() {
    const view = await page.evaluate(() => ({page: state.page, status: document.getElementById('wf-status')?.textContent,
      list: document.getElementById('wf-list-feedback')?.textContent, applied: document.getElementById('wf-applied')?.textContent,
      rows: document.querySelectorAll('#wf-documents tr').length, pressed: [...document.querySelectorAll('[data-wf-tab][aria-pressed="true"]')].map(e => e.dataset.wfTab),
      kindField: document.getElementById('wf-filter-kind')?.value, kindHidden: document.getElementById('wf-filter-kind-field')?.hidden, openDialogs: [...document.querySelectorAll('dialog[open]')].map(e => e.id)}));
    console.error(JSON.stringify({view, errors, notFound, lastResponses: responses.slice(-12)}));
  }
  async function close() {await browser.close();}
  return {browser, page, errors, notFound, flags, click, set, idle, openInventory, login, tab, moves, filter, read, noOverflow, text, resize, writes, assertReadOnlyPage, close, diagnose, delay};
}

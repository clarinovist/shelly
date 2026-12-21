import assert from 'node:assert/strict';
import {mkdir} from 'node:fs/promises';
import {start, BASE, WIDTHS, DOCUMENT_TABS} from './inventory-browser-support.mjs';

const evidence = process.env.WORKFLOW_BROWSER_EVIDENCE || 'private/workflow-evidence';
const day = process.env.TEST_DAY;
const WORKFLOW = 'production/workflow/';
let failNextStatus = false, failNextList = false, delayNextList = false, failNextAudit = false, disabledStatus = false;
const respond = (r, status, body) => r.respond({status, contentType: 'application/json', body});
const h = await start({intercept: async (r, path) => {
  if (disabledStatus && path.endsWith('/workflow/status')) {
    respond(r, 200, '{"enabled":false,"storage_ready":false,"posting_enabled":false,"automatic_production_stock":false,"summary":null}'); return true;
  }
  if (failNextAudit && path.endsWith('/audit')) {failNextAudit = false; respond(r, 503, '{"detail":"Audit uji gagal"}'); return true;}
  if (failNextStatus && path.endsWith('/workflow/status')) {failNextStatus = false; respond(r, 503, '{"detail":"Status uji gagal"}'); return true;}
  if (r.method() !== 'GET' || !path.endsWith('/workflow/documents')) return false;
  if (failNextList) {failNextList = false; respond(r, 503, '{"detail":"Daftar uji gagal"}'); return true;}
  if (delayNextList) {
    delayNextList = false;
    const response = await fetch(r.url(), {headers: r.headers()}), body = await response.text();
    await h.delay(700); respond(r, response.status, body); return true;
  }
  return false;
}});
const {page} = h;
const rows = () => page.$$eval('#wf-documents tr', es => es.length);
const docs = query => h.read(WORKFLOW + 'documents?' + query);
const balances = async () => Object.fromEntries((await h.read(WORKFLOW + 'stock')).map(s => [s.name, s.balance]));
const onlyDoc = async query => {const data = await docs(query); assert.equal(data.rows.length, 1, query); return data.rows[0];};
async function openDetail(id) {
  await h.click('[data-wf-detail="' + id + '"]');
  await page.waitForSelector('#wf-detail[open]');
  await page.waitForFunction(i => document.getElementById('wf-detail-title').textContent.includes('#' + i) && document.getElementById('wf-audit').textContent.length > 0, {}, id);
}
const closeDetail = () => h.click('#wf-close');
async function allTransactions() {await h.tab('documents'); await page.waitForFunction(() => document.querySelectorAll('#wf-documents tr').length > 0);}

try {
  await mkdir(evidence, {recursive: true});
  await page.setViewport({width: 1440, height: 1000});
  await page.goto(BASE + '/shelly/', {waitUntil: 'networkidle0'});
  await h.login('admin');
  const inventoryMark = h.writes.mark();
  assert.equal(await page.$eval('[data-wf-tab="receipt"]', e => e.getAttribute('aria-pressed')), 'true', 'Barang Masuk opens first');
  assert.equal(await page.$('[data-section-target="production:workflow"]'), null);
  await h.assertReadOnlyPage();
  const reportBefore = await h.read('production/report?view=shift&day=' + day);
  const stockBefore = await balances();

  // Every list is history: Barang Masuk, Hasil Produksi, Kirim Stok, Rekap, Semua transaksi (with adjustments).
  for (const name of DOCUMENT_TABS) {
    await h.tab(name);
    await page.waitForFunction(() => document.querySelectorAll('#wf-documents tr').length > 0);
    assert.equal(await page.$eval('[data-wf-panel="documents"]', e => e.hidden), false, name);
  }
  await h.tab('production');
  assert.match(await h.text('#wf-documents'), /Hasil uji/);
  await h.tab('shipment');
  assert.equal(await page.$('#wf-documents img'), null, 'customer text is escaped in the list');
  assert.match(await h.text('#wf-documents'), /<img src=x onerror=alert\(1\)> Customer/);
  await h.tab('recap');
  assert.match(await h.text('#wf-recap-summary'), /Total seluruh hasil filter/);

  // Semua transaksi: filters, pagination, export.
  await allTransactions();
  const everything = (await docs('limit=1')).total;
  assert.ok(everything > 10);
  assert.ok(await page.$$eval('#wf-filter-kind option', es => es.some(e => e.value === 'adjustment')));
  await page.select('#wf-pages-top-size', '10');
  await page.waitForFunction(() => document.querySelectorAll('#wf-documents tr').length === 10);
  await h.click('#wf-pages-top [data-next]');
  await page.waitForFunction(n => document.querySelectorAll('#wf-documents tr').length === n - 10, {}, everything);
  await page.select('#wf-pages-top-size', '25');
  await page.waitForFunction(n => document.querySelectorAll('#wf-documents tr').length === n, {}, everything);
  const csv = await page.evaluate(async () => (await fetch(document.getElementById('wf-export').href)).text());
  assert.ok(csv.includes('kg'));
  const lineCount = (await docs('limit=50')).rows.reduce((total, row) => total + row.payload.lines.length, 0);
  assert.equal(csv.trim().split('\n').length, lineCount + 1, 'CSV holds one row per document line plus its header');
  const appliedExport = await page.$eval('#wf-export', e => e.href);
  await h.filter({'#wf-filter-kind': 'adjustment'});
  assert.match(await h.text('#wf-applied'), /Penyesuaian Stok/);
  assert.equal(await rows(), 1);
  assert.notEqual(await page.$eval('#wf-export', e => e.href), appliedExport);
  const adjustment = await onlyDoc('kind=adjustment');
  await openDetail(adjustment.id);
  assert.match(await h.text('#wf-detail-content'), /Stok tercatat sebelumnya: 120 kg/);
  assert.match(await h.text('#wf-detail-content'), /Rusak <img src=x onerror=alert\(1\)>/);
  assert.equal(await page.$('#wf-detail-content img'), null);
  assert.equal(await page.$eval('#wf-post', e => e.hidden), true, 'adjustments are never booked from here');
  assert.equal(await page.$eval('#wf-actions', e => e.hidden), false, 'admin may still cancel');
  await closeDetail();
  await h.filter({'#wf-filter-status': 'cancelled', '#wf-filter-kind': ''}, {reset: true});
  assert.equal(await rows(), 1);
  const cancelledCsv = await page.evaluate(async () => (await fetch(document.getElementById('wf-export').href)).text());
  assert.equal(cancelledCsv.trim().split('\n').length, 2);
  failNextList = true; await h.click('#wf-filter-reset');
  await page.waitForFunction(() => document.getElementById('wf-list-feedback').textContent.includes('Daftar uji gagal'));
  assert.equal(new URL(await page.$eval('#wf-export', e => e.href)).searchParams.get('status'), 'cancelled', 'failed load keeps the shown filter');
  await h.click('#wf-filter-reset');
  await page.waitForFunction(n => document.querySelectorAll('#wf-documents tr').length === n, {}, everything);
  delayNextList = true;
  await h.set('#wf-filter-kind', 'shipment'); await h.click('#wf-filter [type="submit"]'); await h.click('#wf-filter-reset');
  await h.delay(900);
  assert.match(await h.text('#wf-applied'), /Semua jenis/, 'a stale list response never replaces a newer filter');
  await h.click('details:has(> #wf-filter) > summary');

  // Audit trail: two pages, and a failed audit load reports itself.
  const revised = (await docs('kind=receipt&limit=100')).rows.find(r => r.version === 12);
  assert.ok(revised, 'fixture draft with a long audit trail');
  await allTransactions();
  failNextAudit = true;
  await h.click('[data-wf-detail="' + revised.id + '"]');
  await page.waitForFunction(() => document.getElementById('wf-audit').textContent.includes('Audit uji gagal'));
  await closeDetail();
  await openDetail(revised.id);
  await page.waitForFunction(() => document.querySelectorAll('#wf-audit > article').length === 10);
  assert.ok(await page.$eval('#wf-audit summary', e => e.getBoundingClientRect().height >= 44));
  await h.click('#wf-audit-pages [data-next]');
  await page.waitForFunction(() => document.querySelectorAll('#wf-audit > article').length === 2);
  await page.keyboard.press('Escape');
  await page.waitForFunction(() => !document.getElementById('wf-detail').open);
  assert.equal(await page.evaluate(() => document.activeElement.dataset.wfDetail), String(revised.id), 'focus returns to the row');

  // An old draft: readable, nothing to edit, Bukukan disabled while posting is off.
  const draftProduction = await onlyDoc('kind=production&status=draft');
  await openDetail(draftProduction.id);
  assert.equal(await page.$('#wf-edit'), null);
  assert.equal(await page.$eval('#wf-post', e => e.disabled), true);
  assert.equal(await page.$eval('#wf-post', e => e.title), 'Pembukuan belum diaktifkan');
  assert.match(await h.text('#wf-link-help'), /bukan bukti hubungan/);
  await closeDetail();

  // Stock and movement history, plus the admin-only catalog and opening balances.
  const ids = Object.fromEntries((await h.read(WORKFLOW + 'stock')).map(s => [s.name, s.id]));
  await h.tab('stock');
  await h.click('[data-wf-stock="' + ids['Bahan uji'] + '"]');
  await page.waitForFunction(() => /Penyesuaian Stok/.test(document.getElementById('wf-movements').textContent));
  assert.match(await h.text('#wf-movements'), /Barang Masuk/);
  await h.tab('material');
  assert.match(await h.text('#wf-catalog-list'), /Bahan uji/);
  assert.equal(await page.$eval('#wf-article-create', e => e.hidden), false, 'master barang is admin work');
  await h.click('[data-wf-opening="' + ids['Bahan uji'] + '"]');
  await page.waitForFunction(() => /100 kg/.test(document.getElementById('wf-opening-history').textContent));
  assert.equal(await page.$eval('#wf-opening-form', e => e.hidden), false);
  await h.click('#wf-opening-close');

  // Admin cancellation of an old draft (stock untouched) and of a posted shipment (stock reversed).
  const draftShipment = await onlyDoc('kind=shipment&status=draft');
  await allTransactions();
  await openDetail(draftShipment.id);
  assert.equal(await page.$('#wf-detail-content img'), null);
  await h.click('#wf-cancel');
  await page.waitForFunction(() => document.getElementById('wf-detail-content').textContent.includes('Dibatalkan'));
  assert.equal((await h.read(WORKFLOW + 'documents/' + draftShipment.id)).status, 'cancelled');
  assert.deepEqual(await balances(), stockBefore, 'cancelling a draft never changes stock');
  await closeDetail();
  const postedShipment = await onlyDoc('kind=shipment&status=posted');
  await openDetail(postedShipment.id);
  await h.click('#wf-cancel');
  await page.waitForFunction(() => document.getElementById('wf-detail-content').textContent.includes('Dibatalkan'));
  assert.equal((await balances())['Hasil uji'], '50');
  assert.equal(stockBefore['Hasil uji'], '45');
  await closeDetail();
  assert.equal(h.writes.statusChanges().length, 2);
  assert.deepEqual(h.writes.configLoads(inventoryMark), [], 'Persediaan no longer loads production/config');
  assert.deepEqual(h.writes.documentWrites(inventoryMark), [], 'no document create/revise request from the dashboard');

  // Date context from a detail never writes anything and keeps the other workspace's draft.
  await allTransactions();
  await openDetail(draftProduction.id);
  await h.click('#wf-production-link');
  await page.waitForFunction(() => state.page === 'production' && !state.busy);
  assert.equal(await page.$eval('#production-day', e => e.value), day);
  assert.equal(await page.evaluate(() => document.activeElement.id), 'page-title');
  await h.click('[data-section-target="production:entry"]');
  await h.set('#production-entry-kg', '123'); await h.set('#production-reason', 'Isian produksi tetap');
  await h.click('[data-section-target="production:report"]');
  await h.click('#production-inventory-link');
  await page.waitForFunction(() => state.page === 'inventory' && !state.busy);
  assert.equal(await page.$eval('#wf-filter-start', e => e.value), day);
  assert.equal(await page.$eval('#wf-filter-end', e => e.value), day);
  assert.equal(await page.$eval('#wf-filter-kind', e => e.value), 'production');
  assert.equal(await rows(), (await docs('kind=production&start_day=' + day + '&end_day=' + day)).total);
  await h.click('[data-page="production"]');
  await page.waitForFunction(() => !state.busy);
  await h.click('[data-section-target="production:entry"]');
  assert.equal(await page.$eval('#production-reason', e => e.value), 'Isian produksi tetap');
  await h.openInventory();
  const reportAfter = await h.read('production/report?view=shift&day=' + day);
  assert.deepEqual(reportAfter, reportBefore, 'viewing and cancelling never changes production or energy');

  // Layout at every width: nothing overflows and every list stays reachable.
  for (const width of WIDTHS) {
    await h.resize(width);
    await h.openInventory();
    await h.tab('receipt');
    const visibleNav = await page.$$eval('.sidebar [data-page]', es => es.filter(e => e.checkVisibility()).map(e => e.dataset.page));
    assert.deepEqual(visibleNav, width < 768 ? ['overview', 'history', 'thermo', 'production', 'inventory', 'settings'] : ['overview', 'history', 'thermo', 'production', 'inventory', 'alerts', 'settings']);
    if (width < 768) {
      const targets = await page.$$eval('.sidebar [data-page]', es => es.filter(e => e.checkVisibility()).map(e => {
        const r = e.getBoundingClientRect(), label = e.querySelector('.nav-text');
        return {page: e.dataset.page, width: r.width, height: r.height, textWidth: label.scrollWidth, textSpace: label.clientWidth};
      }));
      assert.ok(targets.every(t => t.width >= 44 && t.height >= 44 && t.textWidth <= t.textSpace), JSON.stringify({width, targets}));
    }
    if (width <= 390) {
      const layout = await page.evaluate(() => {
        const tabs = [...document.querySelectorAll('.workflow-tabs .section-button')].filter(e => e.checkVisibility());
        const status = document.getElementById('wf-status').getBoundingClientRect(), refresh = document.getElementById('wf-refresh').getBoundingClientRect();
        const pagination = document.getElementById('wf-pages-top');
        return {tabRows: new Set(tabs.map(e => Math.round(e.getBoundingClientRect().top))).size,
          tabsSingleLine: tabs.every(e => e.scrollHeight <= e.clientHeight && getComputedStyle(e).whiteSpace === 'nowrap'),
          statusRefreshAligned: Math.abs(status.top + status.height / 2 - (refresh.top + refresh.height / 2)) < 2,
          paginationRows: new Set([...pagination.children].map(e => Math.round(e.getBoundingClientRect().top))).size};
      });
      assert.deepEqual(layout, {tabRows: 3, tabsSingleLine: true, statusRefreshAligned: true, paginationRows: 2}, JSON.stringify({width, layout}));
    }
    for (const name of visibleNav) {
      await h.click('[data-page="' + name + '"]');
      await page.waitForFunction(() => !document.getElementById('refresh').disabled);
      assert.equal(await page.evaluate(() => document.activeElement.id), 'page-title');
    }
    await h.openInventory();
    for (const name of ['receipt', 'production', 'shipment', 'material', 'product', 'recap', 'documents', 'stock', 'catalog']) {
      await h.tab(name);
      await h.noOverflow(width + '/' + name);
    }
    if (width < 768) {
      const cues = await page.evaluate(() => {
        const catalog = document.querySelector('#wf-catalog-list .admin-list-scroll'), cue = catalog?.previousElementSibling;
        return {cue: !!cue?.classList.contains('horizontal-scroll-cue') && !cue.hidden, shadow: catalog?.classList.contains('is-scrollable'),
          controlsHidden: document.getElementById('wf-catalog-list-prev').parentElement.hidden};
      });
      assert.deepEqual(cues, {cue: true, shadow: true, controlsHidden: true}, JSON.stringify({width, cues}));
    }
    await h.tab('documents');
    await page.focus('[data-wf-tab="documents"]'); await page.keyboard.press('Enter');
    assert.equal(await page.$eval('[data-wf-panel="documents"]', e => e.hidden), false);
    if (width < 768) {
      await page.$eval('#wf-documents', e => {const table = e.closest('.table-scroll'); table.scrollIntoView({block: 'center'}); table.focus();});
      await page.keyboard.press('ArrowRight');
      await page.waitForFunction(() => document.getElementById('wf-documents').closest('.table-scroll').scrollLeft > 0);
    }
    await page.evaluate(() => {document.activeElement?.blur(); window.scrollTo(0, 0);});
    await page.screenshot({path: evidence + '/viewport-' + width + '.png'});
  }

  // Viewer: the same history, nothing to change, and a clean reset after logout.
  await page.setViewport({width: 1440, height: 1000});
  delayNextList = true; await h.click('#wf-refresh');
  await h.click('#logout'); await page.waitForSelector('#login-screen:not([hidden])'); await h.delay(900);
  assert.equal(await h.text('#wf-documents'), '', 'a late list response never repaints after logout');
  await h.login('viewer');
  await h.assertReadOnlyPage();
  await allTransactions();
  await h.click('[data-wf-detail]');
  await page.waitForSelector('#wf-detail[open]');
  assert.equal(await page.$eval('#wf-actions', e => e.hidden), true);
  await closeDetail();
  await h.tab('catalog');
  assert.equal(await page.$eval('#wf-article-create', e => e.hidden), true);
  assert.equal(await page.$eval('#wf-article-editor', e => e.hidden), true);
  await h.click('[data-wf-opening="' + ids['Bahan uji'] + '"]');
  assert.equal(await page.$eval('#wf-opening-form', e => e.hidden), true);
  await h.click('#wf-opening-close');
  disabledStatus = true; await h.click('#wf-refresh'); await page.waitForFunction(() => !document.getElementById('wf-refresh').disabled);
  assert.equal(await page.$eval('#wf-body', e => e.hidden), true);
  assert.match(await h.text('#wf-status'), /Persediaan belum aktif/);
  assert.equal(await page.$eval('#wf-history-note', e => e.checkVisibility()), true, 'the history-only note shows even when inactive');
  disabledStatus = false; await h.click('#wf-refresh'); await page.waitForFunction(() => !document.getElementById('wf-refresh').disabled);
  assert.equal(await page.$eval('#wf-body', e => e.hidden), false);
  failNextStatus = true; await h.click('#wf-refresh'); await page.waitForFunction(() => !document.getElementById('wf-refresh').disabled);
  assert.match(await h.text('#wf-status'), /Status uji gagal/);

  assert.deepEqual(h.writes.documentWrites(), [], 'no document create/revise request in the whole run');
  assert.equal(h.writes.statusChanges().length, 2);
  assert.deepEqual(h.notFound, []);
  assert.deepEqual(h.errors, []);
  console.log(JSON.stringify({passed: true, lists: ['receipt', 'production', 'shipment', 'recap', 'documents'], adjustments: true, pagination: true,
    export: true, audit: true, stockCard: true, adminCancelDraftAndPosted: true, viewerReadOnly: true, documentWrites: 0, widths: WIDTHS, errors: h.errors}));
} catch (error) {
  await page.screenshot({path: evidence + '/failure.png', fullPage: true}).catch(() => {});
  await h.diagnose();
  throw error;
} finally {
  await h.close();
}

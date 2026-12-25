import assert from 'node:assert/strict';
import {mkdir} from 'node:fs/promises';
import {start, BASE, WIDTHS, MOVE_KINDS} from './inventory-browser-support.mjs';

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
async function showMoves(kind = 'stock') {await h.moves(kind); await page.waitForFunction(() => document.querySelectorAll('#wf-documents tr').length > 0);}
const shiftShown = () => page.$eval('#wf-filter-shift-field', e => e.checkVisibility());
const exportParams = () => page.$eval('#wf-export', e => Object.fromEntries(new URL(e.href).searchParams));
// A tall viewport keeps the fixed phone navigation below the content instead of across it.
async function screenshot(name, width) {
  await h.resize(width, 1500);
  await page.evaluate(() => {
    document.querySelector('#wf-filter').closest('details').open = false;
    document.querySelectorAll('#production-workflow :is(.table-scroll, .admin-list-scroll)').forEach(e => {e.scrollLeft = 0;});
    document.activeElement?.blur(); window.scrollTo(0, 0);
  });
  await page.screenshot({path: 'private/' + name + '.png'});
  await h.resize(width);
}

try {
  await mkdir(evidence, {recursive: true});
  await page.setViewport({width: 1440, height: 1000});
  await page.goto(BASE + '/shelly/', {waitUntil: 'networkidle0'});
  await h.login('admin');
  const inventoryMark = h.writes.mark();
  assert.equal(await page.$eval('[data-wf-tab="stock"]', e => e.getAttribute('aria-pressed')), 'true', 'Stok barang opens first');
  assert.equal(await page.$('[data-section-target="production:workflow"]'), null);
  await h.assertReadOnlyPage();
  const reportBefore = await h.read('production/report?view=shift&day=' + day);
  const stockBefore = await balances();
  assert.match(await h.text('#wf-catalog-list'), /\d kg/, 'known stock carries its unit');

  // Default movement list: what was recorded for stock itself, without copies of production reports.
  await showMoves();
  assert.doesNotMatch(await h.text('#wf-documents'), /Hasil Produksi/);
  assert.equal(await shiftShown(), false);
  assert.deepEqual(await page.$$eval('#wf-filter-kind option', es => es.map(e => e.value)), ['stock', 'receipt', 'shipment', 'adjustment', 'production']);
  for (const kind of MOVE_KINDS) {
    await showMoves(kind);
    assert.equal(await page.$eval('[data-wf-panel="moves"]', e => e.hidden), false, kind);
  }
  await showMoves('production');
  assert.match(await h.text('#wf-documents'), /Hasil uji/, 'report copies are still reachable');
  assert.equal(await shiftShown(), true);
  await h.filter({'#wf-filter-shift': '1'});
  assert.equal((await exportParams()).shift_number, '1');
  await h.filter({'#wf-filter-kind': 'receipt'});
  assert.equal(await shiftShown(), false);
  assert.equal((await exportParams()).shift_number, undefined, 'a hidden shift is never sent');
  await showMoves('shipment');
  assert.equal(await page.$('#wf-documents img'), null, 'customer text is escaped in the list');
  assert.match(await h.text('#wf-documents'), /<img src=x onerror=alert\(1\)> Customer/);

  // Semua keluar masuk: filters, pagination, export.
  await showMoves();
  const everything = (await docs('kind=stock&limit=1')).total;
  assert.ok(everything > 10);
  await page.select('#wf-pages-top-size', '10');
  await page.waitForFunction(() => document.querySelectorAll('#wf-documents tr').length === 10);
  await h.click('#wf-pages-top [data-next]');
  await page.waitForFunction(n => document.querySelectorAll('#wf-documents tr').length === n - 10, {}, everything);
  await page.select('#wf-pages-top-size', '25');
  await page.waitForFunction(n => document.querySelectorAll('#wf-documents tr').length === n, {}, everything);
  const csv = await page.evaluate(async () => (await fetch(document.getElementById('wf-export').href)).text());
  assert.ok(csv.includes('kg'));
  const lineCount = (await docs('kind=stock&limit=50')).rows.reduce((total, row) => total + row.payload.lines.length, 0);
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
  await h.filter({'#wf-filter-status': 'cancelled', '#wf-filter-kind': 'stock'}, {reset: true});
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
  assert.match(await h.text('#wf-applied'), /Semua keluar masuk/, 'a stale list response never replaces a newer filter');
  await h.click('details:has(> #wf-filter) > summary');

  // Audit trail: two pages, and a failed audit load reports itself.
  const revised = (await docs('kind=receipt&limit=100')).rows.find(r => r.version === 12);
  assert.ok(revised, 'fixture draft with a long audit trail');
  await showMoves();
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
  await showMoves('production');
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
  assert.match(await h.text('#wf-catalog-list'), /Bahan uji/);
  assert.equal(await page.$eval('#wf-article-create', e => e.hidden), false, 'master barang is admin work');
  await h.click('[data-wf-opening="' + ids['Bahan uji'] + '"]');
  await page.waitForFunction(() => /100 kg/.test(document.getElementById('wf-opening-history').textContent));
  assert.equal(await page.$eval('#wf-opening-form', e => e.hidden), false);
  await h.click('#wf-opening-close');

  // Admin cancellation of an old draft (stock untouched) and of a posted shipment (stock reversed).
  const draftShipment = await onlyDoc('kind=shipment&status=draft');
  await showMoves();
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
  assert.deepEqual(h.writes.configLoads(inventoryMark), [], 'Stok no longer loads production/config');
  assert.deepEqual(h.writes.documentWrites(inventoryMark), [], 'no document create/revise request from the dashboard');

  // Date context from a detail never writes anything and keeps the other workspace's draft.
  await showMoves('production');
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
  assert.equal(await page.$eval('[data-wf-tab="moves"]', e => e.getAttribute('aria-pressed')), 'true');
  assert.equal(await page.$eval('#wf-filter-kind', e => e.value), 'stock');
  assert.equal(await rows(), (await docs('kind=stock&start_day=' + day + '&end_day=' + day)).total);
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
    await showMoves();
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
      assert.deepEqual(layout, {tabRows: 1, tabsSingleLine: true, statusRefreshAligned: true, paginationRows: 2}, JSON.stringify({width, layout}));
    }
    for (const name of visibleNav) {
      await h.click('[data-page="' + name + '"]');
      await page.waitForFunction(() => !document.getElementById('refresh').disabled);
      assert.equal(await page.evaluate(() => document.activeElement.id), 'page-title');
    }
    await h.openInventory();
    for (const kind of MOVE_KINDS) {
      await showMoves(kind);
      await h.noOverflow(width + '/' + kind);
    }
    await showMoves();
    if (width === 390) await screenshot('stok-keluar-masuk-390', width);
    await h.tab('stock');
    await h.noOverflow(width + '/stock');
    if (width === 390 || width === 1440) await screenshot('stok-' + width, width);
    if (width < 768) {
      const cues = await page.evaluate(() => {
        const catalog = document.querySelector('#wf-catalog-list .admin-list-scroll'), cue = catalog?.previousElementSibling;
        return {cue: !!cue?.classList.contains('horizontal-scroll-cue') && !cue.hidden, shadow: catalog?.classList.contains('is-scrollable'),
          controlsHidden: document.getElementById('wf-catalog-list-prev').parentElement.hidden};
      });
      assert.deepEqual(cues, {cue: true, shadow: true, controlsHidden: true}, JSON.stringify({width, cues}));
    }
    await page.focus('[data-wf-tab="moves"]'); await page.keyboard.press('Enter');
    assert.equal(await page.$eval('[data-wf-panel="moves"]', e => e.hidden), false);
    await h.idle();
    await page.waitForFunction(() => document.querySelectorAll('#wf-documents tr').length > 0);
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
  await h.openInventory();
  await showMoves();
  delayNextList = true; await h.click('#wf-refresh');
  await h.click('#logout'); await page.waitForSelector('#login-screen:not([hidden])'); await h.delay(900);
  assert.equal(await h.text('#wf-documents'), '', 'a late list response never repaints after logout');
  await h.login('viewer');
  await h.assertReadOnlyPage();
  assert.equal(await page.$eval('[data-wf-tab="stock"]', e => e.getAttribute('aria-pressed')), 'true', 'a new session starts on the stock list');
  await showMoves();
  await h.click('[data-wf-detail]');
  await page.waitForSelector('#wf-detail[open]');
  assert.equal(await page.$eval('#wf-actions', e => e.hidden), true);
  await closeDetail();
  await h.tab('stock');
  assert.equal(await page.$eval('#wf-article-create', e => e.hidden), true);
  assert.equal(await page.$eval('#wf-article-editor', e => e.hidden), true);
  await h.click('[data-wf-opening="' + ids['Bahan uji'] + '"]');
  assert.equal(await page.$eval('#wf-opening-form', e => e.hidden), true);
  await h.click('#wf-opening-close');
  disabledStatus = true; await h.click('#wf-refresh'); await page.waitForFunction(() => !document.getElementById('wf-refresh').disabled);
  assert.equal(await page.$eval('#wf-body', e => e.hidden), true);
  assert.match(await h.text('#wf-status'), /Stok belum aktif/);
  assert.equal(await page.$eval('#wf-history-note', e => e.checkVisibility()), true, 'the history-only note shows even when inactive');
  disabledStatus = false; await h.click('#wf-refresh'); await page.waitForFunction(() => !document.getElementById('wf-refresh').disabled);
  assert.equal(await page.$eval('#wf-body', e => e.hidden), false);
  failNextStatus = true; await h.click('#wf-refresh'); await page.waitForFunction(() => !document.getElementById('wf-refresh').disabled);
  assert.match(await h.text('#wf-status'), /Status uji gagal/);

  assert.deepEqual(h.writes.documentWrites(), [], 'no document create/revise request in the whole run');
  assert.equal(h.writes.statusChanges().length, 2);
  assert.deepEqual(h.notFound, []);
  assert.deepEqual(h.errors, []);
  console.log(JSON.stringify({passed: true, lists: MOVE_KINDS, adjustments: true, pagination: true,
    export: true, audit: true, stockCard: true, adminCancelDraftAndPosted: true, viewerReadOnly: true, documentWrites: 0, widths: WIDTHS, errors: h.errors}));
} catch (error) {
  await page.screenshot({path: evidence + '/failure.png', fullPage: true}).catch(() => {});
  await h.diagnose();
  throw error;
} finally {
  await h.close();
}

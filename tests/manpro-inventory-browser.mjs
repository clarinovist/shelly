import assert from 'node:assert/strict';
import {start, BASE, WIDTHS, MOVE_KINDS} from './inventory-browser-support.mjs';

const day = process.env.TEST_DAY;
const h = await start();
const {page} = h;
const total = text => page.waitForFunction(t => document.getElementById('wf-pages-top').textContent.includes(t), {}, text);
const shiftShown = () => page.$eval('#wf-filter-shift-field', e => !e.hidden);
const historyReady = () => page.waitForFunction(() => document.getElementById('production-history-list').getAttribute('aria-busy') === 'false');
const historyTotalShown = () => page.$$eval('#production-history-total,#production-history-days', es => es.map(e => e.checkVisibility()));
const dayRows = () => page.$$eval('#production-history-days-list tr', es => es.map(e => [...e.cells].map(c => c.textContent)));
async function openReportHistory() {
  await h.click('[data-page="production"]');
  await page.waitForFunction(() => state.page === 'production' && !state.busy);
  await h.click('.section-button[data-section-target="production:history"]');
  await page.waitForFunction(() => !!document.querySelector('#production-history-list [data-history-detail]'));
  await historyReady();
}
// Totals replace the old production recap: they cover the whole filter result, never just the visible page.
async function verifyReportTotals() {
  await openReportHistory();
  const summary = 'Total 32,000 kg dari 15 laporan';
  await page.waitForFunction(t => document.getElementById('production-history-total').textContent === t, {}, summary);
  const today = new Date(Date.parse(day) + 86400000).toISOString().slice(0, 10);
  assert.deepEqual(await dayRows(), [[today, '2', '10,000'], [day, '13', '22,000']]);
  assert.equal(await page.$eval('#production-history-days', e => e.open), false);
  await page.select('#production-history-pages-top-size', '10'); await historyReady();
  await h.click('#production-history-pages-top [data-next]'); await historyReady();
  assert.equal(await h.text('#production-history-total'), summary, 'paging never changes the filter totals');
  await h.click('#production-history-filters > summary');
  const itemValue = await page.$$eval('#production-history-item option', es => es.find(e => e.textContent === 'Pelet laporan')?.value);
  await page.select('#production-history-item', itemValue);
  await h.click('#production-history-filter [type="submit"]'); await historyReady();
  assert.match(await h.text('#production-history-total'), /seluruh item dalam laporan/);
  await page.select('#production-history-status', 'cancelled');
  await h.click('#production-history-filter [type="submit"]'); await historyReady();
  assert.deepEqual(await historyTotalShown(), [false, false], 'cancelled input is never totalled');
  assert.equal(await h.text('#production-history-total'), '');
  await h.click('#production-history-reset'); await historyReady();
  assert.equal(await h.text('#production-history-total'), summary);
  await h.click('#production-history-filters > summary');
}
try {
  await page.setViewport({width: 1440, height: 1000});
  await page.goto(BASE + '/shelly/', {waitUntil: 'networkidle0'});
  await h.login('admin');
  await h.assertReadOnlyPage();
  const reportBefore = await h.read('production/report?view=shift&day=' + day);
  assert.equal(await page.$eval('[data-wf-tab="stock"]', e => e.getAttribute('aria-pressed')), 'true');

  // Stored kg, optional customer and unknown stock are shown as they were logged.
  const goods = await h.read('production/workflow/articles');
  assert.equal(goods.length, 3);
  assert.ok(goods.every(a => a.unit === 'kg' && a.opening_quantity === null));
  assert.match(await h.text('#wf-catalog-list'), /Belum diketahui/);
  await h.moves();
  assert.match(await h.text('#wf-documents'), /Bahan primer/);
  assert.doesNotMatch(await h.text('#wf-documents'), /Hasil Produksi/, 'report copies are not in the default list');
  assert.equal(await shiftShown(), false);
  await h.moves('shipment');
  assert.match(await h.text('#wf-documents'), /Hasil pelet · 10 kg/);
  assert.match(await h.text('#wf-documents'), /—/, 'a shipment without customer stays readable');

  // Copies of production reports stay reachable; shift and product narrow them.
  await h.moves('production');
  assert.equal(await shiftShown(), true);
  await total('27 transaksi');
  await page.select('#wf-pages-top-size', '10');
  await page.waitForFunction(() => document.querySelectorAll('#wf-documents [data-wf-detail]').length === 10);
  await h.click('#wf-pages-top [data-next]');
  await total('11–20 dari 27');
  await h.filter({'#wf-filter-shift': '1', '#wf-filter-product': String(goods.find(a => a.name === 'Hasil pelet').id)});
  await total('1 transaksi');
  const logged = (await h.read('production/workflow/documents?kind=production&shift_number=1')).rows[0];
  assert.equal(logged.payload.afal_kg, '2.5');
  assert.equal(logged.payload.lines.length, 3);
  assert.match(await h.text('#wf-documents'), /Bahan campuran/);
  await h.click('[data-wf-detail="' + logged.id + '"]');
  await page.waitForFunction(() => document.getElementById('wf-detail-content').textContent.includes('Afal timbang: 2,5 kg'));
  assert.match(await h.text('#wf-detail-content'), /Timbang manual/);
  assert.equal(await page.$('#wf-edit'), null, 'logs are corrected from their source, not here');
  await h.click('#wf-close');
  await h.set('#wf-filter-month', day.slice(0, 7));
  assert.equal(await page.$eval('#wf-filter-start', e => e.value), day.slice(0, 7) + '-01');
  // A hidden shift is never sent.
  await h.filter({'#wf-filter-kind': 'receipt'});
  assert.equal(await shiftShown(), false);
  assert.equal(new URL(await page.$eval('#wf-export', e => e.href)).searchParams.has('shift_number'), false);
  await h.click('#wf-filter-reset');
  await total('2 transaksi');
  assert.equal(await page.$eval('#wf-filter-kind', e => e.value), 'stock');
  await verifyReportTotals();
  await h.openInventory();

  assert.ok((await h.read('production/workflow/stock')).every(s => s.balance === null), 'unknown stock is never shown as zero');
  assert.deepEqual(await h.read('production/report?view=shift&day=' + day), reportBefore);
  for (const width of WIDTHS) {
    await h.resize(width);
    await h.openInventory();
    await h.tab('stock');
    await h.noOverflow(width + '/stock');
    for (const kind of MOVE_KINDS) {
      await h.moves(kind);
      await h.noOverflow(width + '/' + kind);
    }
    await openReportHistory();
    await h.click('#production-history-days > summary', {minHeight: 44});
    assert.equal(await page.$eval('#production-history-days', e => e.open), true);
    const belowList = await page.evaluate(() => document.getElementById('production-history-days').getBoundingClientRect().top > document.getElementById('production-history-list').getBoundingClientRect().top);
    assert.equal(belowList, width < 768, 'phones keep the reports first; desktop shows the totals above them');
    await h.noOverflow(width + '/history-totals');
    if (width === 390 || width === 1440) {
      // Today only: few enough rows for the total, the first reports and the per-date table in one picture.
      await h.click('[data-history-days="1"]'); await historyReady();
      assert.equal(await h.text('#production-history-total'), 'Total 10,000 kg dari 2 laporan', 'totals follow the quick range');
      // As tall as the page, so the fixed phone navigation sits below the content.
      await h.resize(width, await page.evaluate(() => document.documentElement.scrollHeight));
      await page.evaluate(() => {document.activeElement?.blur(); window.scrollTo(0, 0);});
      await page.screenshot({path: 'private/riwayat-total-' + width + '.png'});
      await h.resize(width);
      await h.click('[data-history-days="30"]'); await historyReady();
    }
    await h.click('#production-history-days > summary');
  }
  assert.deepEqual(h.writes.documentWrites(), [], 'no document create/revise request from the dashboard');
  assert.deepEqual(h.writes.statusChanges(), []);
  assert.deepEqual(h.notFound, []);
  assert.deepEqual(h.errors, []);
  console.log(JSON.stringify({passed: true, reportTotals: true, filters: true, manualAfalShown: true, customerOptionalShown: true, readOnly: true, reportUnchanged: true, widths: WIDTHS, errors: h.errors}));
} catch (error) {
  await h.diagnose();
  throw error;
} finally {
  await h.close();
}

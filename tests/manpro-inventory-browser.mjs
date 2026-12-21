import assert from 'node:assert/strict';
import {start, BASE, WIDTHS} from './inventory-browser-support.mjs';

const day = process.env.TEST_DAY;
const h = await start();
const {page} = h;
const total = text => page.waitForFunction(t => document.getElementById('wf-pages-top').textContent.includes(t), {}, text);
try {
  await page.setViewport({width: 1440, height: 1000});
  await page.goto(BASE + '/shelly/', {waitUntil: 'networkidle0'});
  await h.login('admin');
  await h.assertReadOnlyPage();
  const reportBefore = await h.read('production/report?view=shift&day=' + day);
  assert.equal(await page.$eval('[data-wf-tab="receipt"]', e => e.getAttribute('aria-pressed')), 'true');

  // Stored kg, optional customer and unknown stock are shown as they were logged.
  const goods = await h.read('production/workflow/articles');
  assert.equal(goods.length, 3);
  assert.ok(goods.every(a => a.unit === 'kg' && a.opening_quantity === null));
  assert.match(await h.text('#wf-documents'), /Bahan primer/);
  await h.tab('shipment');
  assert.match(await h.text('#wf-documents'), /Hasil pelet · 10 kg/);
  assert.match(await h.text('#wf-documents'), /—/, 'a shipment without customer stays readable');

  // Rekap Produksi: totals cover every page; filters narrow rows and totals together.
  await h.tab('recap');
  await total('27 transaksi');
  const summary = await h.text('#wf-recap-summary');
  assert.match(summary, /116 kg/);
  assert.match(summary, /1 afal belum diukur/);
  await page.select('#wf-pages-top-size', '10');
  await page.waitForFunction(() => document.querySelectorAll('#wf-documents [data-wf-detail]').length === 10);
  await h.click('#wf-pages-top [data-next]');
  assert.equal(await h.text('#wf-recap-summary'), summary, 'paging never changes the filter totals');
  await h.filter({'#wf-filter-shift': '1', '#wf-filter-product': String(goods.find(a => a.name === 'Hasil pelet').id)});
  await total('1 transaksi');
  assert.match(await h.text('#wf-recap-summary'), /90 kg/);
  const logged = (await h.read('production/workflow/documents?kind=production&shift_number=1')).rows[0];
  assert.equal(logged.payload.afal_kg, '2.5');
  assert.equal(logged.payload.lines.length, 3);
  assert.match(await h.text('#wf-documents'), /Bahan campuran/);
  assert.match(await h.text('#wf-documents'), /2,5 kg/);
  await h.click('[data-wf-detail="' + logged.id + '"]');
  await page.waitForFunction(() => document.getElementById('wf-detail-content').textContent.includes('Afal timbang: 2,5 kg'));
  assert.match(await h.text('#wf-detail-content'), /Timbang manual/);
  assert.equal(await page.$('#wf-edit'), null, 'logs are corrected from their source, not here');
  await h.click('#wf-close');
  await h.set('#wf-filter-month', day.slice(0, 7));
  assert.equal(await page.$eval('#wf-filter-start', e => e.value), day.slice(0, 7) + '-01');
  await h.click('#wf-filter-reset');
  await total('27 transaksi');

  assert.ok((await h.read('production/workflow/stock')).every(s => s.balance === null), 'unknown stock is never shown as zero');
  assert.deepEqual(await h.read('production/report?view=shift&day=' + day), reportBefore);
  for (const width of WIDTHS) {
    await h.resize(width);
    await h.openInventory();
    for (const name of ['receipt', 'production', 'shipment', 'material', 'product', 'recap']) {
      await h.tab(name);
      await h.noOverflow(width + '/' + name);
    }
  }
  assert.deepEqual(h.writes.documentWrites(), [], 'no document create/revise request from the dashboard');
  assert.deepEqual(h.writes.statusChanges(), []);
  assert.deepEqual(h.notFound, []);
  assert.deepEqual(h.errors, []);
  console.log(JSON.stringify({passed: true, recapAllPages: true, filters: true, manualAfalShown: true, customerOptionalShown: true, readOnly: true, reportUnchanged: true, widths: WIDTHS, errors: h.errors}));
} catch (error) {
  await h.diagnose();
  throw error;
} finally {
  await h.close();
}

import assert from 'node:assert/strict';
import {start, BASE, WIDTHS} from './inventory-browser-support.mjs';

const day = process.env.TEST_DAY;
const h = await start();
const {page} = h;
const feedback = text => page.waitForFunction(t => document.getElementById('wf-opening-feedback').textContent.includes(t), {}, text);
async function openOpening(id) {
  await h.click('[data-wf-opening="' + id + '"]');
  await page.waitForSelector('#wf-opening-dialog[open]');
}
try {
  await page.setViewport({width: 1440, height: 1000});
  await page.goto(BASE + '/shelly/', {waitUntil: 'networkidle0'});
  await h.login('admin');
  await h.assertReadOnlyPage();
  const reportBefore = await h.read('production/report?view=shift&day=' + day);
  const entriesBefore = (await h.read('production/history')).total;

  // Dated opening balances stay an admin job: the confirmation can be declined, then accepted.
  await h.tab('product');
  await openOpening(1);
  await h.set('#wf-opening-day', day); await h.set('#wf-opening-quantity', '0'); await h.set('#wf-opening-reason', 'Stok fisik barang jadi');
  h.flags.dismissNext = true; await h.click('#wf-opening-save');
  assert.equal((await h.read('production/workflow/stock'))[0].opening_quantity, null, 'declining the confirmation saves nothing');
  await h.click('#wf-opening-save'); await feedback('tersimpan');
  assert.match(await h.text('#wf-opening-history'), /0 kg/);
  await h.click('#wf-opening-close');
  await h.tab('material');
  await openOpening(2);
  assert.match(await h.text('#wf-opening-current'), /100 kg/);
  await h.click('#wf-opening-close');

  // A Telegram production report already linked to a stock document: readable, auditable, never re-entered here.
  await h.tab('production');
  const linked = (await h.read('production/workflow/documents?kind=production')).rows[0];
  assert.equal(linked.linked_entry_id, 2);
  assert.equal(linked.payload.source_snapshot.reported_by, 'telegram:123 (Reporter)');
  assert.deepEqual(linked.payload.lines.map(l => l.role), ['output']);
  assert.equal(linked.payload.afal_kg, null);
  await h.click('[data-wf-detail="' + linked.id + '"]');
  await page.waitForFunction(() => document.getElementById('wf-detail-content').textContent.includes('Sumber Produksi #2'));
  assert.match(await h.text('#wf-detail-content'), /tidak menambah kg kedua/);
  await page.waitForFunction(() => document.getElementById('wf-audit').textContent.includes('Sumber Produksi #2'));
  assert.equal(await page.$eval('#wf-post', e => e.disabled), true);
  assert.equal(await page.$('#wf-edit'), null);
  await h.click('#wf-cancel');
  await page.waitForFunction(() => document.getElementById('wf-detail-content').textContent.includes('Tautan stok dilepas; laporan asal tetap tersimpan.'));
  await h.click('#wf-close');
  assert.equal((await h.read('production/workflow/documents/' + linked.id)).status, 'cancelled');
  assert.equal((await h.read('production/history')).total, entriesBefore, 'cancelling a stock link never removes the Production report');
  assert.deepEqual(await h.read('production/report?view=shift&day=' + day), reportBefore, 'energy and kg are counted once');

  for (const width of WIDTHS) {
    await h.resize(width);
    await h.openInventory();
    await h.tab('production');
    assert.equal(await page.$$eval('[data-source-entry],#wf-sources-panel,#wf-source-open', es => es.length), 0);
    await h.noOverflow(width + '/production');
    await h.tab('material');
    await openOpening(2);
    assert.match(await h.text('#wf-opening-current'), /100 kg/);
    await h.noOverflow(width + '/opening');
    await h.click('#wf-opening-close');
  }

  await page.setViewport({width: 1440, height: 1000});
  await h.click('#logout'); await page.waitForSelector('#login-screen:not([hidden])');
  await h.login('viewer');
  await h.assertReadOnlyPage();
  await h.tab('material');
  await openOpening(2);
  assert.equal(await page.$eval('#wf-opening-form', e => e.hidden), true);
  assert.match(await h.text('#wf-opening-history'), /100 kg/);
  await h.click('#wf-opening-close');
  await h.tab('production');
  await h.click('[data-wf-detail="' + linked.id + '"]');
  await page.waitForSelector('#wf-detail[open]');
  assert.equal(await page.$eval('#wf-actions', e => e.hidden), true);
  await h.click('#wf-close');

  assert.deepEqual(h.writes.documentWrites(), [], 'no document create/revise request from the dashboard');
  assert.equal(h.writes.statusChanges().length, 1);
  assert.deepEqual(h.notFound, []);
  assert.deepEqual(h.errors, []);
  console.log(JSON.stringify({passed: true, openingAdmin: true, openingReadOnlyForViewer: true, sourceLinkedDocumentReadable: true,
    cancelKeepsProductionReport: true, energyOnce: true, viewer: true, documentWrites: 0, widths: WIDTHS, errors: h.errors}));
} catch (error) {
  await h.diagnose();
  throw error;
} finally {
  await h.close();
}

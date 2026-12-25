import assert from 'node:assert/strict';
import {start, BASE, MOVE_KINDS} from './inventory-browser-support.mjs';

const h = await start();
const {page} = h;
const visibleNav = () => page.$$eval('.sidebar [data-page]', es => es.filter(e => e.checkVisibility()).map(e => e.dataset.page));
const visibleTabs = () => page.$$eval('[data-wf-tab]', es => es.filter(e => e.checkVisibility()).map(e => e.dataset.wfTab));
const goodsCount = () => page.$$eval('#wf-catalog-list tbody th', es => es.length);
try {
  await page.setViewport({width: 1440, height: 900});
  await page.goto(BASE + '/shelly/', {waitUntil: 'networkidle0'});
  await h.login('inventory-control');
  assert.equal(await h.text('#profile-role'), 'Inventory Control');
  assert.deepEqual(await visibleNav(), ['production', 'inventory']);
  assert.equal(await page.evaluate(() => state.page), 'inventory');
  // Lands on the stock list, not on shortcut cards; same read-only view as a viewer.
  await h.assertReadOnlyPage();
  assert.equal(await page.$eval('[data-wf-tab="stock"]', e => e.getAttribute('aria-pressed')), 'true');
  assert.ok(await goodsCount() > 0, 'goods with their stock are listed on landing');
  assert.match(await h.text('#wf-catalog-list'), /\d kg/);
  assert.deepEqual(await visibleTabs(), ['stock', 'moves']);
  assert.equal(await page.$eval('#wf-article-create', e => e.hidden), true, 'master barang stays admin-only');
  await h.moves('adjustment');
  await page.waitForFunction(() => document.getElementById('wf-applied').textContent.includes('Penyesuaian Stok'));
  assert.match(await h.text('#wf-documents'), /Penyesuaian Stok/);
  // Detail and audit are readable; the role gets no cancel/post/edit.
  await h.click('[data-wf-detail]');
  await page.waitForSelector('#wf-detail[open]');
  await page.waitForFunction(() => document.getElementById('wf-audit').textContent.includes('Versi'));
  assert.equal(await page.$eval('#wf-actions', e => e.hidden), true);
  assert.equal(await page.$('#wf-edit'), null);
  await h.click('#wf-close');
  await h.tab('stock');
  await h.click('[data-wf-stock]');
  await page.waitForFunction(() => document.getElementById('wf-movements').textContent.length > 0 && !document.getElementById('wf-movements').textContent.includes('Memuat'));
  await h.click('[data-page="production"]');
  await page.waitForFunction(() => state.page === 'production' && !state.busy);
  assert.equal(await page.$eval('[data-section-target="production:entry"]', e => e.checkVisibility()), true, 'production input is unchanged');
  assert.equal(await page.$eval('[data-section-target="production:manage"]', e => e.hidden), true);
  assert.equal(await page.$$eval('[data-production-admin]', es => es.every(e => e.hidden || !e.checkVisibility())), true);
  await h.noOverflow('1440/production');
  for (const width of [375, 1440]) {
    await h.resize(width, 812);
    assert.deepEqual(await visibleNav(), ['production', 'inventory']);
    const targets = await page.$$eval('.sidebar [data-page]', es => es.filter(e => e.checkVisibility()).map(e => {const r = e.getBoundingClientRect(); return {page: e.dataset.page, width: r.width, height: r.height};}));
    assert.ok(targets.every(t => t.width >= 44 && t.height >= 44), JSON.stringify(targets));
    await h.openInventory();
    await h.assertReadOnlyPage();
    await h.tab('stock'); await h.noOverflow(width + '/stock');
    for (const kind of MOVE_KINDS) {await h.moves(kind); await h.noOverflow(width + '/' + kind);}
    const tabs = await page.$$eval('.workflow-tabs .section-button', es => es.filter(e => e.checkVisibility()).map(e => e.getBoundingClientRect().height));
    assert.ok(tabs.every(height => height >= 44), JSON.stringify({width, tabs}));
  }
  assert.deepEqual(h.writes.documentWrites(), [], 'no document create/revise request from the dashboard');
  assert.deepEqual(h.writes.statusChanges(), [], 'the inventory role never cancels or posts here');
  assert.deepEqual(h.notFound, []);
  assert.deepEqual(h.errors, []);
  console.log(JSON.stringify({passed: true, role: 'inventory', landing: 'stock-list', writeControls: 0, widths: [375, 1440], errors: h.errors}));
} catch (error) {
  await h.diagnose();
  throw error;
} finally {
  await h.close();
}

import puppeteer from '/Users/nugroho/.pi/agent/skills/browser-tools/node_modules/puppeteer-core/lib/puppeteer/puppeteer-core.js';
import fs from 'node:fs';
import assert from 'node:assert/strict';
const root = new URL('../', import.meta.url).pathname;
const base = process.env.TEST_URL || 'http://localhost:8093';
const local = base === 'http://localhost:8093';
const env = Object.fromEntries(fs.readFileSync(root + '.env', 'utf8').trim().split('\n').map(l => { const i = l.indexOf('='); return [l.slice(0, i), l.slice(i + 1)]; }));
const browser = await puppeteer.connect({ browserURL: 'http://127.0.0.1:9223' });
const context = await browser.createBrowserContext();
const page = await context.newPage();
const errors = [], checks = [];
const mutations = [];
page.on('pageerror', e => errors.push(e.message));
page.on('request', r => { if (!['GET', 'HEAD'].includes(r.method()) && !/\/api\/(login|logout)$/.test(new URL(r.url()).pathname)) mutations.push(new URL(r.url()).pathname); });
const wait = ms => new Promise(r => setTimeout(r, ms));
async function navigate(name, touch = true) {
  // Switching CDP mobile emulation reloads the page; wait for /me to restore the session.
  await page.waitForSelector('#app-screen:not([hidden])', { visible: true });
  if (touch) await page.tap(`[data-page="${name}"]`); else await page.click(`[data-page="${name}"]`);
  await page.waitForFunction(n => !document.getElementById('page-' + n).hidden, {}, name);
  await wait(250);
}
async function reachable(selector) {
  return page.$eval(selector, e => {
    const r = e.getBoundingClientRect();
    const target = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
    return { width: r.width, height: r.height, top: r.top, bottom: r.bottom, visible: r.top >= 0 && r.bottom <= innerHeight, hit: e === target || e.contains(target) };
  });
}
try {
  await page.setViewport({ width: 375, height: 812, isMobile: true, hasTouch: true, deviceScaleFactor: 1 });
  await page.goto(base + '/shelly/', { waitUntil: 'networkidle0' });
  await page.waitForSelector('#login-screen:not([hidden])');
  const inputFont = await page.$eval('#username', e => parseFloat(getComputedStyle(e).fontSize));
  assert.ok(inputFont >= 16, 'Phone login field must use at least 16px');
  await page.type('#username', 'admin'); await page.type('#password', env.ADMIN_PASSWORD);
  await page.tap('#login-form button'); await page.waitForSelector('#app-screen:not([hidden])');
  await page.waitForFunction(() => document.getElementById('power-value').textContent !== '—');
  for (const width of [320, 360, 375, 390, 430]) {
    await page.setViewport({ width, height: 812, isMobile: true, hasTouch: true, deviceScaleFactor: 1 });
    for (const name of ['overview', 'history', 'alerts', 'settings']) {
      await navigate(name);
      if (name === 'settings') await page.waitForFunction(() => !document.getElementById('save-settings').disabled);
      const result = await page.evaluate(({ width, name }) => {
        const visible = e => e.getBoundingClientRect().width && e.getBoundingClientRect().height;
        const controls = [...document.querySelectorAll('.sidebar button,.heading-actions button,#page-' + name + ' button,#page-' + name + ' a,#page-' + name + ' label.check-label')].filter(visible);
        const short = controls.filter(e => e.getBoundingClientRect().height < 44).map(e => e.id || e.textContent.trim());
        const fields = [...document.querySelectorAll('#page-' + name + ' input:not([type=checkbox]),#page-' + name + ' select')].filter(visible);
        const smallFonts = fields.filter(e => parseFloat(getComputedStyle(e).fontSize) < 16).map(e => e.id);
        return { width, name, docWidth: document.documentElement.scrollWidth, scrollY, focus: document.activeElement.id, short, smallFonts };
      }, { width, name });
      assert.ok(result.docWidth <= width, JSON.stringify(result));
      assert.equal(result.scrollY, 0, 'Navigation must reset scroll');
      assert.equal(result.focus, 'page-title', 'Navigation must focus heading');
      assert.deepEqual(result.short, [], 'All phone action touch targets >=44px');
      assert.deepEqual(result.smallFonts, [], 'Phone fields >=16px');
      await page.evaluate(() => window.scrollTo(0, document.documentElement.scrollHeight));
      assert.ok((await reachable('[data-page="overview"]')).hit, 'Bottom nav remains reachable after scrolling');
      if (name === 'settings') {
        // Save must not overlay the independent password form at the bottom.
        const save = await reachable('#save-settings');
        const passwordTop = await page.$eval('.password-panel', e => e.getBoundingClientRect().top);
        assert.ok(save.bottom <= passwordTop, `Sticky save must not overlap password form: ${JSON.stringify({save, passwordTop})}`);
        await page.$eval('#telegram_chat_id', e => e.scrollIntoView({ block: 'center' }));
        const sticky = await reachable('#save-settings');
        assert.ok(sticky.visible && sticky.hit, 'Save action reachable while editing Telegram');
        await page.tap('#telegram_chat_id');
        assert.equal(await page.evaluate(() => document.activeElement.id), 'telegram_chat_id');
        const field = await reachable('#telegram_chat_id');
        assert.ok(field.hit, 'Telegram field not covered by save bar or nav');
      }
      checks.push(result);
    }
  }
  await page.setViewport({ width: 375, height: 812, isMobile: true, hasTouch: true, deviceScaleFactor: 1 });
  await navigate('overview');
  await page.$eval('[data-go="settings"]', e => e.scrollIntoView({ block: 'center' }));
  await page.tap('[data-go="settings"]');
  await wait(400);
  assert.equal(await page.evaluate(() => scrollY), 0, 'In-page settings link resets scroll');
  assert.equal(await page.evaluate(() => document.activeElement.id), 'page-title');
  // Simulate a short visible viewport (keyboard space); actual iOS keyboard is not emulated.
  await page.setViewport({ width: 375, height: 420, isMobile: true, hasTouch: true, deviceScaleFactor: 1 });
  const tariffInput = await page.$eval('#tariff_mode', e => e.value === 'tou' ? '#tariff_lwbp' : '#tariff');
  await page.$eval(tariffInput, e => e.scrollIntoView({ block: 'center' }));
  await page.tap(tariffInput);
  assert.ok((await reachable(tariffInput)).hit, 'Field reachable at reduced viewport height');
  assert.ok((await reachable('#save-settings')).hit, 'Save reachable at reduced viewport height');
  await page.setViewport({ width: 375, height: 812, isMobile: true, hasTouch: true, deviceScaleFactor: 1 });
  if (local) {
    // Regression states only on the isolated collector-disabled local database.
    await page.$eval('#tariff', e => { e.value = '1550.25'; e.dispatchEvent(new Event('input', { bubbles: true })); });
    assert.match(await page.$eval('#settings-feedback', e => e.textContent), /belum disimpan/);
    await page.$eval('#voltage_min', e => { e.value = '250'; });
    await page.$eval('#voltage_max', e => { e.value = '200'; });
    await page.$eval('#telegram_chat_id', e => e.scrollIntoView({ block: 'center' }));
    await page.tap('#save-settings');
    await page.waitForFunction(() => document.getElementById('settings-feedback').textContent.includes('minimum'));
    await page.$eval('#voltage_min', e => { e.value = ''; });
    await page.$eval('#voltage_max', e => { e.value = ''; });
    await page.tap('#save-settings');
    await page.waitForFunction(() => document.getElementById('settings-feedback').textContent.includes('berhasil'));
    await page.waitForFunction(() => !document.getElementById('save-settings').disabled);
    const nav = await reachable('[data-page="overview"]');
    assert.ok(nav.hit, 'Success toast does not obstruct bottom navigation');
    await navigate('overview');
    await page.evaluate(() => {
      // Browser-only fixture: do not insert fake events or readings into any API.
      renderDashboard({ ...state.dashboard, active_alerts: 120 });
      document.getElementById('today-value').textContent = '1.234.567,89';
      document.getElementById('month-value').textContent = '9.876.543,21';
      document.getElementById('cost-value').textContent = 'Rp 12.345.678.901';
    });
    assert.equal(await page.$eval('#nav-alert-count', e => e.textContent), '99+');
    assert.notEqual(await page.$eval('#nav-alert-count', e => getComputedStyle(e).display), 'none');
    assert.match(await page.$eval('[data-page="alerts"]', e => e.getAttribute('aria-label')), /120/);
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= 375), 'Large values do not widen phone page');
  }
  // Test horizontal touch scrolling without triggering any backend mutations.
  await navigate('overview');
  await page.$eval('.phases-panel .table-scroll', e => e.scrollIntoView({ block: 'center' }));
  const region = await page.$eval('.phases-panel .table-scroll', e => { const r = e.getBoundingClientRect(); return { x: r.x, y: r.y }; });
  const cdp = await page.createCDPSession(); const y = Math.min(600, Math.max(100, region.y + 60));
  await cdp.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ x: 320, y }] });
  for (let x = 295; x >= 70; x -= 25) { await cdp.send('Input.dispatchTouchEvent', { type: 'touchMove', touchPoints: [{ x, y }] }); await wait(20); }
  await cdp.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] }); await wait(200);
  assert.ok(await page.$eval('.phases-panel .table-scroll', e => e.scrollLeft > 0), 'Phase table scrolls with touch');
  await navigate('overview');
  await page.tap('#toggle-data');
  assert.equal(await page.$eval('#chart-data', e => e.hidden), false);
  await page.tap('#toggle-data');
  // Capture current UI after transient toasts disappear. No passwords are captured.
  await page.waitForFunction(() => document.getElementById('toast').hidden);
  await page.$eval('.phases-panel .table-scroll', e => { e.scrollLeft = 0; });
  for (const name of ['overview', 'settings']) {
    await navigate(name);
    await page.screenshot({ path: `${root}private/mobile-${local ? 'local' : 'live'}-${name}.png`, fullPage: true });
    await page.screenshot({ path: `${root}private/mobile-${local ? 'local' : 'live'}-${name}-viewport.png` });
    if (name === 'settings') {
      await page.$eval('#telegram_chat_id', e => e.scrollIntoView({ block: 'center' }));
      await page.screenshot({ path: `${root}private/mobile-${local ? 'local' : 'live'}-sticky.png` });
    }
  }
  for (const width of [768, 1024, 1440]) {
    await page.setViewport({ width, height: 1000, isMobile: false, hasTouch: false, deviceScaleFactor: 1 });
    for (const name of ['overview', 'history', 'alerts', 'settings']) {
      await navigate(name, false);
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), `Desktop overflow: ${width}/${name}`);
    }
  }
  await page.setViewport({ width: 375, height: 812, isMobile: true, hasTouch: true, deviceScaleFactor: 1 });
  await navigate('overview'); await page.evaluate(() => window.scrollTo(0, 0));
  await page.tap('#logout'); await page.waitForSelector('#login-screen:not([hidden])');
  await page.type('#username', 'viewer'); await page.type('#password', env.VIEWER_PASSWORD);
  await page.tap('#login-form button'); await page.waitForSelector('#app-screen:not([hidden])');
  await navigate('settings');
  assert.equal(await page.$eval('#settings-form', e => e.hidden), true, 'Viewer never sees system save bar');
  assert.equal(await page.$eval('#password-form', e => e.getBoundingClientRect().width > 0), true);
  await page.evaluate(() => window.scrollTo(0, 0)); await page.tap('#logout');
  assert.deepEqual(errors, []);
  if (!local) assert.deepEqual(mutations, [], 'Production settings must not be mutated');
  console.log(JSON.stringify({ base, passed: true, mobilePages: checks.length, desktopPages: 12, errors, mutations, checks }, null, 2));
} catch (error) {
  console.error(JSON.stringify(await page.evaluate(() => ({ width: innerWidth, height: innerHeight, scrollY, loginVisible: !document.getElementById('login-screen').hidden, nav: [...document.querySelectorAll('[data-page]')].map(e => { const r = e.getBoundingClientRect(); return { page: e.dataset.page, x: r.x, y: r.y, w: r.width, h: r.height }; }) })), null, 2));
  await page.screenshot({ path: root + 'private/mobile-regression-failure.png' });
  throw error;
} finally {
  await context.close(); await browser.disconnect();
}

// Akses Reimburse checks, run as part of tests/workspace-browser.mjs against the same disposable server.
import assert from 'node:assert/strict';

const STAFF = 'petugas-lapangan', STAFF_PASSWORD = 'isolated-petugas-password';
const WIDTHS = [320, 390, 430, 768, 1280];
const pause = ms => new Promise(resolve => setTimeout(resolve, ms));

/** A second person in their own cookie jar; the Reimburse app itself is a local stub. */
async function openStaffPage(browser, base, errors) {
  const context = await browser.createBrowserContext(), page = await context.newPage();
  page.on('pageerror', e => errors.push(e.message));
  await page.setRequestInterception(true);
  page.on('request', request => {
    const url = new URL(request.url());
    if (url.origin !== base) return request.abort();
    if (url.pathname === '/shelly/reimburse/') return request.respond({status: 200, contentType: 'text/html', body: '<h1>Reimburse stub</h1>'});
    request.continue();
  });
  return {context, page};
}

async function signIn(page, base, username, password) {
  await page.goto(base + '/shelly/', {waitUntil: 'networkidle0'});
  await page.type('#username', username); await page.type('#password', password);
  await page.click('#login-form button');
}

async function signOut(page, base) {
  await page.goto(base + '/shelly/reimburse/');
  await page.evaluate(async () => {
    const {csrf} = await (await fetch('/shelly/api/me')).json();
    await fetch('/shelly/api/logout', {method: 'POST', headers: {'Content-Type': 'application/json', 'X-CSRF-Token': csrf}, body: '{}'});
  });
}

/** Every visible menu item stays on screen with its full label. */
async function assertMenuReadable(page, label) {
  const items = await page.$$eval('.sidebar .nav-item', elements => elements.filter(e => e.checkVisibility()).map(e => {
    const box = e.getBoundingClientRect(), text = e.querySelector('.nav-text'), inner = text.getBoundingClientRect();
    return {text: text.textContent, width: Math.round(box.width), height: Math.round(box.height),
      fits: box.left >= 0 && box.right <= innerWidth && box.top >= 0 && box.bottom <= innerHeight
        && inner.left >= box.left - .5 && inner.right <= box.right + .5 && inner.bottom <= box.bottom + .5
        && text.scrollWidth <= text.clientWidth + 1};
  }));
  assert.ok(items.some(item => item.text === 'Reimburse'), `${label}: ${JSON.stringify(items)}`);
  assert.deepEqual(items.filter(item => !item.fits || item.height < 44 || item.width < 44), [], `${label} menu`);
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth), false, `${label} overflow`);
  return items.map(item => item.text);
}

async function assertPanelFits(page, label) {
  const problems = await page.evaluate(() => {
    const panel = document.getElementById('reimburse-access-panel');
    const region = panel.querySelector('.admin-list-scroll');
    const targets = [...panel.querySelectorAll('summary, button, label.check-label, input:not([type=checkbox]), select')]
      .filter(e => e.checkVisibility());
    return {
      sideways: region.scrollWidth > region.clientWidth + 1 || document.documentElement.scrollWidth > innerWidth,
      small: targets.filter(e => e.getBoundingClientRect().height < 44).map(e => e.id || e.textContent.trim()),
    };
  });
  assert.deepEqual(problems, {sideways: false, small: []}, label);
}

export async function reimburseChecks({browser, base, page, errors, click, navigate, section, login}) {
  const feedback = text => page.waitForFunction(t => document.getElementById('reimburse-feedback').textContent.includes(t), {}, text);
  const access = name => `[data-account-access="${name}"]`;
  const toggle = async (name, word) => { await click(`label:has(${access(name)})`); await feedback(`${name} ${word}`); };
  const openPanel = async () => {
    await navigate('settings'); await section('settings', 'account');
    await page.waitForSelector(access('viewer'));
  };
  const passwordTargets = () => page.$$eval('#password-target option', options => options.map(o => o.value));
  const resize = async width => {
    await page.setViewport({width, height: width < 768 ? 844 : 800, isMobile: width < 768, hasTouch: width < 768});
    await page.waitForSelector('#app-screen:not([hidden])');
  };

  await click('#logout'); await page.waitForSelector('#login-screen:not([hidden])');
  await page.setViewport({width: 1280, height: 800, isMobile: false, hasTouch: false}); await login('admin');
  assert.equal(await page.$eval('#nav-reimburse', e => e.checkVisibility() && e.getAttribute('href') === '/shelly/reimburse/' && !e.dataset.page), true);
  await openPanel();
  assert.match(await page.$eval('#reimburse-accounts', e => e.textContent), /Selalu bisa/);
  assert.equal(await page.$eval(access('viewer'), e => e.checked), false);

  // Create: a wrong admin password is reported, the right one adds the account.
  await click('#reimburse-editor > summary');
  await page.type('#reimburse-username', STAFF); await page.type('#reimburse-password', STAFF_PASSWORD);
  await page.type('#reimburse-admin-password', 'salah-sekali-password');
  await click('#reimburse-save'); await feedback('Kata sandi saat ini salah');
  assert.equal(await page.$eval('#reimburse-feedback', e => e.classList.contains('form-error')), true);
  await page.$eval('#reimburse-admin-password', e => { e.value = ''; });
  await page.type('#reimburse-admin-password', 'isolated-admin-password');
  await click('#reimburse-save'); await feedback('dibuat');
  await page.waitForSelector(access(STAFF));
  assert.equal(await page.$eval('#reimburse-editor', e => e.open), false);
  assert.equal(await page.$eval('#reimburse-password', e => e.value), '');
  assert.ok((await passwordTargets()).includes(STAFF));
  await toggle('viewer', 'diberikan'); await toggle('inventory-control', 'diberikan');

  for (const width of WIDTHS) {
    await resize(width);
    await navigate('overview'); await page.evaluate(() => window.scrollTo(0, 0));
    await assertMenuReadable(page, `admin ${width}`);
    if ([390, 1280].includes(width)) await page.screenshot({path: `private/reimburse-menu-${width}.png`});
    await openPanel();
    await assertPanelFits(page, `panel ${width}`);
    await assertMenuReadable(page, `admin settings ${width}`);
    if ([390, 1280].includes(width)) {
      // Element screenshots also capture the off-screen skip link; hide it for the picture only.
      await page.$eval('.skip-link', e => { e.style.visibility = 'hidden'; });
      await (await page.$('#reimburse-access-panel')).screenshot({path: `private/reimburse-panel-${width}.png`});
    }
  }

  // The extra menu item must not push Keluar out of reach on a short desktop window.
  await page.setViewport({width: 1280, height: 600, isMobile: false, hasTouch: false});
  await navigate('overview');
  assert.equal(await page.$eval('#logout', e => {
    e.scrollIntoView({block: 'nearest'});
    const box = e.getBoundingClientRect();
    return box.top >= 0 && box.bottom <= innerHeight + 1 && e.contains(document.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2));
  }), true, 'Keluar reachable at 1280x600');
  await page.setViewport({width: 1280, height: 800, isMobile: false, hasTouch: false});
  await openPanel();

  // A Reimburse-only login goes straight to Reimburse; a revoked one stays on the login screen.
  const staff = await openStaffPage(browser, base, errors);
  try {
    const stubUrl = base + '/shelly/reimburse/';
    await signIn(staff.page, base, STAFF, STAFF_PASSWORD);
    await staff.page.waitForFunction(url => location.href === url, {}, stubUrl);
    await staff.page.goto(base + '/shelly/'); await staff.page.waitForFunction(url => location.href === url, {}, stubUrl);
    await toggle(STAFF, 'dicabut');
    await staff.page.goto(base + '/shelly/', {waitUntil: 'networkidle0'}); await pause(500);
    assert.equal(staff.page.url(), base + '/shelly/', 'revoked account must not be redirected');
    assert.match(await staff.page.$eval('#login-error', e => e.textContent), /dicabut/);
    assert.equal(await staff.page.$eval('#app-screen', e => e.hidden), true);
    await signIn(staff.page, base, STAFF, STAFF_PASSWORD);
    await staff.page.waitForFunction(() => document.getElementById('login-error').textContent.includes('dicabut'));
    assert.equal(staff.page.url(), base + '/shelly/');

    // Delete asks for the admin password inside a confirmation dialog.
    await click(`[data-account-delete="${STAFF}"]`);
    await page.waitForSelector('#reimburse-delete-dialog[open]');
    await page.screenshot({path: 'private/reimburse-delete-1280.png'});
    await page.type('#reimburse-delete-password', 'salah-sekali-password'); await click('#reimburse-delete-submit');
    await page.waitForFunction(() => document.getElementById('reimburse-delete-feedback').textContent.includes('salah'));
    await click('#reimburse-delete-close');
    await click(`[data-account-delete="${STAFF}"]`);
    assert.equal(await page.$eval('#reimburse-delete-password', e => e.value), '');
    await page.type('#reimburse-delete-password', 'isolated-admin-password'); await click('#reimburse-delete-submit');
    await feedback('dihapus');
    assert.equal(await page.$(access(STAFF)), null);
    assert.ok(!(await passwordTargets()).includes(STAFF));

    // Existing accounts with access keep their own workspace and get the link.
    for (const [username, menu] of [['viewer', 7], ['inventory-control', 3]]) {
      await staff.page.setViewport({width: 390, height: 844, isMobile: true, hasTouch: true});
      await signIn(staff.page, base, username, `isolated-${username}-password`);
      await staff.page.waitForSelector('#nav-reimburse:not([hidden])');
      for (const width of [320, 390, 430]) {
        await staff.page.setViewport({width, height: 844, isMobile: true, hasTouch: true});
        await staff.page.waitForSelector('#nav-reimburse:not([hidden])');
        const items = await assertMenuReadable(staff.page, `${username} ${width}`);
        assert.equal(items.length, menu, `${username}: ${items}`);
      }
      if (username === 'inventory-control') await staff.page.screenshot({path: 'private/reimburse-menu-inventory-390.png'});
      await signOut(staff.page, base);
    }
    await toggle('viewer', 'dicabut');
    await signIn(staff.page, base, 'viewer', 'isolated-viewer-password');
    await staff.page.waitForSelector('#app-screen:not([hidden])');
    assert.equal(await staff.page.$eval('#nav-reimburse', e => e.checkVisibility()), false);
    assert.equal(await staff.page.$eval('#reimburse-access-panel', e => e.checkVisibility()), false);
  } finally {
    await staff.context.close();
  }
}

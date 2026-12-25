// Akses Reimburse checks, run as part of tests/workspace-browser.mjs against the same disposable server.
import assert from 'node:assert/strict';

const STAFF = 'petugas-lapangan', STAFF_PASSWORD = 'isolated-petugas-password';
const WIDTHS = [320, 390, 430, 768, 1280];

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

const LINK = 'a[href="/shelly/reimburse/"]';

/** Calls the API from the (stub) Reimburse page: same origin, with the browser's own cookies. */
const callApi = (page, path, options) => page.evaluate(async (p, o) => {
  const response = await fetch('/shelly/api/' + p, o);
  return {status: response.status, body: await response.json()};
}, path, options);
const post = (body, csrf) => ({method: 'POST', body: JSON.stringify(body),
  headers: {'Content-Type': 'application/json', ...(csrf && {'X-CSRF-Token': csrf})}});
const reimburseLogin = (page, username, password) => callApi(page, 'reimburse/login', post({username, password}));
const status = async (page, path) => (await callApi(page, path)).status;

/** The dashboard and Reimburse sessions live side by side; logging out of one keeps the other. */
async function assertSeparateDoors(page, base, username) {
  const password = `isolated-${username}-password`;
  await page.goto(base + '/shelly/reimburse/');
  assert.equal(await status(page, 'reimburse/me'), 401, `${username}: dashboard login must not open Reimburse`);
  const first = await reimburseLogin(page, username, password);
  assert.equal(first.status, 200, username);
  assert.equal((await callApi(page, 'reimburse/logout', post({}, first.body.csrf))).status, 200);
  assert.equal(await status(page, 'reimburse/me'), 401);
  assert.equal(await status(page, 'me'), 200, `${username}: dashboard stays signed in`);

  const second = await reimburseLogin(page, username, password);
  const {body: dashboard} = await callApi(page, 'me');
  assert.equal((await callApi(page, 'logout', post({}, dashboard.csrf))).status, 200);
  assert.equal(await status(page, 'me'), 401);
  assert.equal(await status(page, 'reimburse/me'), 200, `${username}: Reimburse stays signed in`);
  assert.equal((await callApi(page, 'reimburse/logout', post({}, second.body.csrf))).status, 200);
}

async function assertPanelFits(page, label) {
  const problems = await page.evaluate(() => {
    const panel = document.getElementById('reimburse-access-panel');
    const region = panel.querySelector('.admin-list-scroll');
    const targets = [...panel.querySelectorAll('summary, a.button, button, label.check-label, input:not([type=checkbox]), select')]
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
  assert.equal(await page.$(`.sidebar ${LINK}`), null, 'Reimburse is not a dashboard menu item');
  await openPanel();
  assert.equal(await page.$eval(`#reimburse-access-panel ${LINK}`, e => e.checkVisibility() && e.textContent), 'Buka Reimburse');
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
    await openPanel();
    await assertPanelFits(page, `panel ${width}`);
    if ([390, 1280].includes(width)) {
      // Element screenshots also capture the off-screen skip link; hide it for the picture only.
      await page.$eval('.skip-link', e => { e.style.visibility = 'hidden'; });
      await (await page.$('#reimburse-access-panel')).screenshot({path: `private/reimburse-panel-${width}.png`});
    }
  }
  await page.setViewport({width: 1280, height: 800, isMobile: false, hasTouch: false});
  await openPanel();

  // A Reimburse-only account has no dashboard; it signs in at Reimburse's own door.
  const staff = await openStaffPage(browser, base, errors);
  try {
    await signIn(staff.page, base, STAFF, STAFF_PASSWORD);
    await staff.page.waitForFunction(() => document.getElementById('login-error').textContent.includes('salah'));
    assert.equal(staff.page.url(), base + '/shelly/');
    assert.equal(await staff.page.$eval('#app-screen', e => e.hidden), true);
    await staff.page.goto(base + '/shelly/reimburse/');
    const own = await reimburseLogin(staff.page, STAFF, STAFF_PASSWORD);
    assert.equal(own.status, 200);
    assert.equal(await status(staff.page, 'reimburse/me'), 200);
    assert.equal(await status(staff.page, 'me'), 401);

    // Revoking applies to the open session, which can still log out.
    await toggle(STAFF, 'dicabut');
    assert.equal(await status(staff.page, 'reimburse/me'), 403);
    const refused = await reimburseLogin(staff.page, STAFF, STAFF_PASSWORD);
    assert.deepEqual(refused, {status: 403, body: {detail: 'Akun ini belum diberi akses Reimburse.'}});
    assert.equal((await callApi(staff.page, 'reimburse/logout', post({}, own.body.csrf))).status, 200);
    assert.equal(await status(staff.page, 'reimburse/me'), 401);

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

    // Existing accounts keep their own workspace, without a menu item or the admin panel.
    for (const username of ['viewer', 'inventory-control']) {
      await signIn(staff.page, base, username, `isolated-${username}-password`);
      await staff.page.waitForSelector('#app-screen:not([hidden])');
      assert.equal(await staff.page.$(`.sidebar ${LINK}`), null);
      assert.equal(await staff.page.$eval('#reimburse-access-panel', e => e.checkVisibility()), false);
      await assertSeparateDoors(staff.page, base, username);
    }
    await toggle('viewer', 'dicabut');
    assert.equal((await reimburseLogin(staff.page, 'viewer', 'isolated-viewer-password')).status, 403);
  } finally {
    await staff.context.close();
  }
}

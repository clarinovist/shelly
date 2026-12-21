import puppeteer from '/Users/nugroho/.pi/agent/skills/browser-tools/node_modules/puppeteer-core/lib/puppeteer/puppeteer-core.js';
import fs from 'node:fs';
import assert from 'node:assert/strict';
const root = new URL('../', import.meta.url).pathname;
const phase = process.env.DISCOVERY_PHASE;
assert.ok(['before', 'after'].includes(phase));
const base = 'http://localhost:8095';
const browser = await puppeteer.connect({browserURL:'http://127.0.0.1:9223'});
const context = await browser.createBrowserContext(), page = await context.newPage();
const errors = [], mutations = [], metrics = [];
page.on('pageerror', e => errors.push(e.message));
page.on('dialog', d => d.dismiss());
await page.setRequestInterception(true);
page.on('request', request => {
  const url = new URL(request.url());
  if (url.origin !== base) return request.abort();
  if (!['GET', 'HEAD'].includes(request.method()) && !/\/api\/(login|logout)$/.test(url.pathname)) {
    mutations.push(url.pathname);
    if (phase !== 'after' || url.pathname !== '/shelly/api/production/workers') return request.abort();
  }
  request.continue();
});
const wait = ms => new Promise(r => setTimeout(r, ms));
async function login(user) {
  await page.type('#username', user);
  await page.type('#password', process.env[user === 'admin' ? 'TEST_ADMIN_PASSWORD' : 'TEST_VIEWER_PASSWORD']);
  await page.click('#login-form button');
  await page.waitForSelector('#app-screen:not([hidden])');
  await page.click('[data-page="production"]');
  await page.waitForFunction(() => !document.getElementById('page-production').hidden && document.querySelector('#production-table').children.length > 0);
}
async function tap(selector) {
  await page.$eval(selector, e => e.scrollIntoView({block:'center'}));
  const target = await page.$eval(selector, e => {
    const r = e.getBoundingClientRect(), x = r.x + r.width / 2, y = r.y + r.height / 2;
    const hit = document.elementFromPoint(x,y);
    return {x,y,w:r.width,h:r.height,hit:hit===e || e.contains(hit)};
  });
  assert.ok(target.hit && target.w >= 44 && target.h >= 44, JSON.stringify({selector,...target}));
  if (page.viewport().hasTouch) await page.touchscreen.tap(target.x, target.y);
  else await page.mouse.click(target.x, target.y);
  await wait(70);
}
async function open(selector, value) {
  if (await page.$eval(selector, e => e.open) !== value) await tap(selector + ' > summary');
}
async function shot(name, fullPage=false) {
  await page.screenshot({path:root + `private/production-discovery-${phase}-${name}.png`,fullPage});
}
async function verifyContrast(selector) {
  const style = await page.$eval(selector, e => {
    const s=getComputedStyle(e); let node=e, background='rgba(0, 0, 0, 0)';
    while(node && background==='rgba(0, 0, 0, 0)') {background=getComputedStyle(node).backgroundColor;node=node.parentElement;}
    return {foreground:s.color,background};
  });
  const luminance = value => {
    const channels=(value.match(/[\d.]+/g)||[]).slice(0,3).map(x=>Number(x)/255).map(x=>x<=0.04045?x/12.92:((x+0.055)/1.055)**2.4);
    return channels[0]*0.2126+channels[1]*0.7152+channels[2]*0.0722;
  };
  const a=luminance(style.foreground),b=luminance(style.background),ratio=(Math.max(a,b)+.05)/(Math.min(a,b)+.05);
  assert.ok(ratio>=4.5, JSON.stringify({selector,...style,ratio}));
}
async function axExpanded(selector) {
  const session = await page.createCDPSession();
  const {root:doc} = await session.send('DOM.getDocument');
  const {nodeId} = await session.send('DOM.querySelector', {nodeId:doc.nodeId, selector});
  const {nodes} = await session.send('Accessibility.getPartialAXTree', {nodeId});
  await session.detach();
  return nodes.find(n => n.properties?.some(p => p.name === 'expanded'))?.properties.find(p => p.name === 'expanded').value.value;
}
try {
  await page.setViewport({width:390,height:844,isMobile:true,hasTouch:true});
  await page.goto(base+'/shelly/', {waitUntil:'networkidle0'});
  await login('admin');
  const calculation = '#production-calculation-help';
  const oldCalculation = '#page-production > details:not([id])';
  for (const [width,height] of [[320,844],[390,844],[1440,1000]]) {
    await page.setViewport({width,height,isMobile:width<768,hasTouch:width<768});
    // Changing mobile emulation can reload the page; re-enter the intended view.
    await page.waitForSelector('#app-screen:not([hidden])');
    await page.click('[data-page="production"]');
    await page.waitForFunction(() => !document.getElementById('page-production').hidden && document.querySelector('#production-table').children.length > 0);
    await open('#production-workers-panel', false);
    await open('#production-settings', false);
    await open(phase==='after' ? calculation : oldCalculation, false);
    await page.evaluate(() => window.scrollTo(0,0));
    await shot(`top-${width}`);
    const workerPosition = await page.$eval('#production-workers-panel', e => e.getBoundingClientRect().top);
    if (phase==='after') {
      assert.ok(workerPosition < height - 80, `Worker summary off first screen ${width}: ${workerPosition}`);
      assert.ok(await page.$eval('#production-workers-panel', e => e.getBoundingClientRect().top < document.getElementById('production-filter').getBoundingClientRect().top));
    }
    await open('#production-workers-panel', true);
    await page.$eval('#production-workers-panel', e => e.scrollIntoView({block:'start'}));
    await shot(`operator-${width}`);
    const distance = await page.evaluate(() => document.getElementById('production-worker-name').getBoundingClientRect().top - document.querySelector('#production-workers-panel > summary').getBoundingClientRect().top);
    metrics.push({width,workerPosition,workerInputDistance:distance});
    if (phase==='after') {
      assert.ok(distance < 180, `Too much prose before worker input: ${distance}`);
      assert.equal(await page.$eval('#production-worker-help', e => e.open), false);
      await verifyContrast('.production-disclosure-action');
      await verifyContrast('#production-worker-help > summary');
      // Content extending below the viewport must remain scrollable above bottom nav.
      await page.$eval('.production-scope', e => e.scrollIntoView({block:'center'}));
      if(width<768) assert.ok(await page.$eval('.production-scope', e => e.getBoundingClientRect().bottom < document.querySelector('.sidebar nav').getBoundingClientRect().top));
    }
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth > innerWidth), false, `Overflow ${width}`);
    await shot(`full-${width}`, true);
    await open(phase==='after' ? calculation : oldCalculation, true);
    await page.$eval(phase==='after' ? calculation : oldCalculation, e => e.scrollIntoView({block:'start'}));
    await shot(`calculation-${width}`);
    await open('#production-settings', true);
    await page.$eval('#production-settings', e => e.scrollIntoView({block:'start'}));
    await shot(`telegram-${width}`);
  }
  if (phase === 'after') {
    await page.setViewport({width:390,height:844,isMobile:true,hasTouch:true});
    await page.waitForSelector('#app-screen:not([hidden])');
    await page.click('[data-page="production"]');
    await page.waitForFunction(() => !document.getElementById('page-production').hidden);
    for (const selector of ['#production-workers-panel', '#production-worker-help', '#production-calculation-help', '#production-settings', '#production-connection-help', '#production-telegram-help', '#production-reporter-help']) {
      if (selector.includes('worker-help')) await open('#production-workers-panel', true);
      if (['connection','telegram','reporter'].some(x => selector.includes(x+'-help'))) await open('#production-settings', true);
      await open(selector, false);
      await page.focus(selector+' > summary');
      assert.equal(await axExpanded(selector+' > summary'), false, `${selector} AX collapsed`);
      const closed = await page.$eval(selector+' > summary', e => getComputedStyle(e,'::after').transform);
      await page.keyboard.press('Enter');
      assert.equal(await page.$eval(selector, e => e.open), true);
      assert.equal(await axExpanded(selector+' > summary'), true, `${selector} AX expanded`);
      const expanded = await page.$eval(selector+' > summary', e => getComputedStyle(e,'::after').transform);
      assert.notEqual(closed, expanded, selector+' chevron state');
      assert.ok(await page.$eval(selector+' > summary', e => parseFloat(getComputedStyle(e).outlineWidth)>=3));
      await page.keyboard.press('Space');
      assert.equal(await page.$eval(selector, e => e.open), false);
      await tap(selector+' > summary');
      assert.equal(await page.$eval(selector, e => e.open), true);
    }
    await verifyContrast('#production-calculation-help li');
    await verifyContrast('#production-worker-help li');
    await page.$eval('#production-workers-panel', e => e.scrollIntoView({block:'center'}));
    const workerSummary=await page.$('#production-workers-panel > summary');
    await workerSummary.focus(); await page.keyboard.press('Tab');
    assert.equal(await page.evaluate(()=>document.activeElement.id),'production-worker-name','Form follows summary in keyboard order');
    // Existing form behavior: fixture-only create/edit/reset, no API or script changes.
    await open('#production-workers-panel', true);
    await page.type('#production-worker-name', 'Fixture One');
    await tap('#production-worker-save');
    await page.waitForFunction(() => document.getElementById('production-worker-list').textContent.includes('Fixture One'));
    await tap('#production-worker-list [data-worker]');
    await page.$eval('#production-worker-name', e => {e.value='Fixture Renamed';});
    await tap('#production-worker-save');
    await page.waitForFunction(() => document.getElementById('production-worker-list').textContent.includes('Fixture Renamed'));
    await tap('#production-worker-list [data-worker]');
    await tap('#production-worker-reset');
    assert.equal(await page.$eval('#production-worker-id', e => e.value), '');
    assert.equal(await page.$eval('#production-worker-name', e => e.value), '');
    assert.equal(await page.$eval('#production-entry-operator', e => e.value), '', 'No auto-selection');
    await page.evaluate(() => window.scrollTo(0,0));
    await tap('#logout'); await page.waitForSelector('#login-screen:not([hidden])');
    await login('viewer');
    assert.ok(await page.$$eval('[data-production-admin]', elements => elements.every(e => e.hidden)));
    assert.equal(await page.$$eval('[data-production-edit],[data-production-audit]', es => es.length),0);
    // Prove disclosure interaction itself is native: scripts disabled after authenticated rendering.
    await open('#production-calculation-help', false);
    await page.focus('#production-calculation-help > summary');
    await page.setJavaScriptEnabled(false);
    await page.keyboard.press('Enter');
    const cdp = await page.createCDPSession();
    const {root:doc} = await cdp.send('DOM.getDocument');
    const {nodeId} = await cdp.send('DOM.querySelector',{nodeId:doc.nodeId, selector:'#production-calculation-help'});
    const {attributes} = await cdp.send('DOM.getAttributes',{nodeId});
    assert.ok(attributes.includes('open'), 'Native details open while scripts disabled');
    await cdp.detach(); await page.setJavaScriptEnabled(true);
  }
  assert.deepEqual(errors,[]);
  if(phase==='before') assert.deepEqual(mutations,[]);
  else assert.deepEqual(mutations,['/shelly/api/production/workers','/shelly/api/production/workers']);
  const result = {phase,passed:true,errors,mutations,metrics};
  fs.writeFileSync(root+`private/production-discovery-${phase}-result.json`,JSON.stringify(result,null,2));
  console.log(JSON.stringify(result));
} finally {
  await context.close(); await browser.disconnect();
}

'use strict';
// Aplikasi Gudang: login, navigasi, indikator koneksi, pasang aplikasi, dan service worker.
(() => {
  const G = window.Gudang, $ = G.$;
  const SW_URL = '/shelly/gudang/sw.js';
  const SW_SCOPE = '/shelly/gudang/';
  const IOS_TIP_KEY = 'gudang-ios-tip-closed';
  const INSTALL_KEY = 'gudang-install-closed';
  let installPrompt = null;

  const storage = {
    get: key => { try { return window.localStorage.getItem(key); } catch { return null; } },
    set: key => { try { window.localStorage.setItem(key, '1'); } catch { /* penyimpanan dinonaktifkan: petunjuk muncul lagi, tidak fatal */ } },
  };
  const isStandalone = () => window.matchMedia('(display-mode: standalone)').matches || window.navigator.standalone === true;
  const isIos = () => /iphone|ipad|ipod/i.test(navigator.userAgent) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);

  function renderConnectivity() {
    $('network-dot').classList.toggle('offline', !G.online);
    $('network-label').textContent = G.online ? 'Online' : 'Offline';
    $('banner-offline').hidden = !(G.session.user && !G.online);
  }
  function renderBanners() {
    $('banner-posting').hidden = !G.state || G.state.posting_enabled !== false;
    renderConnectivity();
  }
  function showLogin(message = '') {
    G.session.user = null;
    G.state = null;
    $('app').hidden = true;
    $('bottom-nav').hidden = true;
    $('logout').hidden = true;
    $('login-view').hidden = false;
    document.body.classList.remove('has-nav');
    $('login-password').value = '';
    G.note($('login-error'), message, 'error');
    document.title = 'Masuk — Gudang Shelly';
    G.emit('reset');
    renderBanners();
  }
  async function enter(user) {
    G.session.user = user;
    $('login-view').hidden = true;
    $('app').hidden = false;
    $('bottom-nav').hidden = false;
    $('logout').hidden = false;
    document.body.classList.add('has-nav');
    G.emit('enter');
    await G.refreshState();
    G.go('stock');
    renderBanners();
  }
  async function login(event) {
    event.preventDefault();
    const button = event.currentTarget.querySelector('button[type="submit"]');
    button.disabled = true;
    G.note($('login-error'));
    try {
      const user = await G.api('login', {method: 'POST', body: JSON.stringify({username: $('login-username').value, password: $('login-password').value})});
      await enter(user);
    } catch (error) {
      showLogin(error.status ? error.message : 'Tidak dapat terhubung ke server. Periksa koneksi lalu coba lagi.');
    } finally {
      button.disabled = false;
    }
  }
  async function logout() {
    try {
      await G.api('logout', {method: 'POST', body: '{}'});
      showLogin();
    } catch (error) {
      if (error.status === 401) { showLogin(); return; }
      $('state-error').textContent = 'Gagal keluar: ' + error.message;
      $('state-error').hidden = false;
    }
  }
  async function restoreSession() {
    try {
      await enter(await G.api('me'));
    } catch (error) {
      showLogin(error.status ? '' : 'Tidak dapat terhubung ke server. Periksa koneksi lalu muat ulang.');
    }
  }

  function setupInstall() {
    window.addEventListener('beforeinstallprompt', event => {
      event.preventDefault();
      installPrompt = event;
      $('install-banner').hidden = storage.get(INSTALL_KEY) === '1';
    });
    window.addEventListener('appinstalled', () => { installPrompt = null; $('install-banner').hidden = true; });
    $('install-app').addEventListener('click', async () => {
      if (!installPrompt) return;
      const prompt = installPrompt;
      installPrompt = null;
      $('install-banner').hidden = true;
      await prompt.prompt();
    });
    $('install-dismiss').addEventListener('click', () => { storage.set(INSTALL_KEY); $('install-banner').hidden = true; });
    $('ios-tip-close').addEventListener('click', () => { storage.set(IOS_TIP_KEY); $('ios-tip').hidden = true; });
    $('ios-tip').hidden = !(isIos() && !isStandalone() && storage.get(IOS_TIP_KEY) !== '1');
  }
  function registerWorker() {
    if (!('serviceWorker' in navigator)) return;
    window.addEventListener('load', () => {
      navigator.serviceWorker.register(SW_URL, {scope: SW_SCOPE}).catch(() => {
        document.documentElement.dataset.sw = 'gagal'; // aplikasi tetap jalan online tanpa cache shell
      });
    });
  }

  $('login-form').addEventListener('submit', login);
  $('logout').addEventListener('click', logout);
  $('bottom-nav').addEventListener('click', event => {
    const button = event.target.closest('[data-nav]');
    if (button) G.go(button.dataset.nav);
  });
  G.on('unauthorized', () => showLogin('Sesi berakhir. Silakan masuk kembali.'));
  G.on('change', async () => {
    renderConnectivity();
    if (G.online && G.session.user) await G.refreshState();
  });
  G.on('state', renderBanners);
  setupInstall();
  registerWorker();
  renderConnectivity();
  restoreSession();
})();

'use strict';
// Service worker Aplikasi Gudang (scope /shelly/gudang/): hanya app shell. Data dan sesi (/shelly/api/) tidak pernah dicegat.
const CACHE_VERSION = 'gudang-shell-v3';
const CACHE_PREFIX = 'gudang-shell-';
const API_PREFIX = '/shelly/api/';
const GATEWAY_STATUSES = [502, 503, 504]; // server sedang dimulai ulang
const SHELL_PATHS = [
  '/shelly/gudang/',
  '/shelly/gudang/manifest.webmanifest',
  '/shelly/static/gudang.css',
  '/shelly/static/gudang-core.js',
  '/shelly/static/gudang-views.js',
  '/shelly/static/gudang-form.js',
  '/shelly/static/gudang-ship.js',
  '/shelly/static/gudang-receive.js',
  '/shelly/static/gudang-adjust.js',
  '/shelly/static/gudang.js',
  '/shelly/static/icon.svg',
  '/shelly/static/gudang-icon-192.png',
  '/shelly/static/gudang-icon-512.png',
  '/shelly/static/gudang-icon-maskable-512.png',
  '/shelly/static/gudang-apple-touch-180.png',
];

const isShellRequest = request => {
  if (request.method !== 'GET') return false;
  const url = new URL(request.url);
  return url.origin === self.location.origin && !url.pathname.startsWith(API_PREFIX) && SHELL_PATHS.includes(url.pathname);
};

async function precache() {
  const cache = await caches.open(CACHE_VERSION);
  await cache.addAll(SHELL_PATHS.map(path => new Request(path, {cache: 'reload'})));
}

async function dropOldCaches() {
  const names = await caches.keys();
  await Promise.all(names.filter(name => name.startsWith(CACHE_PREFIX) && name !== CACHE_VERSION).map(name => caches.delete(name)));
}

async function networkFirst(request) {
  const key = new URL(request.url).pathname;
  const fromCache = () => caches.match(key, {cacheName: CACHE_VERSION});
  try {
    const response = await fetch(request);
    if (response.ok) {
      const cache = await caches.open(CACHE_VERSION);
      await cache.put(key, response.clone());
      return response;
    }
    // Berlaku juga untuk aset shell: halaman dari cache tanpa CSS/JS tidak bisa dipakai.
    if (GATEWAY_STATUSES.includes(response.status)) return (await fromCache()) || response;
    return response;
  } catch (error) {
    const cached = await fromCache();
    if (cached) return cached;
    throw error;
  }
}

self.addEventListener('install', event => event.waitUntil(precache().then(() => self.skipWaiting())));
self.addEventListener('activate', event => event.waitUntil(dropOldCaches().then(() => self.clients.claim())));
self.addEventListener('fetch', event => {
  if (isShellRequest(event.request)) event.respondWith(networkFirst(event.request));
});

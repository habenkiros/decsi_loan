/* Collateral offline PWA — service worker (scope: /collateral/)
 *
 * Important: when the phone leaves the PC hotspot but still has mobile data,
 * navigator.onLine is true and the LAN IP is unreachable, so a plain
 * network request can hang until Chrome shows "site can't be reached".
 * Strategy for pages: network first, but give up after NETWORK_TIMEOUT_MS and
 * serve the cached copy. Pages must come fresh when the server answers: a
 * cached form carries the CSRF token of an earlier sign-in and its first
 * submit fails ("CSRF verification failed"), and cached pages show old data.
 * Static files stay cache-first.
 */
const CACHE_NAME = 'collateral-field-v18';
// Map tiles live in their own cache so app updates do not throw them away.
// Viewed tiles are kept, and "Save map for offline" fetches the area around a site.
const TILE_CACHE = 'collateral-tiles-v1';
const TILE_HOSTS = ['basemaps.cartocdn.com', 'server.arcgisonline.com'];
const MAX_TILES = 3000;
const NETWORK_TIMEOUT_MS = 4000;
const OFFLINE_SHELL = '/collateral/offline/shell/';
const PRECACHE = [
  OFFLINE_SHELL,
  '/collateral/offline/setup/',
  '/collateral/',
  '/collateral/field-checklist/',
  '/static/css/styles.css',
  '/static/css/loan_workbench.css',
  '/static/css/collateral_field.css',
  '/static/css/collateral_offline.css',
  '/static/js/collateral_field.js',
  '/static/js/collateral_map.js',
  '/static/js/collateral_offline_db.js',
  '/static/js/collateral_offline.js',
  '/static/js/collateral_offline_estimate.js',
  '/static/vendor/jquery/jquery-3.6.0.min.js',
  '/static/vendor/leaflet/leaflet.css',
  '/static/vendor/leaflet/leaflet.js',
  '/static/vendor/leaflet/images/marker-icon.png',
  '/static/vendor/leaflet/images/marker-icon-2x.png',
  '/static/vendor/leaflet/images/marker-shadow.png',
  '/static/manifest-collateral.webmanifest',
  '/static/img/collateral-pwa-192.png',
  '/static/img/collateral-pwa-512.png',
];

self.addEventListener('install', (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) => cache.addAll(PRECACHE).catch(() => undefined))
      .then(() => self.skipWaiting())
  );
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== CACHE_NAME && k !== TILE_CACHE).map((k) => caches.delete(k)))
    ).then(() => self.clients.claim())
  );
});

function isNavigational(request) {
  return request.mode === 'navigate' ||
    (request.method === 'GET' && (request.headers.get('accept') || '').includes('text/html'));
}

function putInCache(request, response) {
  if (!response || !response.ok || request.method !== 'GET') return;
  const copy = response.clone();
  caches.open(CACHE_NAME).then((cache) => cache.put(request, copy)).catch(() => undefined);
}

function offlineFallback() {
  return caches.match(OFFLINE_SHELL).then((cached) =>
    cached ||
    caches.match('/collateral/').then((dash) =>
      dash ||
      new Response(
        '<!DOCTYPE html><html><body style="font-family:sans-serif;padding:1.5rem">' +
        '<h1>Offline</h1>' +
        '<p>Cached field pages are unavailable. Reconnect to the PC Wi‑Fi, open the field visit, tap Download for offline, then Install again.</p>' +
        '<p><a href="/collateral/offline/shell/">Offline help</a></p>' +
        '</body></html>',
        { status: 503, headers: { 'Content-Type': 'text/html; charset=utf-8' } }
      )
    )
  );
}

/** Network first with a time limit; cached copy when the server is slow or gone. */
function networkFirst(request) {
  return new Promise((resolve) => {
    let settled = false;
    const useCache = () =>
      caches.match(request).then((cached) => cached || null);

    const timer = setTimeout(() => {
      useCache().then((cached) => {
        if (cached && !settled) {
          settled = true;
          resolve(cached);
        }
        // No cached copy: keep waiting for the network.
      });
    }, NETWORK_TIMEOUT_MS);

    fetch(request)
      .then((response) => {
        clearTimeout(timer);
        putInCache(request, response);
        if (!settled) {
          settled = true;
          resolve(response);
        }
      })
      .catch(() => {
        clearTimeout(timer);
        if (settled) return;
        useCache().then((cached) => {
          if (settled) return;
          settled = true;
          resolve(cached || offlineFallback());
        });
      });
  });
}

/** Short network race then cache — used for static assets. */
function cacheOrNetwork(request) {
  return caches.match(request).then((cached) => {
    if (cached) return cached;
    return fetch(request)
      .then((response) => {
        putInCache(request, response);
        return response;
      })
      .catch(() => cached);
  });
}

function isTile(url) {
  return TILE_HOSTS.some((h) => url.hostname === h || url.hostname.endsWith('.' + h));
}

/** One cache key per tile: CARTO serves the same tile from a., b., c. and d. */
function tileKey(url) {
  const u = new URL(url);
  if (u.hostname.endsWith('basemaps.cartocdn.com')) u.hostname = 'a.basemaps.cartocdn.com';
  return u.href;
}

let tilePuts = 0;
function trimTiles(cache) {
  return cache.keys().then((keys) => {
    const extra = keys.length - MAX_TILES;
    if (extra <= 0) return;
    return Promise.all(keys.slice(0, extra).map((k) => cache.delete(k)));
  });
}

function storeTile(cache, key, response) {
  if (!response || (!response.ok && response.type !== 'opaque')) return Promise.resolve(false);
  return cache.put(key, response).then(() => {
    tilePuts += 1;
    if (tilePuts % 100 === 0) trimTiles(cache);
    return true;
  }).catch(() => false);
}

/** Cached tile first (works with no signal); otherwise fetch and keep it. */
function tileFromCache(request) {
  const key = tileKey(request.url);
  return caches.open(TILE_CACHE).then((cache) =>
    cache.match(key).then((cached) => {
      if (cached) return cached;
      return fetch(request).then((response) => {
        storeTile(cache, key, response.clone());
        return response;
      }).catch(() => Response.error());
    })
  );
}

// Area saved around a site for offline use: about 400 m, zoom 14-18, street and satellite.
const AREA_RADIUS_M = 400;
const AREA_LAYERS = [
  'https://server.arcgisonline.com/ArcGIS/rest/services/World_Street_Map/MapServer/tile/',
  'https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/',
];

function areaTileUrls(lat, lon) {
  const urls = [];
  if (!isFinite(lat) || !isFinite(lon) || Math.abs(lat) > 85) return urls;
  const rad = lat * Math.PI / 180;
  for (let z = 14; z <= 18; z++) {
    const n = Math.pow(2, z);
    const x = Math.floor((lon + 180) / 360 * n);
    const y = Math.floor((1 - Math.log(Math.tan(rad) + 1 / Math.cos(rad)) / Math.PI) / 2 * n);
    const r = Math.max(1, Math.ceil(AREA_RADIUS_M / (40075016 * Math.cos(rad) / n)));
    for (let tx = Math.max(0, x - r); tx <= Math.min(n - 1, x + r); tx++) {
      for (let ty = Math.max(0, y - r); ty <= Math.min(n - 1, y + r); ty++) {
        AREA_LAYERS.forEach((base) => urls.push(base + z + '/' + ty + '/' + tx));
      }
    }
  }
  return urls;
}

/** Fetch a list of tile URLs into the cache; returns how many are now stored. */
async function saveTiles(urls, limit) {
  const cache = await caches.open(TILE_CACHE);
  let saved = 0;
  let failed = 0;
  for (const u of urls.slice(0, limit || 600)) {
    const key = tileKey(u);
    if (await cache.match(key)) { saved += 1; continue; }
    let res = null;
    try { res = await fetch(u, { mode: 'cors', credentials: 'omit' }); } catch (e) { res = null; }
    if (!res || !res.ok) {
      try { res = await fetch(u, { mode: 'no-cors', credentials: 'omit' }); } catch (e) { res = null; }
    }
    if (await storeTile(cache, key, res)) saved += 1; else failed += 1;
  }
  await trimTiles(cache);
  return { saved, failed };
}

self.addEventListener('fetch', (event) => {
  const url = new URL(event.request.url);
  if (event.request.method !== 'GET') return;
  if (isTile(url)) {
    event.respondWith(tileFromCache(event.request));
    return;
  }
  if (url.pathname.indexOf('/collateral/') !== 0 && url.pathname.indexOf('/static/') !== 0) return;
  if (url.pathname.indexOf('/offline/sync') !== -1) return;
  if (url.pathname.indexOf('/offline/ping') !== -1) return;
  if (url.pathname.indexOf('/media/') === 0) return;

  if (isNavigational(event.request) || url.pathname.indexOf('/collateral/') === 0) {
    event.respondWith(networkFirst(event.request));
    return;
  }

  if (url.pathname.indexOf('/static/') === 0) {
    event.respondWith(cacheOrNetwork(event.request));
  }
});

self.addEventListener('message', (event) => {
  if (!event.data) return;
  if (event.data.type === 'CACHE_TILES' && Array.isArray(event.data.urls)) {
    const port = event.ports && event.ports[0];
    event.waitUntil(
      saveTiles(event.data.urls).then((result) => { if (port) port.postMessage(result); })
        .catch(() => { if (port) port.postMessage({ saved: 0, failed: event.data.urls.length }); })
    );
    return;
  }
  if (event.data.type === 'CACHE_AREA' && Array.isArray(event.data.points)) {
    const port = event.ports && event.ports[0];
    const urls = [...new Set(event.data.points.slice(0, 20).flatMap((p) => areaTileUrls(Number(p.lat), Number(p.lon))))];
    event.waitUntil(
      saveTiles(urls, 2400).then((result) => { if (port) port.postMessage(result); })
        .catch(() => { if (port) port.postMessage({ saved: 0, failed: urls.length }); })
    );
    return;
  }
  if (event.data.type === 'SKIP_WAITING') {
    self.skipWaiting();
  }
  if (event.data.type === 'PRECACHE_URLS' && Array.isArray(event.data.urls)) {
    event.waitUntil(
      caches.open(CACHE_NAME).then(async (cache) => {
        for (const u of event.data.urls) {
          try {
            const res = await fetch(u, { credentials: 'same-origin' });
            if (res && res.ok) {
              await cache.put(u, res.clone());
              // Also store by absolute request URL form
              await cache.put(new Request(u, { credentials: 'same-origin' }), res.clone());
            }
          } catch (e) { /* skip failed URL */ }
        }
      })
    );
  }
});

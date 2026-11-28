/* ─────────────────────────────────────────────────────────────
   Gatefold Reader — Service Worker
   CHANGE THIS NUMBER every time you update index.html:
   ─────────────────────────────────────────────────────────── */
const VERSION = 'v1231642123356680091';
/* ───────────────────────────────────────────────────────────── */

const CACHE = 'gatefold-' + VERSION;

const PRECACHE = [
  './',
  './index.html',
];

/* Install: cache the shell */
self.addEventListener('install', function(e) {
  self.skipWaiting();
  e.waitUntil(
    caches.open(CACHE).then(function(cache) {
      return cache.addAll(PRECACHE);
    })
  );
});

/* Activate: delete old app caches only.  Other caches (the Kokoro voice download and the
   Faster-mode switch) are left alone so an update does not wipe them. */
self.addEventListener('activate', function(e) {
  e.waitUntil(
    caches.keys().then(function(keys) {
      return Promise.all(
        keys.filter(function(k) { return k.indexOf('gatefold-') === 0 && k !== CACHE; })
            .map(function(k) { return caches.delete(k); })
      );
    }).then(function() { return self.clients.claim(); })
  );
});

/* Faster mode (Kokoro voices): when the page has switched it on (a cache named "gf-fast" exists),
   every file from this site is sent with the two headers that let the page use several processor cores. */
function withFast(resp) {
  return caches.has('gf-fast').then(function(on) {
    if (!on || !resp || resp.status !== 200 || resp.type === 'opaque' || resp.type === 'opaqueredirect') return resp;
    var h = new Headers(resp.headers);
    h.set('Cross-Origin-Opener-Policy', 'same-origin');
    h.set('Cross-Origin-Embedder-Policy', 'credentialless');
    return new Response(resp.body, { status: resp.status, statusText: resp.statusText, headers: h });
  }).catch(function() { return resp; });
}

/* Fetch: cache-first for same-origin, network-only for everything else */
self.addEventListener('fetch', function(e) {
  if (e.request.method !== 'GET') return;
  var url = new URL(e.request.url);
  if (url.origin !== self.location.origin) return;   /* CDN / external — skip */

  e.respondWith(
    caches.match(e.request).then(function(cached) {
      if (cached) return withFast(cached);
      return fetch(e.request).then(function(response) {
        if (!response || response.status !== 200 || response.type !== 'basic') {
          return response;
        }
        var clone = response.clone();
        caches.open(CACHE).then(function(cache) { cache.put(e.request, clone); });
        return withFast(response);
      });
    })
  );
});

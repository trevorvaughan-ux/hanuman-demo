// Hani by HudsonSeed — service worker
// Caches the app shell so the app opens instantly and works offline after first load.
// Also keeps a media cache: favorites + routine tools are precached on request from
// the board (and anything played once is kept), so calm tools survive dead WiFi.
// Never caches Supabase requests (auth/data must always be live).
const CACHE_NAME = 'hani-shell-v4';
const MEDIA_CACHE = 'hani-media-v1';
const SHELL_FILES = [
  'hanuman-menu.html',
  'whiteboard.html',
  'enchilada.html',
  'manifest.json',
  'icon-192.png',
  'icon-512.png',
  'icon-512-maskable.png',
  'apple-touch-icon.png',
  'hanuman-smiling.jpg',
  'hanuman-calm.jpg',
  'hanuman-kind.jpg',
  'hanuman-angry.jpg',
  'hanuman-sadgrief.jpg',
  'hanuman-pensive.jpg',
  'hanuman-surprised.jpg'
];

self.addEventListener('install', (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) => cache.addAll(SHELL_FILES))
  );
  self.skipWaiting();
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys().then((names) =>
      Promise.all(
        names
          .filter((n) => n !== CACHE_NAME && n !== MEDIA_CACHE)
          .map((n) => caches.delete(n))
      )
    )
  );
  self.clients.claim();
});

// The board asks us to precache the teacher's favorites + routine media so
// those tools play with no network at all. Teacher state only — no child data.
self.addEventListener('message', (event) => {
  if (!event.data || event.data.type !== 'PRECACHE_MEDIA' || !Array.isArray(event.data.urls)) return;
  event.waitUntil(
    caches.open(MEDIA_CACHE).then((cache) =>
      Promise.all(
        event.data.urls.map((url) =>
          cache.match(url).then((hit) => (hit ? null : cache.add(url).catch(() => null)))
        )
      ).then(() => {
        if (event.source) event.source.postMessage({ type: 'PRECACHED_MEDIA' });
      })
    )
  );
});

self.addEventListener('fetch', (event) => {
  const url = new URL(event.request.url);

  // Never intercept Supabase (auth, data, RPC) — always go to network.
  if (url.hostname.endsWith('supabase.co')) return;

  // Only handle GET requests for same-origin files.
  if (event.request.method !== 'GET' || url.origin !== self.location.origin) return;

  // Board media (videos + posters): cache-first from the media cache; a first
  // play over the network fills the cache so the next play works offline.
  if (url.pathname.includes('/enchilada-media/')) {
    event.respondWith(
      caches.open(MEDIA_CACHE).then((cache) =>
        cache.match(event.request).then((cached) => {
          if (cached) return cached;
          return fetch(event.request).then((response) => {
            if (response && response.ok) {
              const clone = response.clone();
              cache.put(event.request, clone);
            }
            return response;
          });
        })
      )
    );
    return;
  }

  event.respondWith(
    caches.match(event.request).then((cached) => {
      const network = fetch(event.request)
        .then((response) => {
          if (response && response.ok) {
            const clone = response.clone();
            caches.open(CACHE_NAME).then((cache) => cache.put(event.request, clone));
          }
          return response;
        })
        .catch(() => cached);
      // Cache-first for instant load, but still refresh in the background.
      return cached || network;
    })
  );
});

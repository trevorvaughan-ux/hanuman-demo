// Hani by HudsonSeed — service worker
// The shell opens offline after the first visit.
// Videos and captions: a full 200 is cached after it plays. Later plays,
// including Range requests, come from that cache. Errors are never cached.
// The explicit teacher download lives in hani-offline and is not evicted here.
const CACHE_NAME = "hani-shell-v4";
const MEDIA_CACHE = "hani-media-v1";
const OFFLINE_CACHE = "hani-offline";
const MEDIA_CAP = 600 * 1024 * 1024;
const SHELL_FILES = [
  "hanuman-menu.html",
  "whiteboard.html",
  "hani-media.js",
  "hani-offline.js",
  "media/board-media.json",
  "manifest.json",
  "icon-192.png",
  "icon-512.png",
  "icon-512-maskable.png",
  "apple-touch-icon.png",
  "hanuman-smiling.jpg",
  "hanuman-calm.jpg",
  "hanuman-kind.jpg",
  "hanuman-angry.jpg",
  "hanuman-sadgrief.jpg",
  "hanuman-pensive.jpg",
  "hanuman-surprised.jpg"
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) => cache.addAll(SHELL_FILES)).catch(() => undefined)
  );
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((names) =>
      Promise.all(
        names
          .filter((name) => name.indexOf("hani-shell-") === 0 && name !== CACHE_NAME)
          .map((name) => caches.delete(name))
      )
    ).then(() => self.clients.claim())
  );
});

function isMedia(url) {
  if (!/\.(mp4|vtt)(\?|$)/i.test(url.pathname)) return false;
  if (url.origin === self.location.origin) return true;
  return url.hostname.endsWith("supabase.co") && url.pathname.indexOf("/storage/v1/object/public/") !== -1;
}

function idb() {
  return new Promise((resolve, reject) => {
    const request = indexedDB.open("hani-media-lru", 1);
    request.onupgradeneeded = () => {
      if (!request.result.objectStoreNames.contains("lru")) request.result.createObjectStore("lru");
    };
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
  });
}

function touchLru(url, bytes) {
  return idb().then((db) => new Promise((resolve) => {
    const tx = db.transaction("lru", "readwrite");
    tx.objectStore("lru").put({ url: url, bytes: bytes || 0, at: Date.now() }, url);
    tx.oncomplete = () => resolve();
    tx.onerror = () => resolve();
  })).catch(() => undefined);
}

function trimMedia() {
  return idb().then((db) => new Promise((resolve) => {
    const tx = db.transaction("lru", "readonly");
    const req = tx.objectStore("lru").getAll();
    req.onsuccess = () => resolve(req.result || []);
    req.onerror = () => resolve([]);
  })).then(async (rows) => {
    let total = rows.reduce((sum, row) => sum + (row.bytes || 0), 0);
    rows.sort((a, b) => (a.at || 0) - (b.at || 0));
    const cache = await caches.open(MEDIA_CACHE);
    for (const row of rows) {
      if (total <= MEDIA_CAP) break;
      await cache.delete(row.url);
      total -= row.bytes || 0;
      await idb().then((db) => new Promise((resolve) => {
        const tx = db.transaction("lru", "readwrite");
        tx.objectStore("lru").delete(row.url);
        tx.oncomplete = () => resolve();
        tx.onerror = () => resolve();
      }));
    }
  }).catch(() => undefined);
}

function ranged(blob, request, type) {
  const size = blob.size;
  const header = request.headers.get("range");
  const headers = { "Content-Type": type, "Accept-Ranges": "bytes" };
  if (!header) {
    headers["Content-Length"] = String(size);
    return new Response(blob, { status: 200, headers: headers });
  }
  const match = /bytes=(\d+)-(\d*)/.exec(header);
  if (!match) return new Response(null, { status: 416 });
  const start = Number(match[1]);
  let end = match[2] ? Number(match[2]) : size - 1;
  if (Number.isNaN(start) || start >= size) {
    return new Response(null, { status: 416, headers: { "Content-Range": "bytes */" + size } });
  }
  end = Math.min(end, size - 1);
  headers["Content-Range"] = "bytes " + start + "-" + end + "/" + size;
  headers["Content-Length"] = String(end - start + 1);
  return new Response(blob.slice(start, end + 1), { status: 206, headers: headers });
}

async function cachedBlob(request) {
  // Match the URL only. A Range header must not miss the stored full file.
  const offline = await caches.open(OFFLINE_CACHE);
  const saved = await offline.match(request.url);
  if (saved) return saved;
  const auto = await caches.open(MEDIA_CACHE);
  return auto.match(request.url);
}

function fillFull(url) {
  fetch(url, { mode: "cors", cache: "no-store" }).then(async (response) => {
    if (!response || response.status !== 200) return;
    const length = Number(response.headers.get("Content-Length") || 0);
    if (length > MEDIA_CAP) return;
    const cache = await caches.open(MEDIA_CACHE);
    await cache.put(url, response);
    await touchLru(url, length);
    await trimMedia();
  }).catch(() => undefined);
}

async function fromNetwork(request) {
  const headers = new Headers();
  const range = request.headers.get("range");
  if (range) headers.set("Range", range);
  const response = await fetch(request.url, { method: "GET", headers: headers, mode: "cors" });
  if (response.status === 200 && !range) {
    const length = Number(response.headers.get("Content-Length") || 0);
    if (length && length <= MEDIA_CAP) {
      const copy = response.clone();
      caches.open(MEDIA_CACHE).then(async (cache) => {
        await cache.put(request.url, copy);
        await touchLru(request.url, length);
        await trimMedia();
      }).catch(() => undefined);
    }
  } else if (response.ok && range) {
    fillFull(request.url);
  }
  return response;
}

self.addEventListener("fetch", (event) => {
  const url = new URL(event.request.url);
  if (event.request.method !== "GET") return;

  if (isMedia(url)) {
    event.respondWith((async () => {
      try {
        const hit = await cachedBlob(event.request);
        if (hit) {
          const blob = await hit.blob();
          const type = hit.headers.get("Content-Type") || (/\.vtt$/i.test(url.pathname) ? "text/vtt" : "video/mp4");
          touchLru(event.request.url, blob.size);
          return ranged(blob, event.request, type);
        }
        return await fromNetwork(event.request);
      } catch (err) {
        return new Response("", { status: 504 });
      }
    })());
    return;
  }

  if (url.hostname.endsWith("supabase.co")) return;
  if (url.origin !== self.location.origin) return;

  event.respondWith(
    caches.match(event.request).then((cached) => {
      const network = fetch(event.request)
        .then((response) => {
          if (response && response.ok && response.status === 200) {
            const clone = response.clone();
            caches.open(CACHE_NAME).then((cache) => cache.put(event.request, clone)).catch(() => undefined);
          }
          return response;
        })
        .catch(() => cached);
      return cached || network;
    })
  );
});

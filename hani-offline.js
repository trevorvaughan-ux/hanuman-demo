/* Teacher download. English, Spanish, or both. Progress, resume, and a
   quota check before any byte is stored. Playback of a finished file is
   served by the service worker from the hani-offline cache. */
(function () {
  var CACHE = "hani-offline";
  var DB_NAME = "hani-downloads";
  var busy = null;
  var paused = false;
  var abort = null;

  function openDb() {
    return new Promise(function (resolve, reject) {
      var request = indexedDB.open(DB_NAME, 1);
      request.onupgradeneeded = function () {
        var db = request.result;
        if (!db.objectStoreNames.contains("chunks")) db.createObjectStore("chunks");
        if (!db.objectStoreNames.contains("meta")) db.createObjectStore("meta");
      };
      request.onsuccess = function () { resolve(request.result); };
      request.onerror = function () { reject(request.error); };
    });
  }

  function idb(store, mode, run) {
    return openDb().then(function (db) {
      return new Promise(function (resolve, reject) {
        var tx = db.transaction(store, mode);
        var result = run(tx.objectStore(store));
        tx.oncomplete = function () { resolve(result); };
        tx.onerror = function () { reject(tx.error); };
      });
    });
  }

  function metaGet(key) {
    return openDb().then(function (db) {
      return new Promise(function (resolve, reject) {
        var tx = db.transaction("meta", "readonly");
        var req = tx.objectStore("meta").get(key);
        req.onsuccess = function () { resolve(req.result); };
        req.onerror = function () { reject(req.error); };
      });
    });
  }

  function metaSet(key, value) {
    return openDb().then(function (db) {
      return new Promise(function (resolve, reject) {
        var tx = db.transaction("meta", "readwrite");
        tx.objectStore("meta").put(value, key);
        tx.oncomplete = function () { resolve(); };
        tx.onerror = function () { reject(tx.error); };
      });
    });
  }

  function sleep(ms) {
    return new Promise(function (resolve) { setTimeout(resolve, ms); });
  }

  function formatBytes(bytes) {
    if (!bytes || bytes < 0) return "0 MB";
    var mb = bytes / (1024 * 1024);
    if (mb >= 1024) return (mb / 1024).toFixed(1) + " GB";
    return Math.max(1, Math.round(mb)) + " MB";
  }

  function jobsFor(langs) {
    var doc = window.HaniMedia && HaniMedia.manifest && HaniMedia.manifest();
    if (!doc) return [];
    var jobs = [];
    (doc.tools || []).forEach(function (tool) {
      if (tool.hidden) return;
      langs.forEach(function (lang) {
        var block = tool[lang];
        if (!block) return;
        ["file", "vtt"].forEach(function (kind) {
          var urls = HaniMedia.urlsFor(block, kind);
          if (!urls.length) return;
          jobs.push({ id: tool.id, name: tool.name, lang: lang, kind: kind, urls: urls });
        });
      });
    });
    return jobs;
  }

  function cacheMatch(url) {
    if (!window.caches) return Promise.resolve(false);
    return caches.open(CACHE).then(function (cache) {
      return cache.match(url).then(function (hit) { return !!hit; });
    }).catch(function () { return false; });
  }

  function headLength(url) {
    return fetch(url, { method: "GET", headers: { Range: "bytes=0-0" }, cache: "no-store" }).then(function (response) {
      if (!(response.ok || response.status === 206)) {
        if (response.body && response.body.cancel) response.body.cancel();
        return null;
      }
      var range = response.headers.get("Content-Range") || "";
      var total = Number(range.split("/")[1]) || Number(response.headers.get("Content-Length")) || 0;
      if (response.body && response.body.cancel) response.body.cancel();
      return total;
    }).catch(function () { return null; });
  }

  function choose(job) {
    var index = 0;
    function step() {
      if (index >= job.urls.length) return Promise.resolve(null);
      var url = job.urls[index];
      return cacheMatch(url).then(function (have) {
        if (have) return { url: url, length: 0, have: true };
        return headLength(url).then(function (length) {
          if (length === null) { index += 1; return step(); }
          return { url: url, length: length, have: false };
        });
      });
    }
    return step();
  }

  function putChunk(url, index, buffer) {
    return openDb().then(function (db) {
      return new Promise(function (resolve, reject) {
        var tx = db.transaction("chunks", "readwrite");
        tx.objectStore("chunks").put(buffer, url + "#" + index);
        tx.oncomplete = function () { resolve(); };
        tx.onerror = function () { reject(tx.error); };
      });
    });
  }

  function readChunks(url, count) {
    return openDb().then(function (db) {
      return new Promise(function (resolve, reject) {
        var tx = db.transaction("chunks", "readonly");
        var store = tx.objectStore("chunks");
        var parts = [];
        var left = count;
        if (!count) { resolve([]); return; }
        for (var i = 0; i < count; i++) {
          (function (n) {
            var req = store.get(url + "#" + n);
            req.onsuccess = function () {
              parts[n] = req.result;
              left -= 1;
              if (left === 0) resolve(parts);
            };
            req.onerror = function () { reject(req.error); };
          })(i);
        }
      });
    });
  }

  function clearChunks(url, count) {
    return openDb().then(function (db) {
      return new Promise(function (resolve, reject) {
        var tx = db.transaction("chunks", "readwrite");
        var store = tx.objectStore("chunks");
        for (var i = 0; i < count; i++) store.delete(url + "#" + i);
        tx.oncomplete = function () { resolve(); };
        tx.onerror = function () { reject(tx.error); };
      });
    });
  }

  function downloadOne(job, choice, onProgress) {
    var url = choice.url;
    return metaGet(url).then(function (saved) {
      var received = saved && saved.url === url ? (saved.received || 0) : 0;
      var total = choice.length || (saved && saved.total) || 0;
      if (choice.have) return { received: total, total: total };
      var chunkIndex = saved && saved.chunks ? saved.chunks : 0;
      if (received && chunkIndex === 0) received = 0;
      function pull() {
        if (paused) return Promise.resolve({ received: received, total: total, paused: true });
        abort = new AbortController();
        var headers = {};
        if (received > 0) headers.Range = "bytes=" + received + "-";
        return fetch(url, { headers: headers, signal: abort.signal }).then(function (response) {
          if (response.status === 200 && received > 0) {
            received = 0;
            chunkIndex = 0;
          }
          if (!(response.ok || response.status === 206)) throw new Error("status " + response.status);
          if (!total) total = Number(response.headers.get("Content-Length")) || 0;
          var reader = response.body && response.body.getReader ? response.body.getReader() : null;
          if (!reader) throw new Error("no stream");
          var pending = new Uint8Array(0);
          function pump() {
            return reader.read().then(function (step) {
              if (paused) { try { abort.abort(); } catch (err) {} return { received: received, total: total, paused: true }; }
              if (step.value) {
                var merged = new Uint8Array(pending.length + step.value.length);
                merged.set(pending, 0);
                merged.set(step.value, pending.length);
                pending = merged;
              }
              var writes = [];
              while (pending.length >= 262144) {
                var piece = pending.slice(0, 262144);
                pending = pending.slice(262144);
                writes.push(putChunk(url, chunkIndex, piece.buffer));
                chunkIndex += 1;
                received += piece.length;
              }
              return Promise.all(writes).then(function () {
                return metaSet(url, { url: url, received: received, total: total, chunks: chunkIndex });
              }).then(function () {
                if (onProgress) onProgress(received, total);
                if (step.done) {
                  if (pending.length) {
                    var tail = pending;
                    pending = new Uint8Array(0);
                    return putChunk(url, chunkIndex, tail.buffer).then(function () {
                      chunkIndex += 1;
                      received += tail.length;
                      return metaSet(url, { url: url, received: received, total: total || received, chunks: chunkIndex });
                    });
                  }
                  return null;
                }
                return pump();
              });
            });
          }
          return pump().then(function (stopped) {
            if (stopped && stopped.paused) return stopped;
            return readChunks(url, chunkIndex).then(function (parts) {
              var type = job.kind === "vtt" ? "text/vtt" : "video/mp4";
              var blob = new Blob(parts, { type: type });
              return caches.open(CACHE).then(function (cache) {
                return cache.put(url, new Response(blob, {
                  status: 200,
                  headers: { "Content-Type": type, "Content-Length": String(blob.size) }
                }));
              }).then(function () {
                return clearChunks(url, chunkIndex);
              }).then(function () {
                return metaSet(url, { url: url, received: blob.size, total: blob.size, chunks: 0, done: true });
              }).then(function () {
                return { received: blob.size, total: blob.size };
              });
            });
          });
        });
      }
      return pull();
    });
  }

  function quotaAllows(need) {
    var estimate = navigator.storage && navigator.storage.estimate;
    if (!estimate) return Promise.resolve({ ok: true, note: "" });
    var persist = navigator.storage.persist ? navigator.storage.persist() : Promise.resolve(false);
    return persist.catch(function () { return false; }).then(function (held) {
      return navigator.storage.estimate().then(function (est) {
        var quota = est.quota || 0;
        var usage = est.usage || 0;
        var free = quota ? quota - usage : 0;
        if (quota && need > free * 0.9) {
          return {
            ok: false,
            note: "Needs about " + formatBytes(need) + ". This device has about " + formatBytes(free) + " free. Free some space, then try again."
          };
        }
        var note = "About " + formatBytes(need) + ".";
        if (quota) note += " About " + formatBytes(free) + " free on this device.";
        if (!held) note += " This browser may clear offline videos if space gets tight.";
        return { ok: true, note: note };
      });
    }).catch(function () {
      return { ok: true, note: "Storage size could not be checked. The download will stop if the device runs out of room." };
    });
  }

  function setStatus(text) {
    var node = document.getElementById("offlineStatus");
    if (node) node.textContent = text;
  }

  function paintMarks(version) {
    return metaGet("manifest-version").then(function (stored) {
      var stale = stored && version && stored !== version;
      var cards = document.querySelectorAll("[data-tool]");
      var chain = Promise.resolve();
      cards.forEach(function (card) {
        chain = chain.then(function () {
          var id = card.getAttribute("data-tool");
          var mark = card.querySelector(".offlineMark");
          if (!mark || !window.HaniMedia) return null;
          var doc = HaniMedia.manifest();
          var tool = null;
          ((doc && doc.tools) || []).forEach(function (item) { if (item.id === id) tool = item; });
          if (!tool) return null;
          function hasLang(lang) {
            var block = tool[lang];
            if (!block || !block.file) return Promise.resolve(false);
            var urls = HaniMedia.urlsFor(block, "file");
            return urls.reduce(function (prev, url) {
              return prev.then(function (found) { return found || cacheMatch(url); });
            }, Promise.resolve(false));
          }
          return hasLang("en").then(function (en) {
            return hasLang("es").then(function (es) {
              if (en && es) {
                mark.hidden = false;
                mark.textContent = stale ? "Available offline · update available" : "Available offline";
              } else if (en) {
                mark.hidden = false;
                mark.textContent = "English available offline";
              } else if (es) {
                mark.hidden = false;
                mark.textContent = "Spanish available offline";
              } else {
                mark.hidden = true;
                mark.textContent = "";
              }
            });
          });
        });
      });
      return chain;
    }).catch(function () {});
  }

  function run(langs) {
    if (busy) {
      paused = true;
      if (abort) { try { abort.abort(); } catch (err) {} }
      setStatus("Paused. Tap Resume to continue.");
      busy = null;
      var resume = document.getElementById("offlineResume");
      if (resume) resume.hidden = false;
      return;
    }
    paused = false;
    var button = document.getElementById("offlineResume");
    if (button) button.hidden = true;
    busy = load().then(function () {
      var jobs = jobsFor(langs);
      setStatus("Checking space…");
      var chosen = [];
      return jobs.reduce(function (chain, job) {
        return chain.then(function () { return choose(job).then(function (pick) { if (pick) chosen.push({ job: job, pick: pick }); }); });
      }, Promise.resolve()).then(function () {
        var need = chosen.reduce(function (sum, item) { return sum + (item.pick.have ? 0 : (item.pick.length || 0)); }, 0);
        return quotaAllows(need).then(function (room) {
          if (!room.ok) { setStatus(room.note); busy = null; return null; }
          setStatus(room.note + " Starting…");
          var doneBytes = 0;
          var totalBytes = need;
          return chosen.reduce(function (chain, item) {
            return chain.then(function () {
              if (paused || !busy) return null;
              if (item.pick.have) return null;
              setStatus("Downloading " + (item.job.name || "a video") + "…");
              return downloadOne(item.job, item.pick, function (received) {
                setStatus("Downloading " + (item.job.name || "a video") + " · " + formatBytes(doneBytes + received) + " of " + formatBytes(totalBytes));
              }).then(function () {
                doneBytes += item.pick.length || 0;
                return paintMarks(HaniMedia.manifest() && HaniMedia.manifest().version);
              });
            });
          }, Promise.resolve()).then(function () {
            if (paused) return null;
            var version = HaniMedia.manifest() && HaniMedia.manifest().version;
            return metaSet("manifest-version", version).then(function () {
              setStatus("Downloaded. These tools can play with no connection.");
              busy = null;
              return paintMarks(version);
            });
          });
        });
      });
    }).catch(function (err) {
      if (paused || (err && err.name === "AbortError")) {
        setStatus("Paused. Tap Resume to continue.");
      } else {
        setStatus("The download stopped. Tap Resume to continue where it left off.");
      }
      busy = null;
      var resumeBtn = document.getElementById("offlineResume");
      if (resumeBtn) resumeBtn.hidden = false;
    });
  }

  function load() {
    if (!window.HaniMedia) return Promise.resolve(null);
    return HaniMedia.load();
  }

  function hideUnshipped() {
    var doc = window.HaniMedia && HaniMedia.manifest && HaniMedia.manifest();
    if (!doc) return;
    (doc.tools || []).forEach(function (tool) {
      if (!tool.hidden) return;
      var card = document.querySelector('[data-tool="' + tool.id + '"]');
      if (!card) return;
      card.hidden = true;
      card.setAttribute("aria-hidden", "true");
    });
  }

  function mount() {
    var bar = document.getElementById("offlineBar");
    if (!bar || bar.dataset.ready === "1") return;
    bar.dataset.ready = "1";
    var style = document.createElement("style");
    style.textContent = "#offlineBar{display:flex;flex-wrap:wrap;gap:8px;justify-content:center;align-items:center;margin:4px auto 0;max-width:920px;padding:0 12px;}#offlineBar button{background:var(--teal,#2F6B6E);color:#fff;border:none;border-radius:20px;padding:8px 14px;font-weight:700;cursor:pointer;font-size:13px;}#offlineBar button.ghost{background:#fff;color:var(--teal-d,#136b6b);border:1px solid var(--teal,#2F6B6E);}#offlineStatus{width:100%;text-align:center;font-size:13px;color:#3A3A3A;margin:0;}.offlineMark{display:block;margin-top:8px;font-size:12px;font-weight:700;color:#136b6b;}.offlineMark[hidden]{display:none;}";
    document.head.appendChild(style);
    bar.innerHTML = '<button type="button" id="offlineEn">Download English</button><button type="button" id="offlineEs">Download Spanish</button><button type="button" class="ghost" id="offlineBoth">Download both</button><button type="button" class="ghost" id="offlineResume" hidden>Resume</button><button type="button" class="ghost" id="offlineUpdate" hidden>Update offline copies</button><p id="offlineStatus">Download videos to this device. After that, they play with no connection.</p>';
    document.getElementById("offlineEn").onclick = function () { run(["en"]); };
    document.getElementById("offlineEs").onclick = function () { run(["es"]); };
    document.getElementById("offlineBoth").onclick = function () { run(["en", "es"]); };
    document.getElementById("offlineResume").onclick = function () { paused = false; run(window.__haniOfflineLangs || ["en", "es"]); };
    document.getElementById("offlineUpdate").onclick = function () { run(window.__haniOfflineLangs || ["en", "es"]); };
    var remember = run;
    run = function (langs) {
      window.__haniOfflineLangs = langs;
      return remember(langs);
    };
    load().then(function () {
      hideUnshipped();
      var version = HaniMedia.manifest() && HaniMedia.manifest().version;
      return metaGet("manifest-version").then(function (stored) {
        if (stored && version && stored !== version) {
          var update = document.getElementById("offlineUpdate");
          if (update) update.hidden = false;
        }
        return paintMarks(version);
      });
    }).catch(function () {});
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", mount);
  else mount();
  window.HaniOffline = { mount: mount, paintMarks: paintMarks };
})();

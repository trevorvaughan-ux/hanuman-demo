/* Playback URLs come from media/board-media.json.
   bases[0] is primary. Later bases are mirrors. Each file lists path
   prefixes in try-order. A 4xx moves on. A timeout or 5xx retries with
   backoff, then moves on. Logging never waits on this file. */
(function () {
  var MANIFEST_URL = "media/board-media.json";
  var OFFLINE_CACHE = "hani-offline";
  var AUTO_CACHE = "hani-media-v1";
  var manifest = null;
  var loading = null;

  function joinUrl(base, prefix, filename) {
    var parts = [String(base).replace(/\/+$/, "")];
    if (prefix) parts.push(String(prefix).replace(/^\/+|\/+$/g, ""));
    parts.push(String(filename).replace(/^\/+/, ""));
    return parts.join("/");
  }

  function candidates(block, bases, kind) {
    if (!block) return [];
    var filename = kind === "vtt" ? block.vtt : block.file;
    if (!filename) return [];
    var urls = [];
    var paths = block.paths || [""];
    var extras = kind === "vtt" ? (block.vttFallbacks || []) : (block.fileFallbacks || []);
    (bases || []).forEach(function (base) {
      paths.forEach(function (prefix) {
        urls.push(joinUrl(base, prefix, filename));
      });
      extras.forEach(function (relative) {
        urls.push(joinUrl(base, "", relative));
      });
    });
    var local = kind === "vtt" ? block.vttLocal : block.local;
    if (local) urls.push(local);
    return urls;
  }

  function load() {
    if (manifest) return Promise.resolve(manifest);
    if (loading) return loading;
    loading = fetch(MANIFEST_URL, { cache: "no-cache" })
      .then(function (response) { return response.ok ? response.json() : null; })
      .then(function (doc) { manifest = doc; return doc; })
      .catch(function () { manifest = null; return null; });
    return loading;
  }

  function blockFor(id, lang) {
    var tools = (manifest && manifest.tools) || [];
    for (var i = 0; i < tools.length; i++) {
      if (tools[i].id === id) return tools[i][lang] || null;
    }
    return null;
  }

  function pairsFor(item) {
    var lang = item && item.__lang === "ES" ? "es" : "en";
    var block = blockFor(item && item.id, lang);
    var bases = (manifest && manifest.bases) || [];
    var videos = candidates(block, bases, "file");
    var vtts = candidates(block, bases, "vtt");
    var fallbackVideo = item ? (lang === "es" ? item.videoEs : item.video) : "";
    var fallbackVtt = item ? (lang === "es" ? item.vttEs : item.vtt) : "";
    if (fallbackVideo && videos.indexOf(fallbackVideo) === -1) videos.push(fallbackVideo);
    if (fallbackVtt && vtts.indexOf(fallbackVtt) === -1) vtts.push(fallbackVtt);
    return videos.map(function (video, index) {
      return { video: video, vtt: vtts[index] || vtts[0] || "" };
    });
  }

  function cacheHas(url) {
    if (!window.caches || !url) return Promise.resolve(false);
    return caches.keys().then(function (names) {
      var wanted = names.filter(function (name) {
        return name === OFFLINE_CACHE || name === AUTO_CACHE;
      });
      return wanted.reduce(function (chain, name) {
        return chain.then(function (found) {
          if (found) return true;
          return caches.open(name).then(function (cache) {
            return cache.match(url).then(function (hit) { return !!hit; });
          });
        });
      }, Promise.resolve(false));
    }).catch(function () { return false; });
  }

  function headStatus(url) {
    if (!/^https?:/i.test(url)) {
      return fetch(url, { method: "HEAD" }).then(function (r) { return r.status; }).catch(function () { return 0; });
    }
    return fetch(url, { method: "HEAD", cache: "no-store" })
      .then(function (response) { return response.status; })
      .catch(function () { return 0; });
  }

  function sleep(ms) {
    return new Promise(function (resolve) { setTimeout(resolve, ms); });
  }

  function tryPlay(video, pair, timeoutMs) {
    return new Promise(function (resolve) {
      var settled = false;
      function finish(ok) {
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        video.removeEventListener("loadeddata", onLoad);
        video.removeEventListener("error", onErr);
        resolve(ok);
      }
      function onLoad() { finish(true); }
      function onErr() { finish(false); }
      var timer = setTimeout(function () { finish(false); }, timeoutMs);
      video.addEventListener("loadeddata", onLoad);
      video.addEventListener("error", onErr);
      while (video.firstChild) video.removeChild(video.firstChild);
      if (pair.vtt) {
        var track = document.createElement("track");
        track.kind = "captions";
        track.src = pair.vtt;
        track.default = true;
        track.srclang = /[-_]ES\.vtt$/i.test(pair.vtt) ? "es" : "en";
        track.label = track.srclang === "es" ? "Español" : "English";
        video.appendChild(track);
      }
      try { video.currentTime = 0; } catch (err) { /* a fresh src has no seek yet */ }
      video.src = pair.video;
      var started = video.play();
      if (started && started.catch) started.catch(function () { /* a gesture block is not a bad file */ });
    });
  }

  function playPair(video, pair, status) {
    var attempt = 0;
    function once() {
      return tryPlay(video, pair, 12000).then(function (ok) {
        if (ok) return true;
        var retryable = status === 0 || status >= 500 || status === 200;
        attempt += 1;
        if (retryable && attempt < 2) return sleep(400 * Math.pow(2, attempt)).then(once);
        return false;
      });
    }
    return once();
  }

  function toolRecord(id) {
    var tools = (manifest && manifest.tools) || [];
    for (var i = 0; i < tools.length; i++) {
      if (tools[i].id === id) return tools[i];
    }
    return null;
  }

  function play(opts) {
    var video = opts.video;
    var item = opts.item;
    video.crossOrigin = "anonymous";
    video.playsInline = true;
    video.setAttribute("playsinline", "");
    video.setAttribute("webkit-playsinline", "");
    video.preload = "auto";
    if (item && item.img) video.poster = item.img;
    return load().then(function () {
      var record = toolRecord(item && item.id);
      if (record && record.hidden) return null;
      if (opts.showStage) opts.showStage();
      if (opts.langBar) opts.langBar(item);
      if (opts.hideNote) opts.hideNote();
      var pairs = pairsFor(item);
      if (!pairs.length && opts.fallbackSrc) pairs = [{ video: opts.fallbackSrc, vtt: "" }];
      var index = 0;
      function next() {
        if (index >= pairs.length) {
          if (opts.showNote) opts.showNote("This video did not load. Check the connection and try again.", false);
          return null;
        }
        var pair = pairs[index];
        return cacheHas(pair.video).then(function (hit) {
          if (hit) {
            return playPair(video, pair, 200).then(function (ok) {
              if (ok) { if (opts.hideNote) opts.hideNote(); return null; }
              index += 1;
              return next();
            });
          }
          return headStatus(pair.video).then(function (status) {
            if (status >= 400 && status < 500) {
              index += 1;
              return next();
            }
            return playPair(video, pair, status).then(function (ok) {
              if (ok) { if (opts.hideNote) opts.hideNote(); return null; }
              index += 1;
              return next();
            });
          });
        });
      }
      return next();
    }).catch(function () {
      if (opts.showNote) opts.showNote("This video did not load. Check the connection and try again.", false);
    });
  }

  window.HaniMedia = {
    load: load,
    manifest: function () { return manifest; },
    pairsFor: pairsFor,
    play: play,
    joinUrl: joinUrl,
    urlsFor: function (block, kind) {
      return candidates(block, (manifest && manifest.bases) || [], kind);
    }
  };
  load();
})();

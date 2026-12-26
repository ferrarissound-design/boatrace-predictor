// ページ本体はキャッシュ優先（裏で取り直して次回から新しい版に）、data/*.json はネットワーク優先
const VERSION = "v34";
const SHELL = ["./", "index.html", "style.css", "app.js", "manifest.webmanifest",
  "icons/icon-192.png", "icons/icon-512.png", "icons/apple-touch-icon.png"];
// 同じ GitHub Pages 配下の別アプリと Cache Storage を共有する。管理対象はこのスコープだけ。
const PREFIX = "boatrace:" + self.registration.scope + ":";
const SHELL_CACHE = PREFIX + "shell-" + VERSION;
const DATA_CACHE = PREFIX + "data";
const HISTORY = self.registration.scope + "data/history/";
const INDEX = HISTORY + "index.json";
const PENDING = INDEX + "?pending";
const monthURL = (m, version) => HISTORY + m + ".json?version=" + version;
const monthOf = url => new URL(url).pathname.match(/\/history\/(\d{4}-\d{2})\.json$/)?.[1];

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(SHELL_CACHE).then((c) => c.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (e) => {
  e.waitUntil(caches.keys().then((ks) => Promise.all(
    ks.filter((k) => k.startsWith(PREFIX + "shell-") && k !== SHELL_CACHE).map((k) => caches.delete(k))
  )).then(() => self.clients.claim()));
});

// 月別の内容は版ごとに保存。すべて揃った時だけ、オフライン用の目録を一度に切り替える。
async function commitHistory(cache, index, response) {
  const required = new Set(index.months.map(m => monthURL(m, index.month_versions[m])));
  const keys = await cache.keys();
  const saved = new Set(keys.map(req => req.url));
  if ([...required].some(url => !saved.has(url))) return;
  await cache.put(INDEX, response);
  await cache.delete(PENDING);
  await Promise.all(keys.filter(req => monthOf(req.url) && !required.has(req.url)).map(req => cache.delete(req)));
}

async function offlineData(request) {
  const cache = await caches.open(DATA_CACHE);
  const month = monthOf(request.url);
  if (month) {
    const response = await cache.match(INDEX);
    const version = response && (await response.json()).month_versions?.[month];
    if (version) {
      const hit = await cache.match(monthURL(month, version));
      if (hit) return hit;
    }
  }
  return cache.match(request);  // 旧版の SW は月別ファイルも元の URL に保存していた。
}

// 複数タブと初回の受け渡しを直列化。遅い応答で締切や成績を巻き戻さない。
let writing = Promise.resolve();
function enqueue(request, response) {
  writing = writing.then(() => saveData(request, response)).catch(() => {});
  return writing;
}
async function saveData(request, response) {
  const cache = await caches.open(DATA_CACHE);
  const month = monthOf(request.url);
  if (month) {
    const pending = await cache.match(PENDING);
    const index = pending || await cache.match(INDEX);
    const meta = index && await index.clone().json();
    const version = meta?.month_versions?.[month];
    if (version) {
      const digest = await crypto.subtle.digest("SHA-256", await response.clone().arrayBuffer());
      const actual = Array.from(new Uint8Array(digest), x => x.toString(16).padStart(2,"0")).join("");
      if (actual !== version) return;
      if (meta.months?.includes(month)) {
        const key = monthURL(month, version);
        if (!await cache.match(key)) {
          const data = await response.clone().json();
          if (data?.month !== month || !data.days) return;
          await cache.put(key, response);
        }
        if (pending) await commitHistory(cache, meta, pending);
        return;
      }
    }
  }
  const isIndex = request.url === INDEX;
  const pending = isIndex && await cache.match(PENDING);
  const previous = pending || await cache.match(request);
  if (previous && response.headers.get("ETag") && response.headers.get("ETag") === previous.headers.get("ETag")) return;
  if (previous && /\/(today|history\/index)\.json$/.test(new URL(request.url).pathname)) {
    const stamp = d => Date.parse(d.attempted_at || d.fetched_at || d.updated_at);
    const old = await previous.clone().json();
    const next = await response.clone().json();
    if ((next.target_date || next.date) < (old.target_date || old.date) ||
        (Number.isFinite(stamp(old)) && !(stamp(next) >= stamp(old)))) {
      // 新しいタブでも前回確定した締切を巻き戻さない。
      return new Response(previous.body, {headers: {
        "Content-Type":"application/json", "X-Older-Response":"1"
      }});
    }
  }
  if (isIndex) {
    const index = await response.clone().json();
    if (Array.isArray(index.months) && index.months.every(m => index.month_versions?.[m])) {
      await cache.put(PENDING, response.clone());
      await commitHistory(cache, index, response);
      return;
    }
    // 版の欠けた目録が届いても、照合済みの一式を壊さない。
    if (previous && (await previous.clone().json()).month_versions) return;
  }
  await cache.put(request, response);
}

self.addEventListener("message", (e) => {
  const {type, path, bytes} = e.data || {};
  if (type !== "first-load" || !e.source?.url?.startsWith(self.registration.scope) ||
      !/^data\/(today|history\/(index|\d{4}-\d{2}))\.json$/.test(path) || !(bytes instanceof ArrayBuffer)) return;
  e.waitUntil(enqueue(new Request(self.registration.scope + path),
    new Response(bytes, {headers:{"Content-Type":"application/json"}})));
});

self.addEventListener("fetch", (e) => {
  const url = new URL(e.request.url);
  if (e.request.method !== "GET" || !url.href.startsWith(self.registration.scope)) return;
  if (url.href.startsWith(self.registration.scope + "data/")) {
    let saved;
    const net = fetch(e.request).then(res => {
      if (!res.ok) return res;
      saved = enqueue(e.request, res.clone());
      if (/\/(today|history\/index)\.json$/.test(url.pathname)) {
        return saved.then(newer => newer || res);
      }
      return res;
    });
    e.waitUntil(net.then(() => saved).catch(() => {}));
    e.respondWith(net.catch(async () => {
      await writing;
      const hit = await offlineData(e.request);
      if (!hit) return Response.error();
      return new Response(hit.body, { headers: {
        "Content-Type": "application/json", "X-Offline": "1"
      } });
    }));
    return;
  }
  // キャッシュがあればそれを返し、同時にネットワークから取り直してキャッシュを更新する
  const cache = caches.open(SHELL_CACHE);
  const net = fetch(e.request);
  e.waitUntil(net.then(res => {
    if (!res.ok) return;
    const copy = res.clone();
    return cache.then(c => c.put(e.request, copy));
  }).catch(() => {}));
  e.respondWith(cache.then(c => c.match(e.request, { ignoreSearch: true })).then(hit => hit || net));
});

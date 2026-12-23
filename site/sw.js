// ページ本体はキャッシュ優先（裏で取り直して次回から新しい版に）、data/*.json はネットワーク優先
const VERSION = "v32";
const SHELL = ["./", "index.html", "style.css", "app.js", "manifest.webmanifest",
  "icons/icon-192.png", "icons/icon-512.png", "icons/apple-touch-icon.png"];
// 同じ GitHub Pages 配下の別アプリと Cache Storage を共有する。管理対象はこのスコープだけ。
const PREFIX = "boatrace:" + self.registration.scope + ":";
const SHELL_CACHE = PREFIX + "shell-" + VERSION;
const DATA_CACHE = PREFIX + "data";

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(SHELL_CACHE).then((c) => c.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (e) => {
  e.waitUntil(caches.keys().then((ks) => Promise.all(
    ks.filter((k) => k.startsWith(PREFIX + "shell-") && k !== SHELL_CACHE).map((k) => caches.delete(k))
  )).then(() => self.clients.claim()));
});

// 複数タブからの保存を直列化。通信の遅いタブが古い締切を保存し直すのを防ぐ。
let writing = Promise.resolve();
async function saveData(request, response) {
  const cache = await caches.open(DATA_CACHE);
  const previous = await cache.match(request);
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
  await cache.put(request, response);
}

self.addEventListener("fetch", (e) => {
  const url = new URL(e.request.url);
  if (e.request.method !== "GET" || !url.href.startsWith(self.registration.scope)) return;
  if (url.href.startsWith(self.registration.scope + "data/")) {
    let saved;
    const net = fetch(e.request).then(res => {
      if (!res.ok) return res;
      const copy = res.clone();
      saved = writing = writing.then(() => saveData(e.request, copy)).catch(() => {});
      if (/\/(today|history\/index)\.json$/.test(url.pathname)) {
        return saved.then(newer => newer || res);
      }
      return res;
    });
    e.waitUntil(net.then(() => saved).catch(() => {}));
    e.respondWith(net.catch(async () => {
      const hit = await (await caches.open(DATA_CACHE)).match(e.request);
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

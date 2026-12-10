// ページ本体はキャッシュ優先（裏で取り直して次回から新しい版に）、data/*.json はネットワーク優先
const VERSION = "v10";
const SHELL = ["./", "index.html", "style.css", "app.js", "manifest.webmanifest",
  "icons/icon-192.png", "icons/icon-512.png", "icons/apple-touch-icon.png"];
const SHELL_CACHE = "shell-" + VERSION;

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(SHELL_CACHE).then((c) => c.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (e) => {
  e.waitUntil(caches.keys().then((ks) => Promise.all(
    ks.filter((k) => k !== SHELL_CACHE && k !== "data").map((k) => caches.delete(k))
  )).then(() => self.clients.claim()));
});

self.addEventListener("fetch", (e) => {
  const url = new URL(e.request.url);
  if (e.request.method !== "GET" || url.origin !== location.origin) return;
  if (url.pathname.includes("/data/")) {
    e.respondWith((async () => {
      let res;
      try { res = await fetch(e.request); } catch { /* Try the saved JSON below. */ }
      if (res?.ok) {
        const copy = res.clone();
        // A failed cache write should not hide a valid network response.
        e.waitUntil(caches.open("data").then((c) => c.put(e.request, copy)).catch(() => {}));
        return res;
      }
      if (res && res.status < 500) return res;
      const hit = await caches.match(e.request).catch(() => null);
      if (!hit) return res ?? Response.error();
      const headers = new Headers(hit.headers);
      headers.set("X-Offline", "1");
      return new Response(hit.body, { headers });
    })());
    return;
  }
  // キャッシュがあればそれを返し、同時にネットワークから取り直してキャッシュを更新する
  e.respondWith(caches.open(SHELL_CACHE).then((c) => c.match(e.request, { ignoreSearch: true }).then((hit) => {
    const net = fetch(e.request).then((res) => {
      if (res.ok) c.put(e.request, res.clone());
      return res;
    });
    if (hit) {
      e.waitUntil(net.catch(() => {}));
      return hit;
    }
    return net;
  })));
});

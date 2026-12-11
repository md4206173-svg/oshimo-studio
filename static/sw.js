const C = "oshimo-v1";
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (e) => e.waitUntil(self.clients.claim()));
self.addEventListener("fetch", (e) => {
  const req = e.request;
  if (req.method !== "GET" || !req.url.startsWith(self.location.origin)) return;
  if (req.url.includes("/api/status/")) return; // never cache live status
  e.respondWith(
    fetch(req).then((r) => {
      if (r.ok && (req.url.includes("/static/") || req.url.endsWith("/") || req.url.endsWith(".mp4"))) {
        const clone = r.clone();
        caches.open(C).then((c) => c.put(req, clone)).catch(() => {});
      }
      return r;
    }).catch(() => caches.match(req))
  );
});

// The worker phones ran before shells were saved per release (VERSION jobtracker-v34).
// shell-release.cjs fills in the current SHELL to test the change-over and back.
// Fresh shell when reachable, cached shell when offline. Authenticated data is
// never cached here: the app maintains an explicit mirror and queued edits, so
// a stale /api/context cannot masquerade as a live timer response.
const VERSION = "jobtracker-v34";
const SHELL = [];

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(VERSION).then((cache) => cache.addAll(SHELL)).then(() => self.skipWaiting()));
});
self.addEventListener("activate", (event) => {
  event.waitUntil(caches.keys().then((names) => Promise.all(
    names.filter((name) => name.startsWith("jobtracker-") && name !== VERSION)
      .map((name) => caches.delete(name)),
  )).then(() => self.clients.claim()));
});

self.addEventListener("fetch", (event) => {
  const { request } = event;
  if (request.method !== "GET") return;
  const url = new URL(request.url);
  if (url.origin !== self.location.origin || !SHELL.includes(url.pathname)) return;
  event.respondWith((async () => {
    const cache = await caches.open(VERSION);
    // Resolve navigation with query strings to its exact profile shell. Never
    // fall back from one app to the complete browser app or the other product.
    const cached = await cache.match(request) || await cache.match(url.pathname);
    const controller = new AbortController();
    // A saved shell should not wait for an unreachable tailnet connection to
    // time out. Only use a deadline when we have a usable cached copy.
    const timeout = cached ? setTimeout(() => controller.abort(), 2000) : null;
    try {
      const response = await fetch(request, { signal: controller.signal, cache: "no-cache", redirect: "error" });
      if (response.ok) {
        try { await cache.put(request, response.clone()); } catch { /* cache is optional */ }
      }
      return response;
    } catch (err) {
      if (cached) return cached;
      throw err;
    } finally {
      if (timeout) clearTimeout(timeout);
    }
  })());
});

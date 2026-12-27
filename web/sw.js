// Fresh shell when reachable, cached shell when offline. Authenticated data is
// never cached here: the app maintains an explicit mirror and queued edits, so
// a stale /api/context cannot masquerade as a live timer response.
// The server fills in a hash of the web files and a digest per path when it starts
// (server/app.py). Without them every file asks the network first.
const VERSION = "jobtracker-source";
const DIGESTS = {};
const NAMED = "/" in DIGESTS;
const SHELL = [
  "/",
  "/index.html",
  "/legacy.js",
  "/phone/",
  "/phone/index.html",
  "/phone/styles.css",
  "/phone/weight/",
  "/phone/weight/index.html",
  "/phone/weight/manifest.webmanifest",
  "/phone/jobtracker/",
  "/phone/jobtracker/index.html",
  "/phone/jobtracker/manifest.webmanifest",
  "/api.js",
  "/app.js",
  "/data/api.js",
  "/data/actions.js",
  "/data/credentials.js",
  "/data/errors.js",
  "/data/mirror.js",
  "/data/outbox.js",
  "/data/sync-status.js",
  "/data/projection.js",
  "/data/transport.js",
  "/features/goals/index.js",
  "/features/goals/styles.css",
  "/features/graphs/agenda-time.js",
  "/features/graphs/index.js",
  "/features/graphs/styles.css",
  "/features/sessions/index.js",
  "/features/sessions/duration.js",
  "/features/sessions/duration-picker.js",
  "/features/sessions/styles.css",
  "/features/settings/index.js",
  "/features/settings/styles.css",
  "/features/subjects/index.js",
  "/features/subjects/styles.css",
  "/features/templates.js",
  "/features/weight/index.js",
  "/features/weight/chart.js",
  "/features/weight/math.js",
  "/features/weight/picker.js",
  "/features/weight/projection.js",
  "/features/weight/styles.css",
  "/shared/banner.js",
  "/shared/undo.js",
  "/shared/dom.js",
  "/shared/format.js",
  "/shared/fullscreen.css",
  "/shared/fullscreen.js",
  "/shared/ids.js",
  "/shared/order-controls.js",
  "/shared/sheet.js",
  "/shared/storage.js",
  "/shared/profile.js",
  "/shared/time.js",
  "/styles/controls.css",
  "/styles/shell.css",
  "/styles/tokens.css",
  "/styles.css",
  "/weight.js",
  "/manifest.webmanifest",
  "/icons/cutout-touch.png",
  "/icons/cutout.png",
  "/icons/cutout.svg",
  "/icons/weight.png",
  "/icons/weight-touch.png",
  "/icons/weight.svg",
];

// The version each page heard at its start, null without an answer. A page that is
// not in here, for instance after a restart of the worker, asks for every file.
const pages = new Map();

async function askVersion() {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 2000);
  try {
    const response = await fetch("/sw.js", { signal: controller.signal, cache: "no-store" });
    return (await response.text()).match(/const VERSION = "([^"]+)"/)?.[1];
  } finally { clearTimeout(timeout); }
}

// A saved file stays for a whole release, so only the bytes of this release are saved,
// and only with a type the browser accepts: it refuses a module that is sent as text.
const TYPES = { js: "javascript", css: "css", html: "html" };
async function belongs(path, response) {
  if (!NAMED || !response.ok) return response.ok;
  const type = TYPES[path.endsWith("/") ? "html" : path.split(".").pop()] ?? "";
  if (!response.headers.get("Content-Type")?.includes(type)) return false;
  const digest = await crypto.subtle.digest("SHA-256", await response.clone().arrayBuffer());
  return DIGESTS[path] === Array.from(new Uint8Array(digest, 0, 8), (byte) => byte.toString(16).padStart(2, "0")).join("");
}

self.addEventListener("install", (event) => {
  event.waitUntil((async () => {
    const files = await Promise.all(SHELL.map(async (path) => {
      const response = await fetch(path, { cache: "no-cache", redirect: "error" });
      if (!await belongs(path, response)) throw new Error(`Unexpected answer for ${path}`);
      return response;
    }));
    const cache = await caches.open(VERSION);
    await Promise.all(files.map((response, index) => cache.put(SHELL[index], response))).catch(async (error) => {
      await caches.delete(VERSION);
      throw error;
    });
    await self.skipWaiting();
  })());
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
  if (request.headers.has("Range") || request.headers.has("Authorization")) return;
  event.respondWith((async () => {
    const cache = await caches.open(VERSION);
    // Resolve navigation with query strings to its exact profile shell. Never
    // fall back from one app to the complete browser app or the other product.
    const cached = await cache.match(url.pathname);
    let version = pages.get(event.clientId);
    if (NAMED && request.mode === "navigate") {
      version = await askVersion().catch(() => null);
      pages.set(event.resultingClientId, version);
    }
    if (cached && (version === VERSION || version === null)) return cached;
    const controller = new AbortController();
    // A saved shell should not wait for an unreachable tailnet connection to
    // time out. Only use a deadline when we have a usable cached copy.
    const timeout = cached ? setTimeout(() => controller.abort(), 2000) : null;
    try {
      const response = await fetch(request, { signal: controller.signal, cache: "no-cache", redirect: "error" });
      if (version === VERSION || !NAMED) {
        try { if (await belongs(url.pathname, response)) await cache.put(url.pathname, response.clone()); } catch { /* cache is optional */ }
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

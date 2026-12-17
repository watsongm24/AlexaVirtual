// sw.js - BookNest's service worker (makes the app installable and lets it
// open without a connection).
//
// What it caches: ONLY the app's own code and icons (the "shell").
// What it never caches: anything under /api/ (your books), customer links
// (/i/, /c/), invoices, statements, login, backups. Those always go to the
// server, so no financial data is stored by the browser for offline use.
//
// Strategy: "network first". We always try the server, so you get the newest
// code; the cached copy is only used when the server can't be reached.

const CACHE = "booknest-shell-v1";
const SHELL = ["/", "/static/style.css", "/static/app.js", "/static/icon.svg", "/static/icon-192.png"];

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL)).catch(() => {}));
  self.skipWaiting();                    // use the new worker straight away
});

self.addEventListener("activate", (event) => {
  // Delete caches from older versions of this file
  event.waitUntil(caches.keys().then((keys) =>
    Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k)))));
  self.clients.claim();
});

const isShell = (url) => url.origin === location.origin &&
  (url.pathname === "/" || (url.pathname.startsWith("/static/") && !url.pathname.endsWith(".webmanifest")));

self.addEventListener("fetch", (event) => {
  const req = event.request;
  const url = new URL(req.url);
  if (req.method !== "GET" || !isShell(url)) return;   // let the browser handle everything else normally
  event.respondWith(
    fetch(req).then((res) => {
      // Only keep normal, successful answers (not a redirect to /login)
      if (res.ok && !res.redirected && res.type === "basic") {
        const copy = res.clone();
        caches.open(CACHE).then((c) => c.put(req, copy));
      }
      return res;
    }).catch(async () => (await caches.match(req)) ||
      new Response("BookNest is offline. Check your connection and try again.",
                   { status: 503, headers: { "Content-Type": "text/plain" } }))
  );
});

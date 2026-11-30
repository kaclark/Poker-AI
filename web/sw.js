const CACHE = "poker-ai-v5";
const PYODIDE_BASE = "https://cdn.jsdelivr.net/pyodide/v314.0.8/full/";
const PYODIDE_FILES = ["pyodide.mjs", "pyodide-lock.json", "python_stdlib.zip",
  "pyodide.asm.wasm", "pyodide.asm.mjs"];
const LOCAL_FILES = ["./", "./index.html", "./style.css?v=6", "./app.js?v=2",
  "./arena.html", "./arena.css?v=2", "./arena.js?v=2",
  "./worker.js", "./manifest.webmanifest", "./icon-192.png", "./icon-512.png",
  "./manifest.json", "./runtime/poker.py", "./runtime/model_io.py",
  "./runtime/browser_game.py", "./runtime/neat.zip"];

self.addEventListener("install", (event) => {
  event.waitUntil((async () => {
    const cache = await caches.open(CACHE);
    await cache.addAll(LOCAL_FILES);
    const manifest = await (await cache.match("./manifest.json")).json();
    await cache.addAll(manifest.models.map(({ url }) => new URL(url, self.registration.scope).href));
    // A failed CDN request should not prevent the app from being installed.
    await Promise.allSettled(PYODIDE_FILES.map((file) => cache.add(PYODIDE_BASE + file)));
    await self.skipWaiting();
  })());
});

self.addEventListener("activate", (event) => {
  event.waitUntil((async () => {
    await Promise.all((await caches.keys()).filter((key) => key !== CACHE)
      .map((key) => caches.delete(key)));
    await self.clients.claim();
  })());
});

self.addEventListener("fetch", (event) => {
  const request = event.request;
  const url = new URL(request.url);
  if (request.method !== "GET" || url.pathname.startsWith("/api/") ||
      (url.origin !== self.location.origin && !url.href.startsWith(PYODIDE_BASE))) return;
  event.respondWith((async () => {
    const cache = await caches.open(CACHE);
    if (request.mode === "navigate") {
      try {
        const response = await fetch(request);
        if (response.ok) await cache.put(request, response.clone());
        return response;
      } catch {
        return (await cache.match(request)) || (await cache.match("./index.html"));
      }
    }
    const cached = await cache.match(request);
    if (cached) return cached;
    const response = await fetch(request);
    if (response.ok) event.waitUntil(cache.put(request, response.clone()));
    return response;
  })());
});

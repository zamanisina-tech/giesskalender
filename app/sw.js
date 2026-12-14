// Service worker: offline app shell + notification clicks. Same-origin only.
const VERSION = 'v10';
// Bump together with tools/fetch_vendor.py when the model or runtime changes (stale-model guard).
const ASSET_VERSION = 'tjs-3.0.2+clip-b16-342fdf2';
const SHELL = ['./', 'index.html', 'css/app.css', 'js/app.js', 'js/store.js', 'js/schedule.js', 'js/classifier.js', 'js/reminders.js', 'js/jpeg.js',
  'data/plants.json', 'data/text-embeddings.json', 'data/prototypes.json', 'data/match-center.json', 'manifest.webmanifest',
  'icons/icon-192.png', 'icons/apple-touch-icon.png'];
// Cache names are namespaced by scope so other apps on the same origin (e.g. *.github.io) are never touched.
const PREFIX = `giesskalender:${self.registration.scope}:`;
const SHELL_CACHE = `${PREFIX}shell-${VERSION}`;
const MODEL_CACHE = `${PREFIX}assets-${ASSET_VERSION}`;
const SCOPE_PATH = new URL(self.registration.scope).pathname;
const SHELL_PATHS = new Set(SHELL.map((p) => new URL(p, self.registration.scope).pathname));

self.addEventListener('install', (e) => {
  e.waitUntil(caches.open(SHELL_CACHE).then((c) => c.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener('activate', (e) => {
  e.waitUntil((async () => {
    for (const k of await caches.keys()) {
      if (k.startsWith(PREFIX) && k !== SHELL_CACHE && k !== MODEL_CACHE) await caches.delete(k);
    }
    const c = await caches.open(SHELL_CACHE);
    for (const req of await c.keys()) {
      const u = new URL(req.url);
      if (u.origin !== self.location.origin || !SHELL_PATHS.has(u.pathname) || u.search) {
        await c.delete(req);
      }
    }
    await self.clients.claim();
  })());
});

self.addEventListener('fetch', (e) => {
  const url = new URL(e.request.url);
  if (e.request.method !== 'GET' || url.origin !== self.location.origin || !url.pathname.startsWith(SCOPE_PATH)) return;
  const rel = url.pathname.slice(SCOPE_PATH.length);
  if (rel.startsWith('models/') || rel.startsWith('vendor/')) {
    // large immutable assets: cache-first, versioned together
    e.respondWith((async () => {
      const c = await caches.open(MODEL_CACHE);
      const hit = await c.match(e.request);
      if (hit) return hit;
      const res = await fetch(e.request);
      if (res.status === 200) e.waitUntil(c.put(e.request, res.clone()));
      return res;
    })());
    return;
  }
  // app shell: network-first (fresh updates), fall back to cache offline; only cache known SHELL paths without query strings
  const isShell = SHELL_PATHS.has(url.pathname);
  const shellKey = new URL(url.pathname, self.location.origin).href;
  e.respondWith((async () => {
    try {
      const res = await fetch(e.request);
      if (res.status === 200 && isShell && !url.search) {
        const copy = res.clone();
        e.waitUntil(caches.open(SHELL_CACHE).then((c) => c.put(shellKey, copy)));
      }
      return res;
    } catch (err) {
      const c = await caches.open(SHELL_CACHE);
      const hit = isShell ? await c.match(shellKey) : null;
      if (hit) return hit;
      // only page navigations get the HTML fallback – never a script/JSON/image request
      if (e.request.mode === 'navigate') return (await c.match('index.html')) || Response.error();
      return Response.error();
    }
  })());
});

self.addEventListener('notificationclick', (e) => {
  e.notification.close();
  e.waitUntil((async () => {
    const all = await self.clients.matchAll({ type: 'window', includeUncontrolled: true });
    const ours = all.find((c) => c.url.startsWith(self.registration.scope)); // never focus an unrelated tab
    if (ours) return ours.focus();
    const url = new URL((e.notification.data && e.notification.data.url) || './', self.registration.scope);
    if (!url.href.startsWith(self.registration.scope)) return undefined; // only ever open our own app
    return self.clients.openWindow(url.href);
  })());
});

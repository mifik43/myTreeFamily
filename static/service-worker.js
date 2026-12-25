const CACHE_NAME = 'family-tree-v6';
const assets = ['/static/manifest.json', '/static/style.css', '/static/icons/tree.svg',
    '/static/vendor/bootstrap.min.css', '/static/vendor/bootstrap.bundle.min.js',
    '/static/vendor/vis-network.min.js', '/static/graph.js', '/static/graph_export.js', '/static/family-tree.css', '/static/family-tree.js', '/static/journeys.js', '/static/memories.js'];

self.addEventListener('install', event => {
    event.waitUntil(caches.open(CACHE_NAME).then(cache => cache.addAll(assets)));
});
self.addEventListener('activate', event => {
    event.waitUntil(caches.keys().then(keys => Promise.all(keys
        .filter(key => key.startsWith('family-tree-') && key !== CACHE_NAME)
        .map(key => caches.delete(key)))));
});
self.addEventListener('fetch', event => {
    const url = new URL(event.request.url);
    if (event.request.method !== 'GET' || url.origin !== self.location.origin ||
        !assets.includes(url.pathname)) return;
    event.respondWith(fetch(event.request).catch(() => caches.match(event.request)));
});

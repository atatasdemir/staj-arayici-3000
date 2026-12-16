const CACHE_NAME = "internhunt-v2";
const API_URL = "/api/listings";

self.addEventListener("install", (event) => {
  // Never pre-cache HTML pages: this worker is cache-first, so they would go stale.
  self.skipWaiting();
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) => {
      return cache.addAll([API_URL]);
    })
  );
});

self.addEventListener("fetch", (event) => {
  // Only cache GET requests for the API
  if (event.request.method !== "GET" || !event.request.url.startsWith(self.location.origin)) {
    return;
  }

  event.respondWith(
    caches.match(event.request).then((cachedResponse) => {
      if (cachedResponse) {
        return cachedResponse;
      }
      return fetch(event.request).then((networkResponse) => {
        // Cache API responses for 5 minutes
        if (event.request.url.startsWith(API_URL)) {
          const responseToCache = networkResponse.clone();
          caches.open(CACHE_NAME).then((cache) => {
            cache.put(event.request, responseToCache);
          });
        }
        return networkResponse;
      });
    })
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((cacheNames) => {
      return Promise.all(
        cacheNames.map((name) => {
          if (name !== CACHE_NAME) {
            return caches.delete(name);
          }
        })
      ).then(() => self.clients.claim());
    })
  );
});
/* Retired: the old browser offline mode of the collateral pages was replaced by the
 * CreditNexa Field app. Phones that installed the old service worker fetch this file
 * on their next visit; it deletes the old caches, unregisters itself and reloads the
 * open pages so they come straight from the server again. */
self.addEventListener('install', function () {
  self.skipWaiting();
});

self.addEventListener('activate', function (event) {
  event.waitUntil(
    caches.keys()
      .then(function (names) {
        return Promise.all(names.map(function (name) { return caches.delete(name); }));
      })
      .then(function () { return self.registration.unregister(); })
      .then(function () { return self.clients.matchAll({ type: 'window' }); })
      .then(function (clients) {
        clients.forEach(function (client) { client.navigate(client.url); });
      })
  );
});

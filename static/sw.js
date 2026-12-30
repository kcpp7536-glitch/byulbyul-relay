/* 별별딜리버리 서울용산본부 (팀브로) 콜 중계 허브 — Service Worker (PWA) */
const CACHE_NAME = 'byulbyul-relay-v3';
const SHELL = [
  '/',
  '/manifest.json',
  '/static/css/app.css?v=3',
  '/static/js/theme.js?v=1',
  '/static/js/common.js?v=2',
  '/static/img/logo-192.png',
  '/static/img/logo-512.png',
  '/static/img/favicon.png'
];

self.addEventListener('install', function (event) {
  event.waitUntil(
    caches.open(CACHE_NAME).then(function (cache) {
      return Promise.all(SHELL.map(function (url) {
        return cache.add(url).catch(function () { /* 개별 자원 실패는 무시 */ });
      }));
    }).then(function () { return self.skipWaiting(); })
  );
});

self.addEventListener('activate', function (event) {
  event.waitUntil(
    caches.keys().then(function (keys) {
      return Promise.all(keys.filter(function (k) { return k !== CACHE_NAME; })
        .map(function (k) { return caches.delete(k); }));
    }).then(function () { return self.clients.claim(); })
  );
});

self.addEventListener('fetch', function (event) {
  var req = event.request;
  if (req.method !== 'GET') return;
  var url;
  try { url = new URL(req.url); } catch (e) { return; }
  if (url.origin !== self.location.origin) return;
  if (url.pathname.indexOf('/api/') === 0) {
    // API는 항상 네트워크 우선 (캐시하지 않음)
    event.respondWith(fetch(req));
    return;
  }
  // 정적 자원·페이지: 네트워크 우선, 실패 시 캐시 → 앱 셸
  event.respondWith(
    fetch(req).then(function (res) {
      if (res && res.status === 200 && res.type === 'basic') {
        var copy = res.clone();
        caches.open(CACHE_NAME).then(function (cache) { cache.put(req, copy); });
      }
      return res;
    }).catch(function () {
      return caches.match(req).then(function (hit) {
        return hit || caches.match('/');
      });
    })
  );
});

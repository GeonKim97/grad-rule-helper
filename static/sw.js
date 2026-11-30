// 수원대학교 대학원 학사·입학 AI 어시스턴스 PWA 서비스 워커
// (API·인증 요청은 절대 캐시하지 않고, 앱 아이콘·기본 리소스만 가볍게 지원합니다)
const CACHE_NAME = "suwon-grad-ai-v1";
const STATIC_ASSETS = [
  "/manifest.json",
  "/static/suwon-logo.png",
  "/static/icon-192.png",
  "/static/icon-512.png",
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) => cache.addAll(STATIC_ASSETS)).catch(() => {})
  );
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k)))
    )
  );
  self.clients.claim();
});

self.addEventListener("fetch", (event) => {
  const url = new URL(event.request.url);
  // API 요청 및 POST/PUT 요청은 항상 최신 서버 응답 사용
  if (event.request.method !== "GET" || url.pathname.startsWith("/api/")) {
    return;
  }
  event.respondWith(
    fetch(event.request).catch(() => caches.match(event.request))
  );
});

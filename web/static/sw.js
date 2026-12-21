// Seatcast service worker: show every push (iOS drops subscriptions that don't), open HokieSPA on tap.
"use strict";

const FALLBACK = { title: "Seatcast", body: "A section you watch has opened. Register in HokieSPA.", url: "https://hokiespa.vt.edu/", tag: "seatcast" };

self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (event) => event.waitUntil(self.clients.claim()));

self.addEventListener("push", (event) => {
  let p = FALLBACK;
  try {
    const data = event.data ? event.data.json() : null;
    if (data && typeof data.title === "string") p = { ...FALLBACK, ...data };
  } catch { /* unreadable payload: still show something */ }
  event.waitUntil(self.registration.showNotification(p.title, {
    body: p.body,
    tag: p.tag,
    renotify: true,
    icon: "/static/icon-192.png",
    badge: "/static/icon-192.png",
    data: { url: p.url },
  }));
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const url = (event.notification.data && event.notification.data.url) || FALLBACK.url;
  let safe = FALLBACK.url;
  try {
    const u = new URL(url);
    if (u.origin === "https://hokiespa.vt.edu" || u.origin === self.location.origin) safe = u.href;
  } catch { /* not a URL: open the fallback */ }
  event.waitUntil(self.clients.openWindow(safe));
});

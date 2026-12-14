/* PrintFlow's service worker: the part that is awake when the tab is not.
 *
 * This is the whole reason a notification can reach a phone in a pocket. The
 * page is closed, the browser may be closed, and the operating system wakes
 * this file to show one notification and then puts it back to sleep.
 *
 * Deliberately almost empty. A service worker can also cache the application
 * and serve it offline, and this one does not: PrintFlow is a window onto a
 * database and a farm of machines, and a cached copy of it would show a shop
 * yesterday's orders with no sign that anything was stale. The cost of being
 * wrong about that is somebody printing a plate for an order that was
 * cancelled an hour ago. So the only job here is notifications.
 *
 * Served from the root so its scope covers the whole site. It is served with
 * no-cache, which is what a browser wants for this file — an out-of-date
 * service worker outlives several releases otherwise.
 */

// Take over as soon as a new version is installed rather than waiting for
// every tab to close. A shop leaves this page up on a monitor for weeks; a
// fixed service worker that waits for that tab to shut is a fix nobody gets.
self.addEventListener('install', () => self.skipWaiting())
self.addEventListener('activate', (event) => event.waitUntil(self.clients.claim()))

/* One notification arrived, encrypted to this device.
 *
 * The browser has already decrypted it by the time this runs — the private
 * key never left here, and the push service that relayed it could not read a
 * word. What is left is the JSON PrintFlow sent.
 */
self.addEventListener('push', (event) => {
  let message = {}
  try {
    message = event.data ? event.data.json() : {}
  } catch {
    // A push with a body this cannot parse is still a push: something
    // happened. Better a vague notification than a silent one.
    message = {}
  }

  const title = message.title || 'PrintFlow'
  const options = {
    body: message.body || 'Something on the farm needs you.',
    // `tag` is what stops a machine that faults on every poll from leaving a
    // column of identical cards on a lock screen: same tag, same slot, the
    // new one replaces the old.
    tag: message.tag || 'printflow',
    // …but it must still buzz. Replacing silently is right for a progress
    // update and wrong for "the nozzle is clogged", which is all this sends.
    renotify: true,
    icon: '/icon-192.png',
    badge: '/badge-72.png',
    timestamp: Date.now(),
    data: { url: message.url || '/' },
  }

  // waitUntil keeps the worker alive until the notification is actually on
  // screen. Without it the browser is free to kill it first, and the push
  // silently shows nothing.
  event.waitUntil(self.registration.showNotification(title, options))
})

/* Somebody tapped it.
 *
 * Focus the tab that is already open rather than opening a second one — a
 * shop that taps four notifications should not end up with four PrintFlow
 * tabs — and take it to the page the notification was about.
 */
self.addEventListener('notificationclick', (event) => {
  event.notification.close()
  const target = (event.notification.data && event.notification.data.url) || '/'

  event.waitUntil(
    self.clients.matchAll({ type: 'window', includeUncontrolled: true }).then((windows) => {
      for (const window of windows) {
        if (!('focus' in window)) continue
        // Same origin, so this is one of ours. Send it where the notification
        // points and bring it forward.
        if ('navigate' in window) {
          return window.navigate(new URL(target, self.location.origin).href).then((w) =>
            (w || window).focus(),
          )
        }
        return window.focus()
      }
      return self.clients.openWindow(new URL(target, self.location.origin).href)
    }),
  )
})

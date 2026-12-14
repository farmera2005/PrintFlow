/** Getting this browser subscribed, and the five ways it can decline.
 *
 *  Push is one of the few things in a web application where the browser, the
 *  operating system and the person all get a veto, and each refuses
 *  differently. A page that reports "could not enable notifications" for all
 *  of them leaves somebody with no idea whether to change a setting, install
 *  the app, or use a different browser. So every refusal here comes back with
 *  the one sentence that says what to do about it.
 */
import { api } from './api'

export type PushState =
  | 'ready'
  | 'off'
  /** This browser has no Push API at all — an old one, or a private window. */
  | 'unsupported'
  /** Safari on an iPhone, until PrintFlow is on the Home Screen. */
  | 'needs-install'
  /** Asked and refused. Only the person can undo this, in site settings. */
  | 'denied'

export type PushStatus = {
  state: PushState
  /** What to do about it, where there is something to do. */
  why: string | null
  /** The endpoint this browser is currently subscribed with, if any. */
  endpoint: string | null
}

/** Whether this looks like iOS, including an iPad pretending to be a Mac.
 *
 *  Needed because the advice differs: iOS is the one platform where the fix
 *  is "add it to the Home Screen" rather than a setting. Feature detection
 *  cannot answer this — Safari reports no Push API in a tab and a full one in
 *  an installed app, which is the same signal as an old browser. */
function isApplePhone(): boolean {
  if (typeof navigator === 'undefined') return false
  const ua = navigator.userAgent || ''
  return /iPad|iPhone|iPod/.test(ua) || (/Macintosh/.test(ua) && navigator.maxTouchPoints > 1)
}

/** Whether the page is running as an installed app rather than in a tab. */
export function isInstalled(): boolean {
  if (typeof window === 'undefined') return false
  return (
    window.matchMedia?.('(display-mode: standalone)').matches ||
    // Safari's own, which predates the standard one and is still what iOS sets.
    (window.navigator as unknown as { standalone?: boolean }).standalone === true
  )
}

export function supported(): boolean {
  return (
    typeof window !== 'undefined' &&
    'serviceWorker' in navigator &&
    'PushManager' in window &&
    'Notification' in window
  )
}

/** Where this browser stands, without asking it for anything.
 *
 *  Called on every visit to the Settings panel, so it must not trigger the
 *  permission prompt: a prompt somebody did not press a button to get is one
 *  they dismiss, and a dismissed prompt in some browsers is a permanent no.
 */
export async function status(): Promise<PushStatus> {
  if (!supported()) {
    if (isApplePhone() && !isInstalled()) {
      return {
        state: 'needs-install',
        why:
          'On an iPhone or iPad, Safari only delivers notifications to an installed app. ' +
          'Open the Share menu and choose "Add to Home Screen", then open PrintFlow from ' +
          'the icon and turn notifications on there.',
        endpoint: null,
      }
    }
    return {
      state: 'unsupported',
      why:
        'This browser cannot receive push notifications. A private window usually cannot ' +
        'either — try an ordinary window, or a current Chrome, Edge, Firefox or Safari.',
      endpoint: null,
    }
  }
  if (Notification.permission === 'denied') {
    return {
      state: 'denied',
      why:
        'Notifications are blocked for this site. The browser will not ask again, so this ' +
        'has to be changed in its own site settings — the padlock or the ⓘ beside the ' +
        'address — and then reload.',
      endpoint: null,
    }
  }
  const registration = await navigator.serviceWorker.getRegistration('/')
  const existing = await registration?.pushManager.getSubscription()
  return existing
    ? { state: 'ready', why: null, endpoint: existing.endpoint }
    : { state: 'off', why: null, endpoint: null }
}

/** base64url → the Uint8Array the Push API insists on for the server key. */
function keyBytes(base64url: string): Uint8Array {
  const padded = base64url.replace(/-/g, '+').replace(/_/g, '/')
  const raw = atob(padded + '='.repeat((4 - (padded.length % 4)) % 4))
  return Uint8Array.from(raw, (c) => c.charCodeAt(0))
}

/** Ask, subscribe, and tell the server — the whole thing, from a button press.
 *
 *  Only ever from a real click. Browsers increasingly refuse a permission
 *  prompt that did not come from one, and the ones that allow it hold it
 *  against the site.
 */
export async function enable(publicKey: string): Promise<PushStatus> {
  if (!supported()) return status()

  // Registered here rather than at start-up: a shop that never turns
  // notifications on should not be running a service worker at all.
  const registration = await navigator.serviceWorker.register('/sw.js', { scope: '/' })
  await navigator.serviceWorker.ready

  const permission = await Notification.requestPermission()
  if (permission !== 'granted') return status()

  // An existing subscription made against a *different* server key cannot be
  // used and cannot be re-keyed — it has to go first. That happens when an
  // instance is restored from a backup that predates its key pair.
  const existing = await registration.pushManager.getSubscription()
  if (existing) {
    const same = existing.options.applicationServerKey
    const wanted = keyBytes(publicKey)
    const matches =
      same instanceof ArrayBuffer &&
      new Uint8Array(same).length === wanted.length &&
      new Uint8Array(same).every((byte, i) => byte === wanted[i])
    if (!matches) await existing.unsubscribe()
  }

  const subscription =
    (await registration.pushManager.getSubscription()) ??
    (await registration.pushManager.subscribe({
      // Every browser requires this to be true and refuses a subscription
      // that reserves the right to send silent pushes.
      userVisibleOnly: true,
      applicationServerKey: keyBytes(publicKey) as BufferSource,
    }))

  await api.post('/api/notifications/devices', subscription.toJSON())
  return { state: 'ready', why: null, endpoint: subscription.endpoint }
}

/** Stop this browser receiving them, at both ends.
 *
 *  Both ends matter: dropping the server row alone leaves the browser holding
 *  a subscription it will never be sent to, and unsubscribing alone leaves a
 *  row the server fails against until the push service says it is gone.
 */
export async function disable(): Promise<PushStatus> {
  if (!supported()) return status()
  const registration = await navigator.serviceWorker.getRegistration('/')
  const subscription = await registration?.pushManager.getSubscription()
  if (subscription) {
    await api
      .post('/api/notifications/devices/remove', { endpoint: subscription.endpoint })
      .catch(() => undefined)
    await subscription.unsubscribe()
  }
  return { state: 'off', why: null, endpoint: null }
}

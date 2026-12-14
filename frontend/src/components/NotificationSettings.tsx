import { useCallback, useEffect, useState } from 'react'
import { api, errorMessage } from '../lib/api'
import { formatDateTime } from '../lib/format'
import * as push from '../lib/push'
import { Alert, Badge, Button, Card, Field, Spinner, cx, inputClass } from './ui'

/** Being told when nobody is looking at the screen.
 *
 *  The one feature in PrintFlow whose success cannot be inferred from the
 *  screen it is configured on. A switch set to on, a key pair generated and a
 *  subscription stored all look exactly the same whether or not a single
 *  notification will ever arrive — the browser, the operating system and the
 *  person each get a veto, and three of the five things that have to be true
 *  are outside this application entirely.
 *
 *  So this panel is built around proving it rather than claiming it: it says
 *  what this browser's actual state is, what to do about it in the words of
 *  whatever is refusing, and offers a test whose arrival is the only evidence
 *  that counts.
 */

type Settings = {
  enabled: boolean
  print_done: boolean
  trouble: boolean
  contact: string
  public_key: string | null
  devices: {
    endpoint: string
    label: string
    created_at: string
    last_sent_at: string | null
    last_error: string | null
    failures: number
  }[]
}

const contactInputClass = cx(inputClass.replace('w-full ', ''), 'w-72 py-1 text-sm')

export default function NotificationSettings() {
  const [data, setData] = useState<Settings | null>(null)
  const [here, setHere] = useState<push.PushStatus | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [said, setSaid] = useState<string | null>(null)

  const load = useCallback(async () => {
    try {
      const [config, state] = await Promise.all([
        api.get<Settings>('/api/notifications'),
        push.status(),
      ])
      setData(config)
      setHere(state)
      setError(null)
    } catch (err) {
      setError(errorMessage(err))
    }
  }, [])

  useEffect(() => {
    load()
  }, [load])

  const save = async (patch: Partial<Settings>) => {
    if (!data) return
    setBusy('save')
    setError(null)
    setSaid(null)
    try {
      const body = {
        enabled: data.enabled,
        print_done: data.print_done,
        trouble: data.trouble,
        contact: data.contact,
        ...patch,
      }
      setData(await api.put<Settings>('/api/notifications', body))
      setHere(await push.status())
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setBusy(null)
    }
  }

  /** Switching on is two separate things and both have to happen.
   *
   *  The shop decides PrintFlow may send; this browser decides it may
   *  receive. Doing them in one press is right — nobody thinks of them as two
   *  — but they fail separately, and the server one has to go first because
   *  the browser needs the key pair it generates. */
  const turnOn = async () => {
    setBusy('enable')
    setError(null)
    setSaid(null)
    try {
      const config = await api.put<Settings>('/api/notifications', {
        enabled: true,
        print_done: data?.print_done ?? true,
        trouble: data?.trouble ?? true,
        contact: data?.contact ?? '',
      })
      setData(config)
      if (config.public_key) setHere(await push.enable(config.public_key))
    } catch (err) {
      setError(errorMessage(err))
      setHere(await push.status())
    } finally {
      setBusy(null)
    }
  }

  const turnOffHere = async () => {
    setBusy('disable')
    setError(null)
    try {
      setHere(await push.disable())
      await load()
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setBusy(null)
    }
  }

  const test = async () => {
    setBusy('test')
    setError(null)
    setSaid(null)
    try {
      const result = await api.post<{ sent: number }>('/api/notifications/test')
      setSaid(
        `Sent to ${result.sent} device${result.sent === 1 ? '' : 's'}. If nothing appears, ` +
          'the browser accepted it and the operating system swallowed it — check Do Not ' +
          'Disturb and this browser’s own notification settings.',
      )
      await load()
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setBusy(null)
    }
  }

  const forget = async (endpoint: string) => {
    setBusy(endpoint)
    try {
      await api.post('/api/notifications/devices/remove', { endpoint })
      await load()
      setHere(await push.status())
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setBusy(null)
    }
  }

  if (!data) {
    return (
      <Card className="p-4">
        <div className="flex justify-center py-4">
          <Spinner className="h-5 w-5" />
        </div>
      </Card>
    )
  }

  const subscribed = here?.state === 'ready'
  const blocked = here?.state === 'denied' || here?.state === 'unsupported'
  const needsInstall = here?.state === 'needs-install'

  return (
    <Card className="space-y-4 p-4">
      <div>
        <h2 className="text-sm font-semibold text-ink-900">Notifications</h2>
        <p className="mt-1 text-xs text-ink-500">
          A print farm is the case where a screen is not enough: a nozzle clogs at nine in
          the evening and the machine heats an empty plate until somebody walks past in the
          morning. These go to a phone or a computer with PrintFlow closed.
        </p>
      </div>

      {error ? <Alert tone="error">{error}</Alert> : null}
      {said ? <Alert tone="success">{said}</Alert> : null}

      {/* What this browser's own answer is, which is the half of this the
          server cannot see and the half that usually goes wrong. */}
      {here?.why ? <Alert tone="warning">{here.why}</Alert> : null}

      <div className="flex flex-wrap items-center gap-2">
        {subscribed ? (
          <>
            <Badge className="bg-emerald-100 text-emerald-800 ring-emerald-300">
              On for this browser
            </Badge>
            <Button size="sm" variant="ghost" onClick={turnOffHere} disabled={busy !== null}>
              {busy === 'disable' ? <Spinner /> : null}
              Turn off here
            </Button>
            <Button size="sm" onClick={test} disabled={busy !== null}>
              {busy === 'test' ? <Spinner /> : null}
              Send a test
            </Button>
          </>
        ) : (
          <>
            <Button
              variant="primary"
              onClick={turnOn}
              disabled={busy !== null || blocked || needsInstall}
            >
              {busy === 'enable' ? <Spinner /> : null}
              Turn on for this browser
            </Button>
            {data.enabled ? (
              <span className="text-xs text-ink-500">
                PrintFlow is sending — this browser is just not one of the devices.
              </span>
            ) : null}
          </>
        )}
      </div>

      {/* Which events, and the honest note about why the list is short. */}
      <div className="space-y-2 border-t border-ink-200 pt-3">
        <h3 className="text-xs font-semibold uppercase tracking-wide text-ink-600">
          What to send
        </h3>
        <Switch
          label="A print finishes"
          hint="The plate is done and the machine will not start the next one until it is cleared."
          on={data.print_done}
          disabled={busy !== null}
          onChange={(on) => save({ print_done: on })}
        />
        <Switch
          label="A machine faults, or a print fails"
          hint="The nozzle clogs, the filament runs out, a plate comes off the queue unfinished."
          on={data.trouble}
          disabled={busy !== null}
          onChange={(on) => save({ trouble: on })}
        />
        <p className="text-xs text-ink-500">
          Deliberately short. Orders arriving and labels printing are on the board and in
          the sync log, because a notification that fires forty times a day is one people
          turn off — and the next thing they miss is the one that mattered.
        </p>
      </div>

      <div className="space-y-1 border-t border-ink-200 pt-3">
        <Field
          label="Contact for the push services"
          hint="Google, Mozilla and Apple relay these and require an address for the sender. Yours, not ours — it is only ever seen by them. Left empty, PrintFlow sends this instance's own address."
        >
          <input
            className={contactInputClass}
            value={data.contact}
            placeholder="shop@example.com"
            onChange={(event) => setData({ ...data, contact: event.target.value })}
            onBlur={() => save({ contact: data.contact })}
          />
        </Field>
      </div>

      <div className="space-y-2 border-t border-ink-200 pt-3">
        <h3 className="text-xs font-semibold uppercase tracking-wide text-ink-600">
          Devices signed up
        </h3>
        {data.devices.length === 0 ? (
          <p className="text-xs text-ink-500">
            None yet. Each browser or phone is signed up from this page, on that device.
          </p>
        ) : (
          <div className="divide-y divide-ink-100">
            {data.devices.map((device) => (
              <div
                key={device.endpoint}
                className="flex flex-wrap items-center gap-x-3 gap-y-1 py-2 text-xs"
              >
                <span className="font-medium text-ink-900">{device.label}</span>
                {device.endpoint === here?.endpoint ? (
                  <Badge className="bg-sky-100 text-sky-800 ring-sky-300">this one</Badge>
                ) : null}
                <span className="text-ink-500">
                  {device.last_sent_at
                    ? `last sent ${formatDateTime(device.last_sent_at)}`
                    : 'never sent to'}
                </span>
                {device.failures ? (
                  <span className="text-amber-700" title={device.last_error ?? undefined}>
                    {device.failures} failed
                  </span>
                ) : null}
                <Button
                  size="sm"
                  variant="ghost"
                  className="ml-auto"
                  disabled={busy !== null}
                  onClick={() => forget(device.endpoint)}
                >
                  Forget
                </Button>
              </div>
            ))}
          </div>
        )}
      </div>

      <p className="border-t border-ink-200 pt-3 text-xs text-ink-500">
        Each device signs itself up, so a phone has to visit this page once.{' '}
        <span className="font-medium text-ink-600">On an iPhone or iPad</span>, add PrintFlow
        to the Home Screen first — Safari only delivers notifications to an installed app —
        then open it from the icon and turn them on there.
      </p>
    </Card>
  )
}

function Switch({
  label,
  hint,
  on,
  disabled,
  onChange,
}: {
  label: string
  hint: string
  on: boolean
  disabled: boolean
  onChange: (on: boolean) => void
}) {
  return (
    <label className="flex cursor-pointer items-start gap-2">
      <input
        type="checkbox"
        className="mt-0.5 h-4 w-4 rounded border-ink-300 text-ink-900 focus:ring-ink-500"
        checked={on}
        disabled={disabled}
        onChange={(event) => onChange(event.target.checked)}
      />
      <span className="min-w-0">
        <span className="block text-sm text-ink-900">{label}</span>
        <span className="block text-xs text-ink-500">{hint}</span>
      </span>
    </label>
  )
}

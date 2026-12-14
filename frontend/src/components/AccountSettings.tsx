import { useCallback, useEffect, useState } from 'react'
import { api, errorMessage } from '../lib/api'
import { formatDateTime } from '../lib/format'
import { Alert, Badge, Button, Card, Field, Modal, Spinner, cx, inputClass } from './ui'

/** Your own account: the password, and the second factor.
 *
 *  Separate from the list of accounts below it because they are different
 *  questions. This one is about the person at the keyboard and asks for their
 *  password before changing anything, since a live session is what an
 *  attacker has if they have anything — and taking the second factor off is
 *  exactly what they would do with it.
 */

type Me = { username: string; two_factor: boolean; recovery_codes_left: number }
type Enrolment = { secret: string; uri: string; qr: string }

const narrowInput = cx(inputClass.replace('w-full ', ''), 'w-64')

export function YourAccount({ onChanged }: { onChanged?: () => void }) {
  const [me, setMe] = useState<Me | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [said, setSaid] = useState<string | null>(null)
  const [busy, setBusy] = useState<string | null>(null)

  // Enrolment runs in a dialog: it is a sequence (scan, type, write these
  // down) and a sequence in a settings card is a card somebody abandons
  // half-way with a secret stored and no second factor on.
  const [enrolling, setEnrolling] = useState<Enrolment | null>(null)
  const [code, setCode] = useState('')
  const [codes, setCodes] = useState<string[] | null>(null)

  const [asking, setAsking] = useState<'disable' | 'recovery' | null>(null)
  const [password, setPassword] = useState('')

  const [current, setCurrent] = useState('')
  const [next, setNext] = useState('')

  const load = useCallback(async () => {
    try {
      setMe(await api.get<Me>('/api/auth/me'))
    } catch (err) {
      setError(errorMessage(err))
    }
  }, [])

  useEffect(() => {
    load()
    // A recovery code used at sign-in is the only warning before they run
    // out, and the sign-in page has no room to say so.
    const used = window.sessionStorage.getItem('printflow.recovery-used')
    if (used !== null) {
      window.sessionStorage.removeItem('printflow.recovery-used')
      setSaid(
        `You signed in with a recovery code. It has been used up — ${used} left. ` +
          'Generate a new set below if that is getting low.',
      )
    }
  }, [load])

  const changePassword = async () => {
    setBusy('change')
    setError(null)
    setSaid(null)
    try {
      await api.post('/api/auth/password', {
        current_password: current,
        new_password: next,
      })
      setCurrent('')
      setNext('')
      setSaid('Password changed. Every other session for this account has been signed out.')
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setBusy(null)
    }
  }

  const start = async () => {
    setBusy('start')
    setError(null)
    setSaid(null)
    try {
      setEnrolling(await api.post<Enrolment>('/api/auth/2fa/start'))
      setCode('')
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setBusy(null)
    }
  }

  const confirm = async () => {
    setBusy('confirm')
    setError(null)
    try {
      const result = await api.post<{ recovery_codes: string[] }>('/api/auth/2fa/confirm', {
        code,
      })
      setEnrolling(null)
      setCodes(result.recovery_codes)
      await load()
      onChanged?.()
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setBusy(null)
    }
  }

  const withPassword = async () => {
    setBusy('password')
    setError(null)
    try {
      if (asking === 'disable') {
        await api.post('/api/auth/2fa/disable', { password })
        setSaid('Two-factor is off for your account.')
        setCodes(null)
      } else {
        const result = await api.post<{ recovery_codes: string[] }>(
          '/api/auth/2fa/recovery-codes',
          { password },
        )
        setCodes(result.recovery_codes)
      }
      setAsking(null)
      setPassword('')
      await load()
      onChanged?.()
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setBusy(null)
    }
  }

  if (!me) {
    return (
      <Card className="p-4">
        <div className="flex justify-center py-4">
          <Spinner className="h-5 w-5" />
        </div>
      </Card>
    )
  }

  return (
    <Card className="space-y-4 p-4">
      <div className="flex flex-wrap items-center gap-2">
        <h2 className="text-sm font-semibold text-ink-900">Your account</h2>
        <span className="text-xs text-ink-500">signed in as {me.username}</span>
        {me.two_factor ? (
          <Badge className="bg-emerald-100 text-emerald-800 ring-emerald-300">
            two-factor on
          </Badge>
        ) : null}
      </div>

      {error && !enrolling && !asking ? <Alert tone="error">{error}</Alert> : null}
      {said ? <Alert tone="warning">{said}</Alert> : null}

      <div className="space-y-2 border-t border-ink-200 pt-3">
        <h3 className="text-xs font-semibold uppercase tracking-wide text-ink-600">
          Password
        </h3>
        <div className="grid gap-3 sm:grid-cols-2">
          <Field label="Current password">
            <input
              className={inputClass}
              type="password"
              value={current}
              autoComplete="current-password"
              onChange={(event) => setCurrent(event.target.value)}
            />
          </Field>
          <Field label="New password" hint="At least 8 characters.">
            <input
              className={inputClass}
              type="password"
              value={next}
              autoComplete="new-password"
              onChange={(event) => setNext(event.target.value)}
            />
          </Field>
        </div>
        <p className="text-xs text-ink-500">
          Changing it signs this account out everywhere else — anything already holding a
          session under the old password stops working.
        </p>
        <Button
          size="sm"
          onClick={changePassword}
          disabled={busy !== null || !current || next.length < 8}
        >
          {busy === 'change' ? <Spinner /> : null}
          Change password
        </Button>
      </div>

      <div className="space-y-2 border-t border-ink-200 pt-3">
        <h3 className="text-xs font-semibold uppercase tracking-wide text-ink-600">
          Two-factor
        </h3>
        {me.two_factor ? (
          <>
            <p className="text-xs text-ink-500">
              Signing in asks for a six-digit code from your authenticator app as well as
              your password. You have{' '}
              <span
                className={cx(
                  'font-medium',
                  me.recovery_codes_left <= 2 ? 'text-amber-700' : 'text-ink-700',
                )}
              >
                {me.recovery_codes_left} recovery code
                {me.recovery_codes_left === 1 ? '' : 's'}
              </span>{' '}
              left for when the phone is not to hand.
            </p>
            <div className="flex flex-wrap gap-2">
              <Button size="sm" onClick={() => setAsking('recovery')} disabled={busy !== null}>
                New recovery codes
              </Button>
              <Button
                size="sm"
                variant="ghost"
                onClick={() => setAsking('disable')}
                disabled={busy !== null}
              >
                Turn two-factor off
              </Button>
            </div>
          </>
        ) : (
          <>
            <p className="text-xs text-ink-500">
              A six-digit code from your phone, as well as your password. Use any
              authenticator app — Google Authenticator, 1Password, Authy, your password
              manager. PrintFlow does not need an account with any of them.
            </p>
            <Button variant="primary" size="sm" onClick={start} disabled={busy !== null}>
              {busy === 'start' ? <Spinner /> : null}
              Set up two-factor
            </Button>
          </>
        )}
      </div>

      {/* Scan, type, and only then is it on. */}
      <Modal
        open={enrolling !== null}
        title="Set up two-factor"
        onClose={() => setEnrolling(null)}
      >
        {enrolling ? (
          <div className="space-y-3">
            <p className="text-sm text-ink-700">
              Scan this with your authenticator app, then type the six digits it shows.
            </p>
            <div
              className="mx-auto w-fit rounded-md bg-white p-2 ring-1 ring-ink-200"
              // The QR is an SVG built by PrintFlow from this account's own
              // secret — nothing is fetched and nothing is sent anywhere.
              dangerouslySetInnerHTML={{ __html: enrolling.qr }}
            />
            <details className="text-xs text-ink-500">
              <summary className="cursor-pointer">Can't scan it?</summary>
              <p className="mt-1">Type this into the app instead:</p>
              <p className="mt-1 break-all font-mono text-[13px] text-ink-900">
                {enrolling.secret}
              </p>
            </details>
            <Field label="The six digits">
              <input
                className={narrowInput}
                value={code}
                autoFocus
                autoComplete="one-time-code"
                inputMode="numeric"
                placeholder="123456"
                onChange={(event) => setCode(event.target.value)}
              />
            </Field>
            {error ? <Alert tone="error">{error}</Alert> : null}
            <div className="flex justify-end gap-2">
              <Button variant="ghost" onClick={() => setEnrolling(null)} disabled={busy !== null}>
                Cancel
              </Button>
              <Button variant="primary" onClick={confirm} disabled={busy !== null || !code}>
                {busy === 'confirm' ? <Spinner /> : null}
                Turn it on
              </Button>
            </div>
          </div>
        ) : null}
      </Modal>

      {/* The one and only time these are readable. */}
      <Modal open={codes !== null} title="Recovery codes" onClose={() => setCodes(null)}>
        <div className="space-y-3">
          <p className="text-sm text-ink-700">
            Write these down or put them in your password manager now.{' '}
            <span className="font-medium">
              PrintFlow stores them hashed and cannot show them again.
            </span>
          </p>
          <div className="grid grid-cols-2 gap-x-6 gap-y-1 rounded-md bg-ink-50 p-3 font-mono text-sm text-ink-900">
            {(codes ?? []).map((one) => (
              <span key={one}>{one}</span>
            ))}
          </div>
          <p className="text-xs text-ink-500">
            Each one works once, in place of a code from the app. They are what stops a
            lost phone shutting you out of your own shop.
          </p>
          <div className="flex justify-end gap-2">
            <Button
              variant="ghost"
              onClick={() => navigator.clipboard?.writeText((codes ?? []).join('\n'))}
            >
              Copy
            </Button>
            <Button variant="primary" onClick={() => setCodes(null)}>
              I have written them down
            </Button>
          </div>
        </div>
      </Modal>

      <Modal
        open={asking !== null}
        title={asking === 'disable' ? 'Turn two-factor off' : 'New recovery codes'}
        onClose={() => setAsking(null)}
      >
        <div className="space-y-3">
          <p className="text-sm text-ink-700">
            {asking === 'disable'
              ? 'Your password, to be sure it is you and not somebody holding your session.'
              : 'Your password. The codes you have now will stop working.'}
          </p>
          <Field label="Password">
            <input
              className={narrowInput}
              type="password"
              value={password}
              autoFocus
              autoComplete="current-password"
              onChange={(event) => setPassword(event.target.value)}
            />
          </Field>
          {error ? <Alert tone="error">{error}</Alert> : null}
          <div className="flex justify-end gap-2">
            <Button variant="ghost" onClick={() => setAsking(null)} disabled={busy !== null}>
              Cancel
            </Button>
            <Button
              variant={asking === 'disable' ? 'danger' : 'primary'}
              onClick={withPassword}
              disabled={busy !== null || !password}
            >
              {busy === 'password' ? <Spinner /> : null}
              {asking === 'disable' ? 'Turn it off' : 'Generate'}
            </Button>
          </div>
        </div>
      </Modal>
    </Card>
  )
}

/** Everybody who can sign in.
 *
 *  All equal: accounts are so each person has their own login and their own
 *  second factor, and so somebody leaving can be removed. There is no role to
 *  grant, which the panel says rather than leaving somebody to infer it from
 *  the absence of a dropdown.
 */

type Account = {
  id: string
  username: string
  two_factor: boolean
  created_at: string
  is_you: boolean
}

export function Accounts() {
  const [rows, setRows] = useState<Account[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [said, setSaid] = useState<string | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const [adding, setAdding] = useState(false)
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [resetting, setResetting] = useState<Account | null>(null)
  const [newPassword, setNewPassword] = useState('')

  const load = useCallback(async () => {
    try {
      setRows((await api.get<{ accounts: Account[] }>('/api/accounts')).accounts)
    } catch (err) {
      setError(errorMessage(err))
    }
  }, [])

  useEffect(() => {
    load()
  }, [load])

  const run = async (what: string, call: () => Promise<unknown>, note?: string) => {
    setBusy(what)
    setError(null)
    setSaid(null)
    try {
      await call()
      if (note) setSaid(note)
      await load()
      return true
    } catch (err) {
      setError(errorMessage(err))
      return false
    } finally {
      setBusy(null)
    }
  }

  if (!rows) {
    return (
      <Card className="p-4">
        <div className="flex justify-center py-4">
          <Spinner className="h-5 w-5" />
        </div>
      </Card>
    )
  }

  return (
    <Card className="space-y-3 p-4">
      <div className="flex flex-wrap items-center gap-2">
        <h2 className="text-sm font-semibold text-ink-900">Accounts</h2>
        <p className="min-w-48 flex-1 text-xs text-ink-500">
          Everyone who signs in can do everything, including this — accounts are so each
          person has their own login and their own two-factor, and so somebody leaving can
          be removed. The audit log records who did what.
        </p>
        <Button size="sm" onClick={() => setAdding(true)} disabled={busy !== null}>
          Add an account
        </Button>
      </div>

      {error ? <Alert tone="error">{error}</Alert> : null}
      {said ? <Alert tone="success">{said}</Alert> : null}

      <div className="divide-y divide-ink-100">
        {rows.map((account) => (
          <div
            key={account.id}
            className="flex flex-wrap items-center gap-x-3 gap-y-1 py-2 text-sm"
          >
            <span className="font-medium text-ink-900">{account.username}</span>
            {account.is_you ? (
              <Badge className="bg-sky-100 text-sky-800 ring-sky-300">you</Badge>
            ) : null}
            {account.two_factor ? (
              <Badge className="bg-emerald-100 text-emerald-800 ring-emerald-300">2FA</Badge>
            ) : (
              <span className="text-xs text-ink-400">no 2FA</span>
            )}
            <span className="text-xs text-ink-400">
              since {formatDateTime(account.created_at)}
            </span>
            {/* Nothing offered for your own row: both of these ask for your
                password under Your account instead, and removing the account
                you are holding is not a thing to offer at all. */}
            {account.is_you ? null : (
              <div className="ml-auto flex flex-wrap gap-1">
                <Button
                  size="sm"
                  variant="ghost"
                  disabled={busy !== null}
                  onClick={() => {
                    setResetting(account)
                    setNewPassword('')
                  }}
                >
                  Set password
                </Button>
                {account.two_factor ? (
                  <Button
                    size="sm"
                    variant="ghost"
                    disabled={busy !== null}
                    onClick={() => {
                      if (
                        !window.confirm(
                          `Clear two-factor for ${account.username}? They will sign in with ` +
                            'their password alone until they set it up again, and this is ' +
                            'written to the audit log under your name.',
                        )
                      )
                        return
                      run(
                        account.id,
                        () => api.post(`/api/accounts/${account.id}/clear-2fa`),
                        `Two-factor cleared for ${account.username}.`,
                      )
                    }}
                  >
                    Clear 2FA
                  </Button>
                ) : null}
                <Button
                  size="sm"
                  variant="ghost"
                  disabled={busy !== null}
                  onClick={() => {
                    if (
                      !window.confirm(
                        `Remove ${account.username}? They will not be able to sign in. ` +
                          'What they have already done stays in the audit log.',
                      )
                    )
                      return
                    run(
                      account.id,
                      () => api.del(`/api/accounts/${account.id}`),
                      `${account.username} removed.`,
                    )
                  }}
                >
                  Remove
                </Button>
              </div>
            )}
          </div>
        ))}
      </div>

      <Modal open={adding} title="Add an account" onClose={() => setAdding(false)}>
        <div className="space-y-3">
          <p className="text-sm text-ink-700">
            They sign in with this and can change the password themselves afterwards.
          </p>
          <Field label="Username" hint="Letters and digits; . _ and - after the first character.">
            <input
              className={narrowInput}
              value={username}
              autoFocus
              autoComplete="off"
              onChange={(event) => setUsername(event.target.value)}
            />
          </Field>
          <Field label="Password" hint="At least 8 characters.">
            <input
              className={narrowInput}
              type="password"
              value={password}
              autoComplete="new-password"
              onChange={(event) => setPassword(event.target.value)}
            />
          </Field>
          {error ? <Alert tone="error">{error}</Alert> : null}
          <div className="flex justify-end gap-2">
            <Button variant="ghost" onClick={() => setAdding(false)} disabled={busy !== null}>
              Cancel
            </Button>
            <Button
              variant="primary"
              disabled={busy !== null || !username || password.length < 8}
              onClick={async () => {
                const ok = await run(
                  'add',
                  () => api.post('/api/accounts', { username, password }),
                  `${username} can now sign in.`,
                )
                if (ok) {
                  setAdding(false)
                  setUsername('')
                  setPassword('')
                }
              }}
            >
              {busy === 'add' ? <Spinner /> : null}
              Add
            </Button>
          </div>
        </div>
      </Modal>

      <Modal
        open={resetting !== null}
        title={`Set a password for ${resetting?.username ?? ''}`}
        onClose={() => setResetting(null)}
      >
        <div className="space-y-3">
          <p className="text-sm text-ink-700">
            For somebody who has forgotten theirs. It signs that account out everywhere, so
            tell them the new one.
          </p>
          <Field label="New password" hint="At least 8 characters.">
            <input
              className={narrowInput}
              type="password"
              value={newPassword}
              autoFocus
              autoComplete="new-password"
              onChange={(event) => setNewPassword(event.target.value)}
            />
          </Field>
          {error ? <Alert tone="error">{error}</Alert> : null}
          <div className="flex justify-end gap-2">
            <Button variant="ghost" onClick={() => setResetting(null)} disabled={busy !== null}>
              Cancel
            </Button>
            <Button
              variant="primary"
              disabled={busy !== null || newPassword.length < 8}
              onClick={async () => {
                const target = resetting
                if (!target) return
                const ok = await run(
                  target.id,
                  () =>
                    api.post(`/api/accounts/${target.id}/password`, { password: newPassword }),
                  `${target.username} has a new password.`,
                )
                if (ok) setResetting(null)
              }}
            >
              Set it
            </Button>
          </div>
        </div>
      </Modal>
    </Card>
  )
}

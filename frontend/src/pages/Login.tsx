import { useState } from 'react'
import { api, errorMessage } from '../lib/api'
import { Alert, Button, Card, Field, inputClass } from '../components/ui'

/** Signing in, in one step or two.
 *
 *  The second step is its own screen rather than a third field that appears,
 *  because the password and the code fail separately and a person needs to
 *  know which one they got wrong. The ticket between them stands for
 *  "password accepted, code outstanding" and is good for three minutes —
 *  enough to find a phone, not enough to be worth leaving on a shared screen.
 */
export default function Login({ onSignedIn }: { onSignedIn: () => void }) {
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [ticket, setTicket] = useState<string | null>(null)
  const [code, setCode] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  const submit = async (event: React.FormEvent) => {
    event.preventDefault()
    setBusy(true)
    setError(null)
    try {
      const result = await api.post<{ two_factor?: boolean; ticket?: string }>(
        '/api/auth/login',
        { username, password },
      )
      if (result.two_factor && result.ticket) {
        setTicket(result.ticket)
        // Nothing is signed in yet, so the password should not be sitting in
        // a React state object while somebody fetches their phone.
        setPassword('')
      } else {
        onSignedIn()
      }
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setBusy(false)
    }
  }

  const submitCode = async (event: React.FormEvent) => {
    event.preventDefault()
    setBusy(true)
    setError(null)
    try {
      const result = await api.post<{ used_recovery_code?: boolean; recovery_codes_left?: number }>(
        '/api/auth/login/2fa',
        { ticket, code },
      )
      if (result.used_recovery_code) {
        // Said out loud, because a recovery code is single-use and the count
        // going down is the only warning before they run out.
        window.sessionStorage.setItem(
          'printflow.recovery-used',
          String(result.recovery_codes_left ?? 0),
        )
      }
      onSignedIn()
    } catch (err) {
      setError(errorMessage(err))
      // The wrong code is deliberately left in the field. Clearing it here
      // looks tidier and loses whatever the person has already started
      // retyping — the reply lands after they have begun, and the field
      // empties under their hands. Leaving it also means a transposed digit
      // can be corrected rather than re-entered.
    } finally {
      setBusy(false)
    }
  }

  const startOver = () => {
    setTicket(null)
    setCode('')
    setError(null)
  }

  return (
    <div className="flex h-full items-center justify-center p-4">
      <Card className="w-full max-w-sm p-6">
        <h1 className="text-lg font-semibold text-ink-900">PrintFlow</h1>

        {ticket === null ? (
          <>
            <p className="mt-1 text-sm text-ink-500">Sign in to continue.</p>
            <form className="mt-5 space-y-4" onSubmit={submit}>
              <Field label="Username">
                <input
                  className={inputClass}
                  value={username}
                  autoComplete="username"
                  autoFocus
                  onChange={(e) => setUsername(e.target.value)}
                />
              </Field>
              <Field label="Password">
                <input
                  className={inputClass}
                  type="password"
                  value={password}
                  autoComplete="current-password"
                  onChange={(e) => setPassword(e.target.value)}
                />
              </Field>
              {error ? <Alert tone="error">{error}</Alert> : null}
              <Button type="submit" variant="primary" className="w-full" disabled={busy}>
                {busy ? 'Signing in…' : 'Sign in'}
              </Button>
            </form>
          </>
        ) : (
          <>
            <p className="mt-1 text-sm text-ink-500">
              Enter the six-digit code from your authenticator app.
            </p>
            <form className="mt-5 space-y-4" onSubmit={submitCode}>
              <Field label="Code" hint="Or one of your recovery codes, if the phone is not to hand.">
                <input
                  className={inputClass}
                  value={code}
                  autoFocus
                  // `one-time-code` is what makes a phone offer the code from
                  // the notification instead of making somebody switch apps.
                  autoComplete="one-time-code"
                  inputMode="text"
                  spellCheck={false}
                  placeholder="123456"
                  onChange={(e) => setCode(e.target.value)}
                />
              </Field>
              {error ? <Alert tone="error">{error}</Alert> : null}
              <Button type="submit" variant="primary" className="w-full" disabled={busy}>
                {busy ? 'Checking…' : 'Continue'}
              </Button>
              <button
                type="button"
                className="w-full text-center text-xs text-ink-500 hover:text-ink-800"
                onClick={startOver}
              >
                Start again
              </button>
            </form>
          </>
        )}
      </Card>
    </div>
  )
}

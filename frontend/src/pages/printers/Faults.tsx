/** What the machine says is wrong with it.
 *
 *  Bambuddy serves this per printer and PrintFlow used to discard all of it
 *  but a single scalar, so a shop whose print halted overnight got a red dot
 *  on a card. The machine had said "the filament has run out in AMS slot 2"
 *  and had offered to be told to carry on.
 *
 *  Two shapes, because the two places are different questions. On a card it is
 *  one line — which machine to walk to, and roughly why. On the machine's own
 *  page it is the whole list, each with its code, the firmware's own sentence,
 *  and the actions the firmware suggested, which are buttons.
 */
import { useState } from 'react'
import { api, errorMessage } from '../../lib/api'
import type { PrinterFault } from '../../lib/types'
import { Alert, Badge, Button, Spinner, cx } from '../../components/ui'
import { worstFault } from './shared'

const TONES: Record<PrinterFault['level'], { chip: string; band: string; word: string }> = {
  error: {
    chip: 'bg-red-100 text-red-800 ring-red-300',
    band: 'border-red-300 bg-red-50',
    word: 'Error',
  },
  warning: {
    chip: 'bg-amber-100 text-amber-900 ring-amber-300',
    band: 'border-amber-300 bg-amber-50',
    word: 'Warning',
  },
  notice: {
    chip: 'bg-sky-100 text-sky-800 ring-sky-300',
    band: 'border-sky-300 bg-sky-50',
    word: 'Notice',
  },
}

/** What a fault says, in as many words as it gave us.
 *
 *  Bambu publishes no text for some of the codes it defines, so a null
 *  description is "no sentence available" and never "nothing is wrong". The
 *  code is always there and is what a person reads out to somebody else. */
function sentence(fault: PrinterFault): string {
  return fault.description ?? `Code ${fault.code} — no description published for it.`
}

/** The card's version: the worst one, in one line. */
export function FaultLine({ faults }: { faults: PrinterFault[] }) {
  const worst = worstFault(faults)
  if (!worst) return null
  const tone = TONES[worst.level]
  const rest = faults.length - 1
  return (
    <div className={cx('rounded-md border px-2 py-1.5 text-xs', tone.band)}>
      <p className="font-medium text-ink-900">{sentence(worst)}</p>
      <p className="mt-0.5 text-ink-600">
        <span className="font-mono">{worst.code}</span>
        {rest > 0 ? ` · and ${rest} more` : ''}
      </p>
    </div>
  )
}

/** A chip for the header of a card, so a glance across the farm finds it. */
export function FaultChip({ faults }: { faults: PrinterFault[] }) {
  const worst = worstFault(faults)
  if (!worst) return null
  return (
    <Badge className={TONES[worst.level].chip}>
      {faults.length > 1 ? `${faults.length} faults` : TONES[worst.level].word}
    </Badge>
  )
}

/** The machine's own page: every fault, and what can be done about each.
 *
 *  The actions come from the firmware with the fault, and the key goes back
 *  untouched — a build's firmware knows keys this one has never seen, and a
 *  list of known actions here would silently drop them.
 */
export function FaultPanel({
  printerId,
  faults,
  canClear,
  canAct,
  onDone,
}: {
  printerId: string | number
  faults: PrinterFault[]
  /** Whether this build offers to clear faults at all. */
  canClear: boolean
  /** …and whether it offers to act on one. */
  canAct: boolean
  onDone: () => void | Promise<void>
}) {
  const [busy, setBusy] = useState<string | null>(null)
  const [failed, setFailed] = useState<string | null>(null)

  if (!faults.length) return null

  const run = async (what: string, call: () => Promise<unknown>) => {
    setBusy(what)
    setFailed(null)
    try {
      await call()
      await onDone()
    } catch (err) {
      setFailed(errorMessage(err))
    } finally {
      setBusy(null)
    }
  }

  return (
    <div className="space-y-2">
      <div className="flex flex-wrap items-center gap-2">
        <h3 className="text-sm font-semibold text-ink-800">
          {faults.length === 1 ? 'This machine reports a fault' : `${faults.length} faults`}
        </h3>
        {canClear ? (
          <Button
            size="sm"
            variant="ghost"
            className="ml-auto"
            disabled={busy !== null}
            onClick={() =>
              run('clear', () => api.post(`/api/printers/${printerId}/faults/clear`))
            }
          >
            {busy === 'clear' ? <Spinner /> : null}
            Clear all
          </Button>
        ) : null}
      </div>

      {/* Said out loud, because "Clear" reads like "fix" and is not. */}
      {canClear ? (
        <p className="text-xs text-ink-500">
          Clearing tells the machine the fault has been seen. If the cause is
          still there it will come straight back, which is the right behaviour.
        </p>
      ) : null}

      {failed ? <Alert tone="error">{failed}</Alert> : null}

      <div className="space-y-1.5">
        {faults.map((fault) => (
          <div
            key={fault.full_code || fault.code}
            className={cx('rounded-md border px-2.5 py-2', TONES[fault.level].band)}
          >
            <div className="flex flex-wrap items-center gap-2">
              <Badge className={TONES[fault.level].chip}>{TONES[fault.level].word}</Badge>
              <span className="font-mono text-xs text-ink-600">{fault.code}</span>
            </div>
            <p className="mt-1 text-sm text-ink-900">{sentence(fault)}</p>
            {canAct && fault.actions.length ? (
              <div className="mt-2 flex flex-wrap gap-1.5">
                {fault.actions.map((action) => (
                  <Button
                    key={action.key}
                    size="sm"
                    disabled={busy !== null}
                    title={`The machine suggested this: ${action.key}`}
                    onClick={() =>
                      run(`${fault.full_code}:${action.key}`, () =>
                        api.post(`/api/printers/${printerId}/faults/action`, {
                          full_code: fault.full_code,
                          action: action.key,
                          job_id: fault.job_id,
                        }),
                      )
                    }
                  >
                    {busy === `${fault.full_code}:${action.key}` ? <Spinner /> : null}
                    {action.label}
                  </Button>
                ))}
              </div>
            ) : null}
            {fault.actions.length && !canAct ? (
              <p className="mt-1 text-xs text-ink-500">
                The machine suggests: {fault.actions.map((a) => a.label).join(', ')}.
                This Bambuddy offers no way to send that, so it has to be done
                at the printer.
              </p>
            ) : null}
          </div>
        ))}
      </div>
    </div>
  )
}

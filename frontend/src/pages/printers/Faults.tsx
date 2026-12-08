/** What the machine says is wrong with it.
 *
 *  Bambuddy serves this per printer and PrintFlow used to discard all of it
 *  but a single scalar, so a shop whose print halted overnight got a red dot
 *  on a card. The machine had said "the filament has run out in AMS slot 2"
 *  and had offered to be told to carry on.
 *
 *  Two shapes, and both of them live on the machine. On its card, the worst
 *  of its faults in a couple of lines, directly under its name. On its own
 *  page, the whole list, each with its code, the firmware's own sentence, and
 *  the actions the firmware suggested, which are buttons.
 *
 *  There is deliberately no summary of them at the top of the page. A band up
 *  there restates what the cards already say, in a second place that then has
 *  to agree with the first, and it pushes the farm down the screen to do it.
 *  A fault belongs where the machine is.
 *
 *  Both shapes are built from the same tones and the same icon, so a colour
 *  means one thing wherever it turns up, and severity is legible without
 *  reading: a triangle is something stopped or paused, a circle is something
 *  to know about.
 */
import { useState } from 'react'
import { api, errorMessage } from '../../lib/api'
import type { PrinterFault } from '../../lib/types'
import { Alert, Button, Spinner, cx } from '../../components/ui'
import { worstFault } from './shared'

type Tone = {
  word: string
  icon: string
  rail: string
  tint: string
  hover: string
  code: string
}

const TONES: Record<PrinterFault['level'], Tone> = {
  error: {
    word: 'Error',
    icon: 'text-red-600',
    rail: 'border-red-400',
    tint: 'bg-red-50',
    hover: 'hover:bg-red-100/70',
    code: 'text-red-700/75',
  },
  warning: {
    word: 'Warning',
    icon: 'text-amber-600',
    rail: 'border-amber-400',
    tint: 'bg-amber-50',
    hover: 'hover:bg-amber-100/70',
    code: 'text-amber-800/75',
  },
  notice: {
    word: 'Notice',
    icon: 'text-sky-600',
    rail: 'border-sky-400',
    tint: 'bg-sky-50',
    hover: 'hover:bg-sky-100/70',
    code: 'text-sky-700/75',
  },
}

/** Severity you can see without reading it.
 *
 *  A triangle for the two that stopped or paused a print, a circle for the
 *  one that is only telling you something. Colour alone would not do: a shop
 *  screen is read at a glance and across a room, and some of the people
 *  reading it cannot tell the red from the amber. */
function FaultIcon({ level, className }: { level: PrinterFault['level']; className?: string }) {
  return (
    <svg
      viewBox="0 0 20 20"
      fill="currentColor"
      aria-hidden="true"
      className={cx('h-4 w-4 shrink-0', className)}
    >
      {level === 'notice' ? (
        <path
          fillRule="evenodd"
          d="M10 18a8 8 0 1 0 0-16 8 8 0 0 0 0 16Zm1-11.25a1 1 0 1 1-2 0 1 1 0 0 1 2 0ZM9 9.75a1 1 0 0 1 2 0v4a1 1 0 1 1-2 0v-4Z"
          clipRule="evenodd"
        />
      ) : (
        <path
          fillRule="evenodd"
          d="M8.49 2.96c.67-1.17 2.35-1.17 3.02 0l6.28 10.95c.67 1.17-.17 2.63-1.51 2.63H3.72c-1.34 0-2.18-1.46-1.51-2.63L8.49 2.96ZM10 6a1 1 0 0 1 1 1v3.25a1 1 0 1 1-2 0V7a1 1 0 0 1 1-1Zm0 8a1.1 1.1 0 1 0 0-2.2 1.1 1.1 0 0 0 0 2.2Z"
          clipRule="evenodd"
        />
      )}
    </svg>
  )
}

/** What a fault says, in as many words as it gave us.
 *
 *  Bambu publishes no text for some of the codes it defines, so a null
 *  description is "no sentence available" and never "nothing is wrong". The
 *  code is always there and is what a person reads out to somebody else. */
function sentence(fault: PrinterFault): string {
  return fault.description ?? `Code ${fault.code} — no description published for it.`
}

/** The card's version: the worst one, and a way into the machine. */
export function FaultLine({
  faults,
  onOpen,
}: {
  faults: PrinterFault[]
  onOpen: (() => void) | null
}) {
  const worst = worstFault(faults)
  if (!worst) return null
  const tone = TONES[worst.level]
  const rest = faults.length - 1
  const inside = (
    <>
      <FaultIcon level={worst.level} className={cx('mt-px', tone.icon)} />
      <span className="min-w-0 flex-1">
        <span className="block text-xs leading-snug text-ink-900">{sentence(worst)}</span>
        <span className={cx('mt-0.5 block font-mono text-[11px]', tone.code)}>
          {worst.code}
          {rest > 0 ? ` · ${rest} more` : ''}
        </span>
      </span>
    </>
  )
  const shape = cx(
    'flex w-full items-start gap-2 rounded-md border-l-[3px] px-2 py-1.5 text-left',
    tone.rail,
    tone.tint,
  )
  // A machine with no id has no page to open — it is still a machine and its
  // fault is still worth showing, so the band stays and only stops being a way
  // through to anywhere.
  return onOpen ? (
    <button type="button" onClick={onOpen} title="Open this machine"
      className={cx(shape, 'transition', tone.hover)}>
      {inside}
    </button>
  ) : (
    <div className={shape}>{inside}</div>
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
      <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
        <h3 className="text-sm font-semibold text-ink-800">
          {faults.length === 1 ? 'This machine reports a fault' : `${faults.length} faults`}
        </h3>
        {/* Said out loud, because "Clear" reads like "fix" and is not. */}
        {canClear ? (
          <>
            <p className="min-w-48 flex-1 text-xs text-ink-500">
              Clearing tells the machine the fault has been seen. If the cause
              is still there it will come straight back.
            </p>
            <Button
              size="sm"
              variant="secondary"
              disabled={busy !== null}
              onClick={() =>
                run('clear', () => api.post(`/api/printers/${printerId}/faults/clear`))
              }
            >
              {busy === 'clear' ? <Spinner /> : null}
              Clear all
            </Button>
          </>
        ) : null}
      </div>

      {failed ? <Alert tone="error">{failed}</Alert> : null}

      <div className="space-y-1.5">
        {faults.map((fault) => {
          const tone = TONES[fault.level]
          return (
            <div
              key={fault.full_code || fault.code}
              className={cx('rounded-md border-l-[3px] px-3 py-2.5', tone.rail, tone.tint)}
            >
              <div className="flex items-center gap-2">
                <FaultIcon level={fault.level} className={tone.icon} />
                <span className="text-xs font-semibold uppercase tracking-wide text-ink-700">
                  {tone.word}
                </span>
                <span className={cx('ml-auto font-mono text-[11px]', tone.code)}>
                  {fault.code}
                </span>
              </div>
              <p className="mt-1 text-sm leading-snug text-ink-900">{sentence(fault)}</p>

              {fault.actions.length ? (
                canAct ? (
                  <div className="mt-2 flex flex-wrap items-center gap-1.5">
                    <span className="text-xs text-ink-500">The machine suggests</span>
                    {fault.actions.map((action) => (
                      <Button
                        key={action.key}
                        size="sm"
                        disabled={busy !== null}
                        title={`Sent to the machine as ${action.key}`}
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
                ) : (
                  <p className="mt-1.5 text-xs text-ink-500">
                    The machine suggests:{' '}
                    {fault.actions.map((a) => a.label).join(', ')}. This Bambuddy
                    offers no way to send that, so it has to be done at the printer.
                  </p>
                )
              ) : null}
            </div>
          )
        })}
      </div>
    </div>
  )
}

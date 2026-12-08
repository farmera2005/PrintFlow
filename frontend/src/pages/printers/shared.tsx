/** The small readings every part of the Printers screen needs.
 *
 *  Pulled out of the page because the page was seventeen hundred lines and
 *  nothing in here is about layout: it is how to read a machine's own words.
 *  Builds differ on every one of these, so each answer is "whichever field
 *  this build filled in", and silence stays silence — a reading PrintFlow did
 *  not get is shown as missing rather than as a zero.
 */
import type { FarmPrinter, FilamentSpool, PrinterFault } from '../../lib/types'
import { cx } from '../../components/ui'

/** How often the farm is re-read. A print takes hours; this is about a person
 *  watching a machine, not about the plate finishing sooner. */
export const REFRESH_MS = 15_000

export const FINISHED = ['done', 'cancelled']

/** The six things a machine can be, once every build's vocabulary is folded in.
 *
 *  `unknown` is not idle: it means the build said nothing PrintFlow could read,
 *  which is a different fact and must not be counted as a free machine. */
export type MachineKind =
  | 'offline'
  | 'printing'
  | 'paused'
  | 'failed'
  | 'idle'
  | 'unknown'

export type MachineState = {
  /** What to count it as. */
  kind: MachineKind
  /** What to call it on screen — the build's own word where it has one, so a
   *  machine reporting FINISH says "finished" rather than being flattened to
   *  "idle" on its own badge. */
  label: string
  tone: string
}

/** What the machine is doing, in one word, whichever field the build filled in.
 *
 *  Bambu's own vocabulary (RUNNING, PAUSE, FINISH, IDLE) and Bambuddy's own
 *  (printing, idle) both land here, and an instance that reports neither still
 *  has an honest answer: offline, or nothing said.
 *
 *  One function, two answers, deliberately. The badge on a card and the tally
 *  in the page header are the same question asked twice, and a header reading
 *  "1 printing" above a farm where no card says *printing* is the kind of
 *  disagreement nobody notices until they have walked to the wrong machine. */
export function machineState(printer: FarmPrinter): MachineState {
  if (printer.online === false)
    return { kind: 'offline', label: 'offline', tone: 'bg-ink-200 text-ink-600 ring-ink-300' }
  const raw = String(printer.state ?? printer.status ?? '').trim().toLowerCase()
  if (!raw)
    return { kind: 'unknown', label: 'no status', tone: 'bg-ink-100 text-ink-500 ring-ink-300' }
  if (['running', 'printing', 'busy', 'prepare'].includes(raw))
    return { kind: 'printing', label: 'printing', tone: 'bg-amber-100 text-amber-900 ring-amber-300' }
  if (['pause', 'paused'].includes(raw))
    return { kind: 'paused', label: 'paused', tone: 'bg-orange-100 text-orange-900 ring-orange-300' }
  if (['failed', 'error'].includes(raw))
    return { kind: 'failed', label: raw, tone: 'bg-red-100 text-red-800 ring-red-300' }
  if (['idle', 'finish', 'finished', 'ready', 'standby'].includes(raw))
    return {
      kind: 'idle',
      label: raw === 'finish' ? 'finished' : raw,
      tone: 'bg-emerald-100 text-emerald-800 ring-emerald-300',
    }
  return { kind: 'unknown', label: raw, tone: 'bg-sky-100 text-sky-800 ring-sky-300' }
}

/** How many machines are in each state, counted the way the badges read.
 *
 *  Built on `machineState` rather than on the farm summary the API also
 *  returns, so the header cannot drift from the cards under it: there is one
 *  rule for what *printing* means and both of them use it. */
export function tally(printers: FarmPrinter[]): Record<MachineKind, number> {
  const counts: Record<MachineKind, number> = {
    offline: 0,
    printing: 0,
    paused: 0,
    failed: 0,
    idle: 0,
    unknown: 0,
  }
  for (const printer of printers) counts[machineState(printer).kind] += 1
  return counts
}

export function temperature(now: number | null, target: number | null): string | null {
  if (now === null) return null
  const reading = `${Math.round(now)}°`
  // A target of zero means it is not heating at all, which is what "idle"
  // already said. Only a target it is working towards is worth the space.
  return target ? `${reading}/${Math.round(target)}°` : reading
}

/** Whether a spool is close enough to the end to lose a plate on.
 *
 *  Not a warning and not a threshold anyone tuned — a tenth of a reel is
 *  roughly where a long print stops being a safe thing to start, and a shop
 *  that wants to ignore it can. A machine that reports no level at all is not
 *  low; it is silent, which is a different thing and must not be coloured. */
export function lowSpool(remaining: number | null): boolean {
  return remaining !== null && remaining <= 10
}

/** How a spool reads in one line: "PLA Matte black 82%".
 *
 *  Everything the build actually said and nothing invented — a machine that
 *  reports a type and no colour says the type, and one that reports neither
 *  is not described as an unknown spool, because it may be an empty slot. */
export function spoolText(spool: FilamentSpool): string {
  return [
    spool.brand || spool.type,
    spool.colour,
    spool.remaining === null ? null : `${spool.remaining}%`,
  ]
    .filter(Boolean)
    .join(' ')
}

/** The colour as a square, where the machine gave one that can be drawn.
 *
 *  A ring rather than a bare block, because white and natural filament are
 *  real and would otherwise be an invisible square on a white card. */
export function Swatch({ spool, size = 'sm' }: { spool: FilamentSpool; size?: 'sm' | 'md' }) {
  if (!spool.colour_hex) return null
  return (
    <span
      aria-hidden
      className={cx(
        'inline-block shrink-0 rounded-full ring-1 ring-inset ring-ink-900/20',
        size === 'md' ? 'h-3.5 w-3.5' : 'h-2.5 w-2.5',
      )}
      style={{ backgroundColor: spool.colour_hex }}
    />
  )
}

/** A span of minutes as a person would say it: "22m", "1h 34m", "3h". */
export function clock(minutes: number | null): string | null {
  if (minutes === null || minutes <= 0) return null
  if (minutes < 60) return `${minutes}m`
  const hours = Math.floor(minutes / 60)
  const rest = minutes % 60
  return rest ? `${hours}h ${rest}m` : `${hours}h`
}

export function duration(minutes: number | null): string | null {
  const span = clock(minutes)
  return span === null ? null : `${span} left`
}

/** The print that finishes soonest, and which machine it is on.
 *
 *  The *soonest*, not the last: this answers "how long have I got", which is
 *  the question somebody walking away from the farm is asking. (The old farm
 *  strip reported the opposite — when the last machine finishes — which
 *  answers "when is everything done", a different question and a much longer
 *  number.)
 *
 *  Only machines that are actually printing count. A paused machine has a
 *  remaining time and is not going to reach it, and an idle one's leftover
 *  reading is from a print that already ended. A machine printing without
 *  saying how long it has left is simply not in the running — the answer is
 *  then the soonest of the ones that did say, which is the most that can
 *  honestly be claimed. */
export function nextFinish(
  printers: FarmPrinter[],
): { minutes: number; printer: FarmPrinter } | null {
  let soonest: { minutes: number; printer: FarmPrinter } | null = null
  for (const printer of printers) {
    if (machineState(printer).kind !== 'printing') continue
    const minutes = printer.remaining_minutes
    if (minutes === null || minutes <= 0) continue
    if (soonest === null || minutes < soonest.minutes) soonest = { minutes, printer }
  }
  return soonest
}

/** The most serious thing wrong with a machine, or nothing. */
export function worstFault(faults: PrinterFault[]): PrinterFault | null {
  for (const level of ['error', 'warning', 'notice'] as const) {
    const found = faults.find((fault) => fault.level === level)
    if (found) return found
  }
  return null
}

/** A row of readings, with the ones this build did not report left out.
 *
 *  Blank labels are worse than no label: a machine that reports no chamber
 *  temperature and a chamber at 0° look the same in a table of empty cells. */
export function Readings({ rows }: { rows: [string, unknown][] }) {
  const shown = rows.filter(
    ([, value]) => value !== null && value !== undefined && value !== '',
  )
  if (!shown.length) return null
  return (
    <dl className="grid grid-cols-2 gap-x-4 gap-y-1.5 text-xs sm:grid-cols-3">
      {shown.map(([label, value]) => (
        <div key={label} className="min-w-0">
          <dt className="text-ink-500">{label}</dt>
          <dd className="truncate font-medium text-ink-900" title={String(value)}>
            {typeof value === 'boolean' ? (value ? 'yes' : 'no') : String(value)}
          </dd>
        </div>
      ))}
    </dl>
  )
}

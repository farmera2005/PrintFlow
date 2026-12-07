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

/** What the machine is doing, in one word, whichever field the build filled in.
 *
 *  Bambu's own vocabulary (RUNNING, PAUSE, FINISH, IDLE) and Bambuddy's own
 *  (printing, idle) both land here, and an instance that reports neither still
 *  has an honest answer: offline, or nothing said. */
export function machineState(printer: FarmPrinter): { label: string; tone: string } {
  if (printer.online === false)
    return { label: 'offline', tone: 'bg-ink-200 text-ink-600 ring-ink-300' }
  const raw = String(printer.state ?? printer.status ?? '').trim().toLowerCase()
  if (!raw) return { label: 'no status', tone: 'bg-ink-100 text-ink-500 ring-ink-300' }
  if (['running', 'printing', 'busy', 'prepare'].includes(raw))
    return { label: 'printing', tone: 'bg-amber-100 text-amber-900 ring-amber-300' }
  if (['pause', 'paused'].includes(raw))
    return { label: 'paused', tone: 'bg-orange-100 text-orange-900 ring-orange-300' }
  if (['failed', 'error'].includes(raw))
    return { label: raw, tone: 'bg-red-100 text-red-800 ring-red-300' }
  if (['idle', 'finish', 'finished', 'ready'].includes(raw))
    return {
      label: raw === 'finish' ? 'finished' : raw,
      tone: 'bg-emerald-100 text-emerald-800 ring-emerald-300',
    }
  return { label: raw, tone: 'bg-sky-100 text-sky-800 ring-sky-300' }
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

export function duration(minutes: number | null): string | null {
  if (minutes === null || minutes <= 0) return null
  if (minutes < 60) return `${minutes} min left`
  const hours = Math.floor(minutes / 60)
  const rest = minutes % 60
  return rest ? `${hours}h ${rest}m left` : `${hours}h left`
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

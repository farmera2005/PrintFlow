/** One machine, at the size you read ten of them at once.
 *
 *  The card used to carry nine stacked bands — header, picture, progress, file,
 *  three temperatures, a queue count, filament, an error line, controls and
 *  plates — which across a farm is a wall of numbers nobody scans. The job of
 *  this card is one question: *which machine should I walk to*. So it keeps
 *  what answers that (what it is doing, how far through, what is wrong with it,
 *  what is loaded) and leaves the rest to the machine's own page, which is one
 *  click away and has room.
 *
 *  Temperatures are the clearest case. A cold idle machine reporting 22°/0°
 *  tells you nothing you did not already read off the word "idle", so they are
 *  shown while the machine is working and not otherwise.
 */
import type { FarmPrinter, FarmSummary, QueueJob } from '../../lib/types'
import { Badge, Card, cx } from '../../components/ui'
import PrinterControls from './Controls'
import { CameraView } from './Camera'
import { FaultChip, FaultLine } from './Faults'
import { Swatch, duration, lowSpool, machineState, spoolText, temperature } from './shared'

export default function PrinterCard({
  printer,
  renderPlate,
  tick,
  onWatch,
  onBlind,
  onControl,
}: {
  printer: FarmPrinter
  renderPlate: (job: QueueJob) => JSX.Element
  /** Bumped when the farm is re-read, which is when a new frame is wanted. */
  tick: number
  onWatch: () => void
  onBlind: () => void
  /** Re-read the farm: a machine that was just paused says so on its own card. */
  onControl: () => Promise<void> | void
}) {
  const state = machineState(printer)
  const left = duration(printer.remaining_minutes)
  const working = state.label === 'printing' || state.label === 'paused'
  const nozzle = working ? temperature(printer.nozzle_temp, printer.nozzle_target) : null
  const bed = working ? temperature(printer.bed_temp, printer.bed_target) : null
  const faults = printer.faults ?? []

  return (
    <Card className={cx('flex flex-col gap-2 p-3', printer.online === false && 'opacity-70')}>
      <div className="flex flex-wrap items-center gap-2">
        <span
          className={cx(
            'h-2 w-2 shrink-0 rounded-full',
            printer.online === false ? 'bg-ink-300' : 'bg-emerald-500',
          )}
          title={printer.online === false ? 'Offline' : 'Online'}
        />
        {/* A machine with no id cannot be asked anything further — no page to
            open, no camera to fetch, nothing to print on. It is still a
            machine and still gets a card. */}
        {printer.id === null ? (
          <span className="min-w-0 flex-1 truncate text-sm font-semibold text-ink-900">
            {printer.name ?? 'Unnamed printer'}
          </span>
        ) : (
          <button
            type="button"
            onClick={onWatch}
            className="min-w-0 flex-1 truncate text-left text-sm font-semibold text-ink-900 underline decoration-ink-300 underline-offset-2 hover:decoration-ink-800"
            title="Everything this machine reports"
          >
            {printer.name ?? `Printer ${printer.id}`}
          </button>
        )}
        {printer.model ? <Badge>{printer.model}</Badge> : null}
        <Badge className={state.tone}>{state.label}</Badge>
        <FaultChip faults={faults} />
      </div>

      <CameraView printer={printer} tick={tick} onWatch={onWatch} onBlind={onBlind} />

      {/* Above everything else it could be doing, because a machine with a
          fault on it is the one this page exists to find. */}
      <FaultLine faults={faults} />

      {/* An idle machine reports 0% because there is nothing on it, and a bar
          at zero reads as a print that has not started rather than as no print
          at all. So the bar belongs to a machine that is actually working. */}
      {printer.progress !== null && (printer.progress > 0 || state.label === 'printing') ? (
        <div>
          <div className="h-1.5 overflow-hidden rounded-full bg-ink-200">
            <div
              className="h-full rounded-full bg-sky-500"
              style={{ width: `${Math.min(100, Math.max(0, printer.progress))}%` }}
            />
          </div>
          <p className="mt-1 text-xs text-ink-500">
            {printer.progress}%
            {left ? ` · ${left}` : ''}
            {printer.layers ? ` · layer ${printer.layer ?? '—'}/${printer.layers}` : ''}
          </p>
        </div>
      ) : null}

      {printer.current_file ? (
        <p className="truncate text-xs text-ink-600" title={printer.current_file}>
          {printer.current_file}
        </p>
      ) : null}

      {/* One line rather than three bands: what it is up to besides the plate.
          The temperatures only while it is working — a cold machine's readings
          repeat the word "idle" — and the queue count, which is what decides
          whether this is the machine to send the next thing to. It counts
          everything on the machine, not only the plates from orders. */}
      {nozzle || bed || printer.queue?.length ? (
        <p className="flex flex-wrap gap-x-3 text-xs text-ink-500">
          {nozzle ? <span>nozzle {nozzle}</span> : null}
          {bed ? <span>bed {bed}</span> : null}
          {printer.queue?.length ? (
            <span className="truncate">
              <span className="font-medium text-ink-600">{printer.queue.length}</span> queued
              {printer.queue[0]?.name ? ` · next ${printer.queue[0].name}` : ''}
            </span>
          ) : null}
        </p>
      ) : null}

      {/* What is loaded, at a glance. The one thing that decides whether a
          plate can go on this machine at all, and the one thing a card of
          temperatures never tells you. */}
      {printer.filament?.length ? (
        <p className="flex flex-wrap gap-1 text-xs">
          {printer.filament.slice(0, 4).map((spool) => (
            <span
              key={String(spool.slot)}
              className={cx(
                'inline-flex items-center gap-1 rounded px-1.5 py-0.5',
                lowSpool(spool.remaining)
                  ? 'bg-amber-100 text-amber-900'
                  : 'bg-ink-100 text-ink-600',
              )}
              title={`Slot ${spool.slot} · ${spoolText(spool) || 'nothing reported'}${
                lowSpool(spool.remaining) ? ' — nearly empty' : ''
              }`}
            >
              <Swatch spool={spool} />
              {/* The colour word only when there is no square to show it: four
                  chips of "PLA black 82%" is a card nobody reads. */}
              {spool.type ?? spool.colour ?? '—'}
              {spool.remaining === null ? '' : ` ${spool.remaining}%`}
            </span>
          ))}
          {printer.filament.length > 4 ? (
            <span className="text-ink-400">+{printer.filament.length - 4}</span>
          ) : null}
        </p>
      ) : null}

      {/* Against the right edge, reading as a toolbar rather than as another
          line of the card's content. */}
      <PrinterControls
        printer={printer}
        onDone={onControl}
        compact
        className="justify-end"
      />

      <div className="mt-auto border-t border-ink-200 pt-2">
        {printer.plates.length ? (
          <div className="divide-y divide-ink-100">{printer.plates.map(renderPlate)}</div>
        ) : (
          <p className="text-xs text-ink-400">No plates from PrintFlow on this machine.</p>
        )}
      </div>
    </Card>
  )
}

/** The farm in one line, above the cards.
 *
 *  Standing in the shop the first question is not about any one machine: it is
 *  how much of the farm is working, how much of it is standing idle, and when
 *  the busy ones come free. That is three numbers and a time, and reading them
 *  off ten cards is work the page can do instead. */
export function FarmSummaryStrip({ summary }: { summary: FarmSummary }) {
  const free = duration(summary.busy_until_minutes)
  // Every state the farm reported that is not one of the three named below —
  // paused, failed, and whatever a build calls something PrintFlow has no word
  // for. These are the ones worth walking over to, so they are not swallowed.
  const others = Object.entries(summary.by_state)
    .filter(([name]) => !['printing', 'idle', 'offline'].includes(name))
    .sort((a, b) => b[1] - a[1])

  return (
    <Card className="flex flex-wrap items-center gap-x-6 gap-y-2 p-3">
      <Stat label="Machines" value={summary.machines} />
      <Stat label="Printing" value={summary.printing} tone="text-amber-700" />
      <Stat label="Idle" value={summary.idle} tone="text-emerald-700" />
      {summary.offline ? (
        <Stat label="Offline" value={summary.offline} tone="text-ink-500" />
      ) : null}
      {others.map(([name, count]) => (
        <Stat key={name} label={name} value={count} tone="text-sky-700" />
      ))}
      {/* The only number on this line that is about walking somewhere. */}
      {summary.faulted ? (
        <Stat
          label={summary.faulted === 1 ? 'Needs you' : 'Need you'}
          value={summary.faulted}
          tone="text-red-700"
        />
      ) : null}
      <div className="hidden h-8 w-px bg-ink-200 sm:block" />
      <Stat
        label="Plates open"
        value={summary.plates_open}
        note={summary.plates_waiting ? `${summary.plates_waiting} not on a machine` : null}
      />
      <Stat label="Units to make" value={summary.units_open} />
      {summary.machines && !summary.printing && !summary.plates_open ? (
        <p className="text-xs text-ink-500">Nothing outstanding.</p>
      ) : null}
      {free ? (
        <div className="ml-auto text-xs text-ink-500">
          Farm clear in {free.replace(' left', '')}
        </div>
      ) : null}
    </Card>
  )
}

function Stat({
  label,
  value,
  tone,
  note,
}: {
  label: string
  value: number
  tone?: string
  note?: string | null
}) {
  return (
    <div>
      <p className={cx('text-lg font-semibold leading-none', tone ?? 'text-ink-900')}>
        {value}
      </p>
      {/* Only the first letter: the named stats are written properly already,
          and the ones from the farm's own vocabulary arrive lower-case. */}
      <p className="mt-1 text-xs text-ink-500 first-letter:uppercase">{label}</p>
      {note ? <p className="text-xs text-amber-700">{note}</p> : null}
    </div>
  )
}

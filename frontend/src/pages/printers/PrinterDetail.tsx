/** One machine's own page: everything it reports, and a way to act on it.
 *
 *  Three tabs, not four. *Now* is what a person standing at the machine wants
 *  — what is wrong, the controls, the picture, the progress, the plates on it.
 *  *Queue* is what it will work through next. *Machine* is what it is rather
 *  than what it is doing, which barely changes and is what you need when
 *  something is broken.
 *
 *  "Everything" used to be a fourth tab of the same weight as those three. It
 *  is the flattened reply — the honest answer to "all available metrics", and
 *  worth keeping, because PrintFlow cannot know what a given build reports.
 *  But it is a developer's view, and giving it equal billing made a four-tab
 *  screen out of a three-question one. It is now a fold at the bottom of
 *  Machine, which is where its own facts already live.
 */
import { useState } from 'react'
import { api, errorMessage } from '../../lib/api'
import { JOB_STATUS_CLASSES } from '../../lib/format'
import type { FarmPrinter } from '../../lib/types'
import { Alert, Badge, Button, Modal, cx } from '../../components/ui'
import PrintFilePicker, { type FileChoice } from '../../components/PrintFilePicker'
import RawReplies from '../../components/RawReplies'
import PrinterControls from './Controls'
import PrintNow from './PrintNow'
import { LiveCamera } from './Camera'
import { FaultPanel } from './Faults'
import { QueueRow } from './Queue'
import { Readings, Swatch, duration, lowSpool, machineState, temperature } from './shared'

export default function PrinterDetail({
  printer,
  onClose,
  onPrinted,
  faultControls,
}: {
  printer: FarmPrinter
  onClose: () => void
  onPrinted: () => void | Promise<void>
  /** Whether this build offers anything to do about a fault. */
  faultControls: { clear: boolean; act: boolean }
}) {
  const [tab, setTab] = useState<'now' | 'queue' | 'machine'>('now')
  const [cancelling, setCancelling] = useState<string | null>(null)
  const [queueError, setQueueError] = useState<string | null>(null)
  const [picking, setPicking] = useState(false)
  const [chosen, setChosen] = useState<FileChoice | null>(null)
  const [sent, setSent] = useState<string | null>(null)
  const [raw, setRaw] = useState(false)
  const state = machineState(printer)
  const left = duration(printer.remaining_minutes)
  const faults = printer.faults ?? []

  // The picker and the confirmation are full panels of their own. Showing them
  // instead of this one rather than on top of it: stacked dialogs are two
  // Escape presses and an ambiguous backdrop, and there is nothing on the page
  // behind them worth reading while a file is being picked.
  if (picking) {
    return (
      <PrintFilePicker
        choice={{ printer_id: Number(printer.id), printer_models: [] }}
        onClose={() => setPicking(false)}
        onPick={(picked) => {
          setChosen(picked)
          setPicking(false)
        }}
      />
    )
  }
  if (chosen) {
    return (
      <PrintNow
        printer={printer}
        file={chosen}
        onClose={() => setChosen(null)}
        onDone={async (message) => {
          setChosen(null)
          setSent(message)
          await onPrinted()
        }}
      />
    )
  }

  return (
    <Modal open title={printer.name ?? `Printer ${printer.id}`} onClose={onClose} wide>
      <div className="mb-3 flex flex-wrap items-center gap-2 text-xs text-ink-500">
        <Badge className={state.tone}>{state.label}</Badge>
        {printer.model ? <Badge>{printer.model}</Badge> : null}
        {printer.serial ? <span className="font-mono">{printer.serial}</span> : null}
        <Button className="ml-auto" onClick={() => setPicking(true)}>
          Print a file
        </Button>
      </div>

      {sent ? (
        <div className="mb-3">
          <Alert tone="success">{sent}</Alert>
        </div>
      ) : null}

      <div className="mb-3 flex gap-1 border-b border-ink-200">
        {(
          [
            ['now', faults.length ? `Now (${faults.length} fault${faults.length === 1 ? '' : 's'})` : 'Now'],
            ['queue', `Queue (${printer.queue?.length ?? 0})`],
            ['machine', 'Machine'],
          ] as const
        ).map(([key, label]) => (
          <button
            key={key}
            type="button"
            onClick={() => setTab(key)}
            className={cx(
              '-mb-px border-b-2 px-3 py-1.5 text-sm',
              tab === key
                ? 'border-ink-800 font-medium text-ink-900'
                : 'border-transparent text-ink-500 hover:text-ink-800',
              key === 'now' && faults.length && tab !== key ? 'text-red-700' : '',
            )}
          >
            {label}
          </button>
        ))}
      </div>

      {tab === 'now' ? (
        <div className="space-y-3">
          {/* First, because this screen is opened by somebody who can see
              something going wrong and wants it to stop. */}
          <FaultPanel
            printerId={String(printer.id)}
            faults={faults}
            canClear={faultControls.clear}
            canAct={faultControls.act}
            onDone={onPrinted}
          />

          <PrinterControls printer={printer} onDone={onPrinted} />

          {printer.camera ? (
            <LiveCamera printer={printer} />
          ) : (
            <p className="text-xs text-ink-400">No camera on this machine.</p>
          )}

          {printer.progress !== null &&
          (printer.progress > 0 || state.label === 'printing') ? (
            <div>
              <div className="h-2 overflow-hidden rounded-full bg-ink-200">
                <div
                  className="h-full rounded-full bg-sky-500"
                  style={{ width: `${Math.min(100, Math.max(0, printer.progress))}%` }}
                />
              </div>
              <p className="mt-1 text-xs text-ink-500">
                {printer.progress}%{left ? ` · ${left}` : ''}
                {printer.layers
                  ? ` · layer ${printer.layer ?? '—'}/${printer.layers}`
                  : ''}
              </p>
            </div>
          ) : null}

          <Readings
            rows={[
              ['Printing', printer.current_file],
              ['Started', printer.print_started_at],
              ['Nozzle', temperature(printer.nozzle_temp, printer.nozzle_target)],
              ['Bed', temperature(printer.bed_temp, printer.bed_target)],
              ['Chamber', temperature(printer.chamber_temp, null)],
              ['Part fan', printer.fan_speed === null ? null : `${printer.fan_speed}%`],
              ['Speed', printer.speed_level],
              ['Light', printer.chamber_light],
              ['Door', printer.door_open],
            ]}
          />

          {/* The single scalar some builds send instead of a fault list. Where
              there is a list, it is already drawn above and this would repeat
              it. */}
          {printer.error && !faults.length ? (
            <Alert tone="error">{String(printer.error)}</Alert>
          ) : null}

          <div>
            <h3 className="text-sm font-semibold text-ink-800">
              PrintFlow plates on this machine
            </h3>
            {printer.plates.length ? (
              <div className="divide-y divide-ink-100">
                {printer.plates.map((job) => (
                  <div key={job.id} className="flex flex-wrap items-center gap-2 py-1.5 text-xs">
                    <Badge className={JOB_STATUS_CLASSES[job.status]}>{job.status}</Badge>
                    <span className="font-mono text-ink-900">#{job.order_number ?? '—'}</span>
                    <span className="min-w-0 flex-1 truncate text-ink-600">
                      {job.product_name ?? job.sku ?? '—'}
                    </span>
                    <span className="text-ink-500">
                      plate {job.plate_number ?? '—'} · {job.units_expected}u
                    </span>
                  </div>
                ))}
              </div>
            ) : (
              <p className="text-xs text-ink-400">
                None. Anything printing now was started somewhere other than
                PrintFlow — the machine still reports it above.
              </p>
            )}
          </div>
        </div>
      ) : null}

      {tab === 'queue' ? (
        <div className="space-y-3">
          <p className="text-xs text-ink-500">
            What this machine will work through, in the order it will do it.
            This is Bambuddy's own queue, so it includes anything sent from
            Bambuddy or from Print a file as well as the plates PrintFlow
            dispatched from orders.
          </p>
          {queueError ? <Alert tone="error">{queueError}</Alert> : null}
          {printer.queue?.length ? (
            <div className="divide-y divide-ink-100">
              {printer.queue.map((job, index) => (
                <QueueRow
                  key={String(job.id ?? index)}
                  job={job}
                  place={index + 1}
                  busy={cancelling === String(job.id)}
                  onCancel={
                    job.id === null
                      ? null
                      : async () => {
                          // Cancelling takes the job out of Bambuddy's queue,
                          // and where it came from an order the plate goes
                          // with it — a plate still marked queued for a job
                          // that is in no queue is a disagreement nobody
                          // notices until dispatch tries again.
                          if (
                            !window.confirm(
                              `Take ${job.name ?? 'this job'} out of ${
                                printer.name ?? 'this machine'
                              }'s queue?`,
                            )
                          )
                            return
                          setCancelling(String(job.id))
                          setQueueError(null)
                          try {
                            await api.del(
                              `/api/printers/${printer.id}/queue/${job.id}`,
                            )
                            await onPrinted()
                          } catch (err) {
                            setQueueError(errorMessage(err))
                          } finally {
                            setCancelling(null)
                          }
                        }
                  }
                />
              ))}
            </div>
          ) : (
            <p className="text-xs text-ink-400">Nothing queued on this machine.</p>
          )}
        </div>
      ) : null}

      {tab === 'machine' ? (
        <div className="space-y-3">
          <Readings
            rows={[
              ['Model', printer.model],
              ['Serial', printer.serial],
              ['Firmware', printer.firmware],
              ['Address', printer.ip],
              ['Online', printer.online],
              ['Nozzle', printer.nozzle_diameter ? `${printer.nozzle_diameter} mm` : null],
              ['Nozzle type', printer.nozzle_type],
              ['Wi-Fi', printer.wifi_signal],
              ['Prints completed', printer.prints_completed],
              ['Total print time', printer.total_print_time],
            ]}
          />

          <div>
            <h3 className="text-sm font-semibold text-ink-800">Filament</h3>
            {printer.filament?.length ? (
              <div className="mt-1 grid gap-1.5 sm:grid-cols-2">
                {printer.filament.map((spool) => (
                  <div
                    key={String(spool.slot)}
                    className={cx(
                      'flex items-center gap-2 rounded-md px-2 py-1.5 text-xs',
                      lowSpool(spool.remaining) ? 'bg-amber-50' : 'bg-ink-50',
                    )}
                  >
                    <span className="w-3 shrink-0 font-medium text-ink-700">
                      {spool.slot}
                    </span>
                    <Swatch spool={spool} size="md" />
                    {/* Empty rather than "unknown": a slot that reports nothing
                        may simply have nothing in it, and calling that an
                        unknown filament sends somebody to check a spool that
                        is not there. */}
                    <span className="min-w-0 truncate text-ink-900">
                      {spool.brand ?? spool.type ?? (
                        <span className="text-ink-400">empty</span>
                      )}
                    </span>
                    {/* The type as well as the brand, since "PLA Matte" is the
                        reel and "PLA" is what the slicer needs to agree with. */}
                    {spool.brand && spool.type && !spool.brand.includes(spool.type) ? (
                      <span className="shrink-0 text-ink-500">{spool.type}</span>
                    ) : null}
                    {spool.colour ? (
                      <span className="min-w-0 truncate text-ink-500">{spool.colour}</span>
                    ) : null}
                    {spool.remaining === null ? null : (
                      <span
                        className={cx(
                          'ml-auto',
                          lowSpool(spool.remaining)
                            ? 'font-medium text-amber-800'
                            : 'text-ink-500',
                        )}
                      >
                        {spool.remaining}%
                        {lowSpool(spool.remaining) ? ' · nearly empty' : ''}
                      </span>
                    )}
                  </div>
                ))}
              </div>
            ) : (
              // Empty is two very different things: a machine with nothing
              // loaded, and a build that keeps its AMS somewhere PrintFlow did
              // not look. Only the instance can tell them apart, so it is
              // asked rather than guessed at — the same move as the camera
              // panel. The reply below is the machine's own, unedited.
              <div className="mt-1 space-y-2">
                <p className="text-xs text-ink-500">
                  This machine reported no spools. That is either an empty
                  machine or an AMS somewhere PrintFlow has not been pointed
                  at — the reply below is what it actually sent. If there are
                  trays in it, that is a shape worth reporting.
                </p>
                <RawReplies endpoint="/api/printers/raw" />
              </div>
            )}
          </div>

          {/* The flattened reply. Folded rather than a tab of its own: it is
              the honest answer to "all available metrics" and worth keeping,
              but it is a developer's view and does not deserve equal billing
              with the three questions a person opens this screen to ask. */}
          <div className="border-t border-ink-200 pt-3">
            <button
              type="button"
              className="text-sm font-medium text-ink-700 hover:text-ink-900"
              onClick={() => setRaw((open) => !open)}
            >
              {raw ? 'Hide' : 'Show'} everything this machine sent (
              {Object.keys(printer.reported ?? {}).length})
            </button>
            {raw ? (
              <div className="mt-2 space-y-2">
                <p className="text-xs text-ink-500">
                  Every field this Bambuddy sent for this machine, flattened and
                  unedited. PrintFlow reads the handful it understands into the
                  pages above; the rest is here so nothing the instance knows is
                  hidden.
                </p>
                {Object.keys(printer.reported ?? {}).length ? (
                  <div className="overflow-hidden rounded-md ring-1 ring-ink-200">
                    <table className="w-full text-xs">
                      <tbody className="divide-y divide-ink-100">
                        {Object.entries(printer.reported)
                          .sort(([a], [b]) => a.localeCompare(b))
                          .map(([key, value]) => (
                            <tr key={key} className="odd:bg-ink-50">
                              <td className="w-1/2 break-all px-2 py-1 font-mono text-ink-600">
                                {key}
                              </td>
                              <td className="break-all px-2 py-1 text-ink-900">
                                {value === null ? '—' : String(value)}
                              </td>
                            </tr>
                          ))}
                      </tbody>
                    </table>
                  </div>
                ) : (
                  <Alert tone="warning">
                    This machine's row held nothing PrintFlow could flatten. The
                    raw replies below are what Bambuddy actually sent.
                  </Alert>
                )}
                <RawReplies endpoint="/api/printers/raw" />
              </div>
            ) : null}
          </div>
        </div>
      ) : null}
    </Modal>
  )
}

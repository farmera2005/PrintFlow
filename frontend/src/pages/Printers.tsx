/** The farm: every machine, what it is doing, and what PrintFlow put on it.
 *
 *  This file is the page — reading the farm, holding what the whole screen
 *  shares, and laying the parts out. Each part lives in ./printers: a card, a
 *  machine's own panel, the controls, the faults, the cameras, the queues.
 *  They were all in here, seventeen hundred lines of them, which made the one
 *  question this page answers — *which machine should I walk to* — hard to see
 *  in the code and, it turned out, hard to see on the screen.
 */
import { useCallback, useEffect, useState } from 'react'
import { api, errorMessage } from '../lib/api'
import type { FarmOverview, FarmPrinter, QueueJob } from '../lib/types'
import { Alert, Button, Card, EmptyState, Spinner, cx } from '../components/ui'
import RawReplies from '../components/RawReplies'
import PrinterCard from './printers/PrinterCard'
import PrinterDetail from './printers/PrinterDetail'
import { WhyNoCameras } from './printers/Camera'
import { Plate, QueueRow, UnplacedPlates } from './printers/Queue'
import { FINISHED, REFRESH_MS, clock, nextFinish, tally } from './printers/shared'

/** How the farm stands, in the page header.
 *
 *  Four numbers: how many machines there are, and how many of them are
 *  printing, free, or stopped half way. Not a dashboard — a dashboard above
 *  the cards is a band of totals that restates what the cards already say and
 *  pushes the farm down the screen. This is the line you read before deciding
 *  whether to look at the cards at all.
 *
 *  Counted from the same rule the badges on the cards use, so the header and
 *  the farm under it cannot disagree.
 *
 *  Offline is not one of the four, but it appears when there is one: a machine
 *  that is switched off is none of printing, idle or paused, so without it the
 *  numbers would simply fail to add up. Anything else — failed, or a word this
 *  build uses that PrintFlow has no name for — gets the same treatment, for
 *  the same reason: a machine in trouble must not be invisible in the one line
 *  that claims to account for all of them.
 */
function FarmTally({ printers }: { printers: FarmPrinter[] }) {
  const counts = tally(printers)
  const total = printers.length
  const next = nextFinish(printers)
  return (
    <div className="flex flex-wrap items-baseline gap-x-3 gap-y-0.5 text-xs text-ink-500">
      <Count n={total} label={total === 1 ? 'printer' : 'printers'} tone="text-ink-900" />
      <Count n={counts.printing} label="printing" tone="text-amber-700" />
      <Count n={counts.idle} label="idle" tone="text-emerald-700" />
      <Count n={counts.paused} label="paused" tone="text-orange-700" />
      {counts.offline ? (
        <Count n={counts.offline} label="offline" tone="text-ink-500" />
      ) : null}
      {counts.failed ? <Count n={counts.failed} label="failed" tone="text-red-700" /> : null}
      {counts.unknown ? (
        <Count
          n={counts.unknown}
          label="not saying"
          tone="text-sky-700"
          title="These machines are reachable but reported nothing PrintFlow could read as a state."
        />
      ) : null}

      {/* How long before a machine wants somebody. A time rather than a count,
          so it is fenced off from the tally — and absent rather than dashed
          when nothing is printing, because "no print is finishing" is what an
          empty space already says and a "—" only makes you look twice. */}
      {next ? (
        <>
          <span aria-hidden className="hidden h-3.5 w-px self-center bg-ink-200 sm:block" />
          <span
            className="whitespace-nowrap"
            title={`${next.printer.name ?? `Printer ${next.printer.id}`} finishes first${
              counts.printing > 1 ? ` of the ${counts.printing} printing` : ''
            }`}
          >
            <span className="text-sm font-semibold text-sky-700">{clock(next.minutes)}</span>{' '}
            <span>till the next one finishes</span>
          </span>
        </>
      ) : null}
    </div>
  )
}

function Count({
  n,
  label,
  tone,
  title,
}: {
  n: number
  label: string
  tone: string
  title?: string
}) {
  return (
    <span title={title} className="whitespace-nowrap">
      <span className={cx('text-sm font-semibold', tone)}>{n}</span>{' '}
      <span>{label}</span>
    </span>
  )
}

export default function Printers() {
  const [farm, setFarm] = useState<FarmOverview | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState<string | null>(null)
  const [showFinished, setShowFinished] = useState(false)
  // Every farm read is also when the cards want a new picture.
  const [tick, setTick] = useState(0)
  const [watching, setWatching] = useState<string | null>(null)
  // Machines whose camera was offered and did not answer. A farm where none of
  // them answered is a farm with a question to ask, not ten broken cards.
  const [blind, setBlind] = useState<string[]>([])

  const load = useCallback(async () => {
    try {
      setFarm(await api.get<FarmOverview>('/api/printers'))
      setTick((n) => n + 1)
      setError(null)
    } catch (err) {
      setError(errorMessage(err))
    }
  }, [])

  useEffect(() => {
    load()
    const timer = setInterval(load, REFRESH_MS)
    return () => clearInterval(timer)
  }, [load])

  const act = async (jobId: string, action: 'requeue' | 'cancel') => {
    setBusy(jobId)
    try {
      await api.post(`/api/print-jobs/${jobId}/${action}`)
      await load()
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setBusy(null)
    }
  }

  const dispatchAll = async () => {
    setBusy('dispatch')
    try {
      await api.post('/api/print-jobs/dispatch')
      await load()
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setBusy(null)
    }
  }

  const plate = (job: QueueJob) => (
    <Plate key={job.id} job={job} busy={busy === job.id} onAct={act} />
  )
  // On a machine card the time a plate was created says nothing the machine's
  // own progress does not; in a list with no machine to look at, it does.
  const cardPlate = (job: QueueJob) => (
    <Plate key={job.id} job={job} busy={busy === job.id} onAct={act} compact />
  )

  const watched =
    (farm?.printers ?? []).find((row) => String(row.id) === watching) ?? null
  // Whether any machine is actually showing one.
  const showing = (farm?.printers ?? []).some(
    (row) => row.camera && !blind.includes(String(row.id)),
  )
  const pending = (farm?.plates ?? []).filter((job) => job.status === 'pending')
  const finished = (farm?.plates ?? []).filter((job) => FINISHED.includes(job.status))

  return (
    <div className="h-full overflow-y-auto p-3 sm:p-6">
      <div className="mx-auto max-w-6xl space-y-4">
        <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
          <h1 className="text-lg font-semibold text-ink-900">Printers</h1>
          {farm ? <FarmTally printers={farm.printers} /> : null}
          <div className="ml-auto flex gap-1.5">
            <Button size="sm" variant="ghost" onClick={load}>
              Refresh
            </Button>
            {pending.length ? (
              <Button variant="primary" onClick={dispatchAll} disabled={busy === 'dispatch'}>
                {busy === 'dispatch'
                  ? 'Sending…'
                  : `Send ${pending.length} waiting plate${pending.length === 1 ? '' : 's'}`}
              </Button>
            ) : null}
          </div>
        </div>

        {error ? <Alert tone="error">{error}</Alert> : null}
        {farm?.error ? (
          <Alert tone="warning">
            The farm could not be read — {farm.error} The plates below are PrintFlow's
            own record and are still correct; only what each machine is doing is missing.
          </Alert>
        ) : null}
        {farm?.detail_error ? (
          <Alert tone="warning">
            One machine would not answer: {farm.detail_error}
          </Alert>
        ) : null}

        {/* Nothing above the cards but PrintFlow's own troubles — a farm that
            could not be read, a machine that would not answer. What a machine
            says is wrong with *itself* is on its card, where the machine is. */}

        {!farm ? (
          <div className="flex justify-center py-10">
            <Spinner className="h-6 w-6" />
          </div>
        ) : (
          <>
            {farm.printers.length === 0 ? (
              <EmptyState
                title={farm.error ? 'The farm could not be read' : 'Bambuddy listed no printers'}
                description={
                  farm.error
                    ? 'Check the connection under Settings → Bambuddy.'
                    : 'Every machine Bambuddy knows about appears here. If yours are missing, the printers endpoint may be pointed at the wrong path — Settings → Bambuddy → Advanced.'
                }
              />
            ) : (
              <div className="grid items-start gap-3 md:grid-cols-2 xl:grid-cols-3">
                {farm.printers.map((printer) => (
                  <PrinterCard
                    key={String(printer.id ?? printer.name)}
                    printer={printer}
                    renderPlate={cardPlate}
                    tick={tick}
                    onWatch={() => setWatching(String(printer.id))}
                    onBlind={() =>
                      setBlind((seen) =>
                        seen.includes(String(printer.id))
                          ? seen
                          : [...seen, String(printer.id)],
                      )
                    }
                    onControl={load}
                  />
                ))}
              </div>
            )}

            {farm.printers.length > 0 && !farm.error && !showing ? <WhyNoCameras /> : null}

            {!farm.live && farm.printers.length > 0 && !farm.error ? (
              <Card className="space-y-2 p-3">
                <p className="text-sm text-ink-700">
                  Bambuddy listed the machines but said nothing about what any of them
                  is doing — no state, no progress, no temperatures.
                </p>
                <p className="text-xs text-ink-500">
                  Some builds keep the live readings on a per-printer endpoint instead
                  of the farm listing. PrintFlow asks for that one too and it answered
                  with nothing either, so the readings are somewhere it has not been
                  pointed at. The replies below say where they are not.
                </p>
                <RawReplies endpoint="/api/printers/raw" />
              </Card>
            ) : null}

            {/* Queued on no machine in particular. Bambuddy sends these to
                whichever comes free, so they belong to the farm rather than to
                any card — and a job nobody can see is a job nobody cancels. */}
            {farm.queue_unassigned?.length ? (
              <Card className="p-3">
                <h2 className="text-sm font-semibold text-ink-800">
                  Queued, machine not decided
                </h2>
                <p className="text-xs text-ink-500">
                  Bambuddy will send these to whichever machine comes free.
                </p>
                <div className="mt-2 divide-y divide-ink-100">
                  {farm.queue_unassigned.map((job, index) => (
                    <QueueRow
                      key={String(job.id ?? index)}
                      job={job}
                      place={index + 1}
                      busy={false}
                      onCancel={null}
                    />
                  ))}
                </div>
              </Card>
            ) : null}

            {farm.queue_error ? (
              <Alert tone="warning">
                The machines answered but their queue did not:{' '}
                {farm.queue_error} The cards below are still what each printer
                is doing; only what is lined up behind it is missing.
              </Alert>
            ) : null}

            <UnplacedPlates plates={farm.unplaced} renderPlate={plate} />

            {finished.length ? (
              <Card className="p-3">
                <button
                  type="button"
                  className="text-sm font-medium text-ink-700"
                  onClick={() => setShowFinished((open) => !open)}
                >
                  {showFinished ? 'Hide' : 'Show'} {finished.length} finished plate
                  {finished.length === 1 ? '' : 's'}
                </button>
                {showFinished ? (
                  <div className="mt-2 divide-y divide-ink-200">
                    {finished.map(plate)}
                  </div>
                ) : null}
              </Card>
            ) : null}
          </>
        )}
      </div>

      {watched ? (
        <PrinterDetail
          printer={watched}
          onClose={() => setWatching(null)}
          onPrinted={load}
          faultControls={farm?.fault_controls ?? { clear: false, act: false }}
        />
      ) : null}
    </div>
  )
}

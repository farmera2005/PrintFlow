/** The lines of work: the machine's own queue, and PrintFlow's plates.
 *
 *  Two different lists that look alike and must not be confused. The queue is
 *  Bambuddy's — everything on a machine, including what somebody sent from
 *  Bambuddy's own screen — and the plates are PrintFlow's record of what an
 *  order asked for. Each row says which it is, because a queue showing only
 *  PrintFlow's half would describe a busy machine as free.
 */
import { JOB_STATUS_CLASSES, formatDateTime } from '../../lib/format'
import type { QueueJob, QueuedJob } from '../../lib/types'
import { Badge, Button, Card, cx } from '../../components/ui'

/** One job in a machine's line.
 *
 *  Deliberately says where each row came from. A queue that shows only the
 *  jobs PrintFlow dispatched would describe a machine as free while it works
 *  through six of somebody's test pieces — and one that shows them all without
 *  saying which is which looks like a list of orders that lost their numbers. */
export function QueueRow({
  job,
  place,
  onCancel,
  busy,
}: {
  job: QueuedJob
  /** 1 for the one printing or next up. */
  place: number
  onCancel: (() => void) | null
  busy: boolean
}) {
  const running = ['printing', 'running', 'active', 'started', 'in_progress'].includes(
    String(job.status ?? '').toLowerCase(),
  )
  return (
    <div className="flex flex-wrap items-center gap-x-2 gap-y-1 py-1.5 text-xs">
      <span
        className={cx(
          'w-5 shrink-0 text-center font-mono',
          running ? 'text-amber-800' : 'text-ink-400',
        )}
        title={running ? 'Printing now' : `Number ${place} in the queue`}
      >
        {running ? '▶' : place}
      </span>
      <span className="min-w-0 flex-1 truncate text-ink-800" title={job.name ?? ''}>
        {job.name ?? job.file_path ?? `job ${job.id ?? '—'}`}
      </span>
      {job.plate_number ? (
        <span className="shrink-0 text-ink-500">plate {job.plate_number}</span>
      ) : null}
      {job.from_order ? (
        <Badge className="bg-sky-100 text-sky-800 ring-sky-300">
          #{job.order_number ?? '—'}
        </Badge>
      ) : (
        <Badge className="bg-ink-100 text-ink-600 ring-ink-300">not an order</Badge>
      )}
      {onCancel ? (
        <Button size="sm" variant="ghost" onClick={onCancel} disabled={busy}>
          {busy ? '…' : 'Cancel'}
        </Button>
      ) : null}
      {job.error ? <p className="w-full text-red-700">{String(job.error)}</p> : null}
    </div>
  )
}

/** Plates with no machine — waiting to be sent, or on a printer that is gone.
 *
 *  These are the ones nobody would otherwise see: a plate that found no machine
 *  of a model it can print on sits here indefinitely, and the fix is usually to
 *  plug something in or to attach another file to the product. */
export function UnplacedPlates({
  plates,
  renderPlate,
}: {
  plates: QueueJob[]
  renderPlate: (job: QueueJob) => JSX.Element
}) {
  if (!plates.length) return null
  return (
    <Card className="p-3">
      <h2 className="text-sm font-semibold text-ink-800">Not on a machine</h2>
      <p className="text-xs text-ink-500">
        Waiting to be sent, or sent to a printer the farm no longer lists. A plate
        that names printer models with none on the farm stays here until one of
        them appears.
      </p>
      <div className="mt-2 divide-y divide-ink-200">{plates.map(renderPlate)}</div>
    </Card>
  )
}

export function Plate({
  job,
  busy,
  onAct,
  compact = false,
}: {
  job: QueueJob
  busy: boolean
  onAct: (jobId: string, action: 'requeue' | 'cancel') => void
  compact?: boolean
}) {
  return (
    <div className="flex flex-wrap items-center gap-x-2 gap-y-1 py-1.5 text-xs">
      <Badge className={JOB_STATUS_CLASSES[job.status]}>{job.status}</Badge>
      <span className="font-mono text-ink-900">#{job.order_number ?? '—'}</span>
      <span className="min-w-0 flex-1 truncate text-ink-600" title={job.product_name ?? ''}>
        {job.product_name ?? job.sku ?? '—'}
      </span>
      {job.file_label ? (
        <span className="max-w-44 truncate text-ink-500" title={job.file_label}>
          {job.file_label}
        </span>
      ) : null}
      <span className="text-ink-500">
        plate {job.plate_number ?? '—'} · {job.units_expected}u
      </span>
      {job.printer_id === null && job.printer_models.length ? (
        <span className="text-ink-500">needs {job.printer_models.join(', ')}</span>
      ) : null}
      {compact ? null : (
        <span className="text-ink-400">
          {formatDateTime(job.completed_at ?? job.queued_at ?? job.created_at)}
        </span>
      )}
      <div className="flex gap-1">
        {['failed', 'cancelled'].includes(job.status) ? (
          <Button size="sm" onClick={() => onAct(job.id, 'requeue')} disabled={busy}>
            Re-queue
          </Button>
        ) : null}
        {['pending', 'queued', 'printing'].includes(job.status) ? (
          <Button size="sm" variant="ghost" onClick={() => onAct(job.id, 'cancel')} disabled={busy}>
            Cancel
          </Button>
        ) : null}
      </div>
      {job.error ? <p className="w-full text-red-700">{job.error}</p> : null}
    </div>
  )
}

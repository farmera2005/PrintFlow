/** Send a file straight to this machine — the reprint, the test piece.
 *
 *  Nothing here touches an order. It goes into Bambuddy's queue for this
 *  machine and the plate has to be cleared by hand like any other.
 */
import { useState } from 'react'
import { api, errorMessage } from '../../lib/api'
import type { FarmPrinter } from '../../lib/types'
import { Alert, Button, Field, Modal, inputClass } from '../../components/ui'
import type { FileChoice } from '../../components/PrintFilePicker'
import { machineState } from './shared'

/** Send a file straight to this machine — the reprint, the test piece.
 *
 *  A confirmation step rather than printing the moment a file is picked: this
 *  spends filament on a machine that may have something on it already, and the
 *  file list is close enough together that the wrong row is one scroll away.
 *  Nothing here touches an order; the plate is Bambuddy's from the moment it
 *  is queued, which is why the panel says so. */
export default function PrintNow({
  printer,
  file,
  onClose,
  onDone,
}: {
  printer: FarmPrinter
  file: FileChoice
  onClose: () => void
  onDone: (message: string) => void | Promise<void>
}) {
  const [plateNumber, setPlateNumber] = useState(1)
  const [copies, setCopies] = useState(1)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const busyNow = machineState(printer).label === 'printing'

  // One id for as long as this dialog is open, so pressing Print again after a
  // failure is the *same* request rather than a second one. The case that
  // matters is not a double click: it is an answer that never arrives —
  // a proxy timing out, a tunnel dropping — where the plate may well already
  // be on the machine and nothing here can tell.
  const [requestId] = useState(() =>
    typeof crypto !== 'undefined' && 'randomUUID' in crypto
      ? crypto.randomUUID()
      : `${Date.now()}-${Math.random().toString(16).slice(2)}`,
  )

  const send = async () => {
    setBusy(true)
    setError(null)
    try {
      const result = await api.post<{ copies: number; already_done?: boolean }>(
        `/api/printers/${printer.id}/print`,
        {
          bambuddy_archive_id: file.archive_id,
          bambuddy_file_path: file.file_path,
          name: file.name,
          plate_number: plateNumber,
          copies,
          request_id: requestId,
        },
      )
      const where = printer.name ?? `printer ${printer.id}`
      await onDone(
        result.already_done
          ? `${file.name} had already gone to ${where} — the error was the reply ` +
            `going missing, not the print. Nothing was sent twice.`
          : `Sent ${file.name} to ${where}` +
            `${result.copies > 1 ? ` — ${result.copies} copies` : ''}.`,
      )
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Modal open title="Print this now" onClose={onClose}>
      <div className="space-y-3">
        <p className="text-sm text-ink-700">
          <span className="font-medium">{file.name}</span> on{' '}
          <span className="font-medium">{printer.name ?? `printer ${printer.id}`}</span>.
        </p>

        {busyNow ? (
          <Alert tone="warning">
            This machine is printing something. Bambuddy will hold the file in
            its queue until the plate on it now is finished and cleared.
          </Alert>
        ) : null}

        <div className="grid gap-3 sm:grid-cols-2">
          <Field label="Plate" hint="Which plate inside the file.">
            <input
              className={inputClass}
              type="number"
              min={1}
              value={plateNumber}
              onChange={(event) => setPlateNumber(Math.max(1, Number(event.target.value) || 1))}
            />
          </Field>
          <Field label="Copies" hint="Queued one after another.">
            <input
              className={inputClass}
              type="number"
              min={1}
              max={50}
              value={copies}
              onChange={(event) =>
                setCopies(Math.min(50, Math.max(1, Number(event.target.value) || 1)))
              }
            />
          </Field>
        </div>

        {error ? (
          <div className="space-y-2">
            <Alert tone="error">{error}</Alert>
            <p className="text-xs text-ink-600">
              Press Print again — it is safe. This is the same request, so if
              the plate did reach the machine and only the answer went missing,
              PrintFlow will say so rather than sending it a second time.
            </p>
          </div>
        ) : null}

        <p className="text-xs text-ink-500">
          This is not attached to an order and will not count towards one. It
          goes into Bambuddy's queue for this machine, and the plate has to be
          cleared by hand like any other.
        </p>

        <div className="flex justify-end gap-2">
          <Button variant="ghost" onClick={onClose} disabled={busy}>
            Cancel
          </Button>
          <Button variant="primary" onClick={send} disabled={busy}>
            {busy ? 'Sending…' : copies > 1 ? `Print ${copies} copies` : 'Print'}
          </Button>
        </div>
      </div>
    </Modal>
  )
}

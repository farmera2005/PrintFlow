/** The pictures: one frame on a card, a stream of frames on the machine's page.
 *
 *  Every camera PrintFlow can reach is behind Bambuddy's API key and on the
 *  shop LAN, so the picture is proxied. Proxying a live stream would mean one
 *  socket per card held open for as long as the tab is, so a card gets one
 *  frame per farm read and the enlarged view — where somebody is actually
 *  watching one machine — asks again every second.
 */
import { useEffect, useState } from 'react'
import { api, errorMessage } from '../../lib/api'
import type { CameraReport, FarmPrinter } from '../../lib/types'
import { Alert, Button, Card, Spinner } from '../../components/ui'

/** The picture on a card: one frame, replaced whenever the farm is re-read.
 *
 *  A frame rather than a live stream. Every camera PrintFlow can reach is
 *  behind Bambuddy's API key and on the shop LAN, so the picture is proxied;
 *  proxying a live stream would mean one socket per card held open for as long
 *  as the tab is, which is a lot to spend on a card the size of a stamp. The
 *  enlarged view, where somebody is actually watching, refreshes every second.
 *
 *  A camera that fails is not an error worth a banner — a machine may simply
 *  not have one. It takes the space back and says so, once. */
export function CameraView({
  printer,
  tick,
  onWatch,
  onBlind,
}: {
  printer: FarmPrinter
  tick: number
  onWatch: () => void
  onBlind: () => void
}) {
  const [broken, setBroken] = useState(false)

  useEffect(() => setBroken(false), [printer.id])

  if (!printer.camera) {
    // A camera the build named but PrintFlow will not fetch: it points
    // somewhere other than Bambuddy, and a browser on that network may still
    // reach it even though the server here should not go looking.
    return printer.camera_url ? (
      <a
        className="text-xs text-sky-700 underline"
        href={printer.camera_url}
        target="_blank"
        rel="noreferrer"
      >
        Camera (opens on your network)
      </a>
    ) : null
  }

  if (broken) {
    return <p className="text-xs text-ink-400">No camera on this machine.</p>
  }

  return (
    <button
      type="button"
      onClick={onWatch}
      className="block overflow-hidden rounded-md bg-ink-900"
      title="Watch this machine"
    >
      <img
        src={`/api/printers/${printer.id}/camera?t=${tick}`}
        alt={`Camera on ${printer.name ?? 'this printer'}`}
        className="h-32 w-full object-cover"
        onError={() => {
          setBroken(true)
          onBlind()
        }}
      />
    </button>
  )
}

/** Why the farm has no pictures on it — asked of the instance, not guessed.
 *
 *  Four causes look identical from a card with nothing on it: the build has no
 *  camera, it has one under a name PrintFlow does not recognise, it has one
 *  that is not in its OpenAPI document at all, or it has one that answers with
 *  something that is not a picture. Each has a different fix, and only the
 *  instance can tell them apart. */
export function WhyNoCameras() {
  const [report, setReport] = useState<CameraReport | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  const ask = (again: boolean) => {
    setBusy(true)
    api
      .get<CameraReport>(`/api/printers/cameras${again ? '?again=true' : ''}`)
      .then((data) => {
        setReport(data)
        setError(null)
      })
      .catch((err) => setError(errorMessage(err)))
      .finally(() => setBusy(false))
  }

  return (
    <Card className="space-y-2 p-3">
      <div className="flex flex-wrap items-center gap-2">
        <h2 className="text-sm font-semibold text-ink-800">No cameras</h2>
        <p className="min-w-48 flex-1 text-xs text-ink-500">
          Nothing on these cards is showing a picture.
        </p>
        <Button size="sm" variant="ghost" onClick={() => ask(false)} disabled={busy}>
          {busy ? 'Asking…' : 'Why?'}
        </Button>
        {report ? (
          <Button size="sm" onClick={() => ask(true)} disabled={busy}>
            Look again
          </Button>
        ) : null}
      </div>

      {error ? <Alert tone="error">{error}</Alert> : null}

      {report ? (
        <div className="space-y-2 text-xs text-ink-600">
          <p>
            {report.candidates.length === 0
              ? `This Bambuddy's own document (${report.spec_path ?? 'unknown'}) mentions no
                 camera endpoint at all. Either the build has none, or it serves one
                 that is not in the document — in which case naming the path under
                 Settings → Bambuddy → Advanced as "One printer's camera" is the fix,
                 then press Look again.`
              : `The instance serves the endpoints below. If one of them is the camera
                 and PrintFlow picked the wrong one, put it under Settings → Bambuddy →
                 Advanced as "One printer's camera", with {printer_id} where the machine
                 goes, then press Look again.`}
          </p>
          <p>
            Currently calling <span className="font-mono">{report.path}</span> —{' '}
            {report.source}.
          </p>

          {report.candidates.length ? (
            <ul className="space-y-0.5 font-mono">
              {report.candidates.map((row) => (
                <li key={row.path}>
                  {row.path}{' '}
                  <span className="text-ink-400">{row.methods.join(', ')}</span>
                </li>
              ))}
            </ul>
          ) : null}

          {report.probe ? (
            <div className="space-y-1">
              <p>
                Asked <span className="font-mono">{report.probe.endpoint}</span>
                {report.probe.printer ? ` (${report.probe.printer})` : ''}:
              </p>
              <pre className="max-h-48 overflow-auto rounded-md bg-ink-900 p-2 text-[11px] leading-snug text-ink-100">
                {JSON.stringify(report.probe, null, 2)}
              </pre>
            </div>
          ) : null}
        </div>
      ) : null}
    </Card>
  )
}

/** The picture, bigger and much more often, because somebody is watching.
 *
 *  Once a second. It is still frames rather than a stream for the same reason
 *  as the cards, but here the cost is one machine for as long as the panel is
 *  open rather than the whole farm for as long as the tab is. */
export function LiveCamera({ printer }: { printer: FarmPrinter }) {
  const [shown, setShown] = useState<string | null>(null)
  const [broken, setBroken] = useState(false)

  // Each frame is fetched out of sight and only swapped in once it has
  // arrived, so the picture never blinks through empty. And the next one is
  // asked for a second after the last one landed rather than on a metronome —
  // a slow camera should fall behind, not accumulate requests.
  useEffect(() => {
    let live = true
    let timer: number | undefined
    let frame = 0

    const next = () => {
      const url = `/api/printers/${printer.id}/camera?t=${Date.now()}.${frame++}`
      const image = new Image()
      image.onload = () => {
        if (!live) return
        setShown(url)
        setBroken(false)
        timer = window.setTimeout(next, 1000)
      }
      image.onerror = () => {
        if (!live) return
        setBroken(true)
        // Keep trying, slowly: a camera comes back when its machine wakes up.
        timer = window.setTimeout(next, 5000)
      }
      image.src = url
    }

    next()
    return () => {
      live = false
      window.clearTimeout(timer)
    }
  }, [printer.id])

  return (
    <div>
      {shown ? (
        <img
          src={shown}
          alt={`Camera on ${printer.name ?? 'this printer'}`}
          className="max-h-[50vh] w-full rounded-md bg-ink-900 object-contain"
        />
      ) : broken ? null : (
        <div className="flex h-64 items-center justify-center rounded-md bg-ink-900">
          <Spinner className="h-6 w-6" />
        </div>
      )}

      {broken ? (
        <div className="mt-2">
          <Alert tone="warning">
            The camera is not answering{shown ? ' any more' : ''}. It may be off,
            or this machine may not have one — PrintFlow keeps asking.
          </Alert>
        </div>
      ) : (
        <p className="mt-1 text-xs text-ink-500">
          A new picture every second, taken through PrintFlow — the camera
          itself is on the shop network and behind Bambuddy's key.
        </p>
      )}
    </div>
  )
}

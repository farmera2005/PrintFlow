/** Pause, Resume, Stop — and whatever else this Bambuddy turned out to offer.
 *
 *  Which buttons exist is the instance's answer, read off its own API document,
 *  so a build that cannot pause a print shows no Pause rather than one that
 *  does nothing. Which are pressable is what the machine is doing: Resume on a
 *  printing machine is a question with no answer.
 *
 *  What does not apply stays put, greyed, with the reason on it. Showing only
 *  what applies would rearrange the row between the glance and the click, on a
 *  page that refreshes every fifteen seconds, next to a button that ends a
 *  print.
 *
 *  A control that needs a value asks for it. That is the half that was
 *  missing: Bambuddy's chamber light wants `on=true|false` and its print speed
 *  wants a mode between 1 and 4, and both were drawn as bare buttons that
 *  POSTed nothing — so pressing either could only ever answer 422. The
 *  document says what each one takes, and these fields are built from it
 *  rather than from a list kept here, because the list would be wrong on the
 *  next build.
 *
 *  Two shapes, because the two places are different questions. On a card it is
 *  a glance across ten machines, so it is three small glyphs and a ⋯ for the
 *  rest — words there would be fifty labels competing with the readings that
 *  are the reason to look. On the machine's own page there is one machine and
 *  room to read, so everything is spelled out.
 */
import { useEffect, useState } from 'react'
import { api, errorMessage } from '../../lib/api'
import type { ControlInput, FarmPrinter, PrinterControl } from '../../lib/types'
import { Button, Field, Modal, Spinner, cx, inputClass } from '../../components/ui'

type Values = Record<string, string | number | boolean>

function ControlGlyph({ action }: { action: string }) {
  const paths: Record<string, JSX.Element> = {
    pause: <path d="M9 5v14M15 5v14" />,
    resume: <path d="M7 4.5 19 12 7 19.5Z" />,
    stop: <rect x="6" y="6" width="12" height="12" rx="1.5" />,
    // The plate coming off the bed, not a wastebasket: this tells the machine
    // the print has been taken away, and a bin would read as throwing it out.
    clear_plate: <path d="M4 19h16M12 4v9m0-9 3.5 3.5M12 4 8.5 7.5" />,
  }
  return (
    <svg
      viewBox="0 0 24 24"
      fill={action === 'stop' || action === 'resume' ? 'currentColor' : 'none'}
      stroke="currentColor"
      strokeWidth="2"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      className="h-3.5 w-3.5"
    >
      {paths[action] ?? <circle cx="12" cy="12" r="7" />}
    </svg>
  )
}

/** Pause and Resume are one slot, because they are never both available.
 *
 *  Two buttons of which one is permanently dead is a button's worth of card
 *  spent saying nothing. The slot shows whichever applies, and falls back to
 *  Pause when neither does, so the position never moves — the point of not
 *  hiding a control that does not apply is that Stop must not slide under the
 *  cursor between the glance and the click.
 */
export function runSlot(controls: PrinterControl[]): PrinterControl | null {
  const pause = controls.find((c) => c.action === 'pause')
  const resume = controls.find((c) => c.action === 'resume')
  return [pause, resume].find((c) => c?.enabled) ?? pause ?? resume ?? null
}

/** What to start a form with: the document's own defaults, and nothing else.
 *
 *  A required field is left empty on purpose. Pre-filling it with a plausible
 *  number would mean the operator confirms a value they never chose, on a
 *  machine that may be mid-print. */
function opening(inputs: ControlInput[]): Values {
  const values: Values = {}
  for (const field of inputs) {
    if (field.default !== null) values[field.name] = field.default
    else if (field.type === 'boolean') values[field.name] = true
    else if (field.choices?.length) values[field.name] = field.choices[0]
  }
  return values
}

/** Whether everything required has been filled in. */
function ready(inputs: ControlInput[], values: Values): boolean {
  return inputs.every(
    (field) =>
      !field.required ||
      (values[field.name] !== undefined && values[field.name] !== ''),
  )
}

/** The only control whose form is not worth showing: a single on/off.
 *
 *  "Light… On / Off" in a menu is two presses for a toggle, so the menu
 *  offers On and Off directly and the form never opens. */
function isToggle(control: PrinterControl): boolean {
  return (
    control.inputs.length === 1 &&
    control.inputs[0].type === 'boolean' &&
    control.inputs[0].required
  )
}

function OneInput({
  field,
  value,
  onChange,
}: {
  field: ControlInput
  value: string | number | boolean | undefined
  onChange: (next: string | number | boolean) => void
}) {
  const hint =
    field.help ??
    (field.minimum !== null && field.maximum !== null
      ? `${field.minimum} to ${field.maximum}`
      : null)

  if (field.type === 'boolean') {
    return (
      <Field label={field.label} hint={hint}>
        <div className="flex gap-1.5">
          {[true, false].map((choice) => (
            <Button
              key={String(choice)}
              size="sm"
              variant={value === choice ? 'primary' : 'secondary'}
              onClick={() => onChange(choice)}
            >
              {choice ? 'On' : 'Off'}
            </Button>
          ))}
        </div>
      </Field>
    )
  }

  if (field.choices?.length) {
    return (
      <Field label={field.label} hint={hint}>
        <select
          className={inputClass}
          value={String(value ?? '')}
          onChange={(event) => onChange(event.target.value)}
        >
          <option value="">Choose…</option>
          {field.choices.map((choice) => (
            <option key={String(choice)} value={String(choice)}>
              {String(choice)}
            </option>
          ))}
        </select>
      </Field>
    )
  }

  if (field.type === 'integer' || field.type === 'number') {
    return (
      <Field label={field.label} hint={hint}>
        <input
          className={inputClass}
          type="number"
          step={field.type === 'integer' ? 1 : 'any'}
          min={field.minimum ?? undefined}
          max={field.maximum ?? undefined}
          value={value === undefined ? '' : String(value)}
          onChange={(event) =>
            onChange(event.target.value === '' ? '' : Number(event.target.value))
          }
        />
      </Field>
    )
  }

  return (
    <Field label={field.label} hint={hint}>
      <input
        className={inputClass}
        value={value === undefined ? '' : String(value)}
        onChange={(event) => onChange(event.target.value)}
      />
    </Field>
  )
}

export default function PrinterControls({
  printer,
  onDone,
  compact,
  className,
}: {
  printer: FarmPrinter
  onDone: () => Promise<void> | void
  /** The card. Glyphs and an overflow, rather than a row of labels. */
  compact?: boolean
  className?: string
}) {
  const [busy, setBusy] = useState<string | null>(null)
  const [asking, setAsking] = useState<PrinterControl | null>(null)
  const [values, setValues] = useState<Values>({})
  const [failed, setFailed] = useState<string | null>(null)
  const [open, setOpen] = useState(false)
  // What the last press actually did, since most of these change nothing on
  // screen for a second or two and a button that looks inert gets pressed again.
  // It goes again shortly after: the card is left up for hours, and "Pause sent"
  // still sitting there at teatime is a note about something else.
  const [said, setSaid] = useState<string | null>(null)
  useEffect(() => {
    if (!said) return
    const timer = setTimeout(() => setSaid(null), 6000)
    return () => clearTimeout(timer)
  }, [said])
  // Anywhere else on the page closes the overflow. A menu that only closes by
  // pressing the button that opened it is a menu left open across the farm.
  //
  // Registered on the next tick rather than letting the opening press stop
  // itself from bubbling. Stopping it does keep this menu open, but it also
  // hides the press from every *other* card's listener — so opening a second
  // machine's menu left the first one hanging over the farm.
  useEffect(() => {
    if (!open) return
    const shut = () => setOpen(false)
    const timer = window.setTimeout(() => window.addEventListener('click', shut), 0)
    return () => {
      window.clearTimeout(timer)
      window.removeEventListener('click', shut)
    }
  }, [open])

  if (!printer.controls?.length || printer.id === null) return null

  const send = async (control: PrinterControl, given: Values = {}) => {
    setAsking(null)
    setOpen(false)
    setBusy(control.action)
    setFailed(null)
    setSaid(null)
    try {
      await api.post(`/api/printers/${printer.id}/control/${control.action}`, {
        values: given,
      })
      // What it was told, not just that it was told something: "Speed sent" and
      // "Speed set to 4" are different notes to find a minute later.
      const what = Object.values(given)
        .map((value) => (typeof value === 'boolean' ? (value ? 'on' : 'off') : String(value)))
        .join(' ')
      setSaid(what ? `${control.label} ${what} sent` : `${control.label} sent`)
      await onDone()
    } catch (err) {
      setFailed(errorMessage(err))
    } finally {
      setBusy(null)
    }
  }

  const press = (control: PrinterControl) => {
    if (control.inputs.length) {
      setValues(opening(control.inputs))
      setAsking(control)
      setOpen(false)
      return
    }
    if (control.confirm) {
      setAsking(control)
      setOpen(false)
      return
    }
    send(control)
  }

  const here = (rows: (PrinterControl | null | undefined)[]) =>
    rows.filter((row): row is PrinterControl => !!row)
  // The headline slots. A build offering none of them simply has none.
  const headline = here([
    runSlot(printer.controls),
    ...printer.controls.filter((c) => c.group === 'primary' && c.action !== 'pause' && c.action !== 'resume'),
  ])
  // Everything that is not one of the headline controls. On the card it goes
  // behind ⋯; on the machine's own page it is simply the rest of the row.
  const rest = printer.controls.filter((c) => c.group !== 'primary')

  const asked = (
    <Modal
      open={asking !== null}
      title={asking?.label ?? ''}
      onClose={() => setAsking(null)}
    >
      {asking?.inputs.length ? (
        <div className="space-y-3">
          <p className="text-sm text-ink-700">
            {printer.name ?? `Printer ${printer.id}`} — this control needs
            {asking.inputs.length === 1 ? ' a value' : ' these'}.
          </p>
          <div className="grid gap-3 sm:grid-cols-2">
            {asking.inputs.map((field) => (
              <OneInput
                key={field.name}
                field={field}
                value={values[field.name]}
                onChange={(next) =>
                  setValues((was) => ({ ...was, [field.name]: next }))
                }
              />
            ))}
          </div>
          <div className="flex justify-end gap-2">
            <Button variant="ghost" onClick={() => setAsking(null)}>
              Cancel
            </Button>
            <Button
              variant={asking.danger ? 'danger' : 'primary'}
              disabled={!ready(asking.inputs, values)}
              onClick={() => send(asking, values)}
            >
              {asking.label}
            </Button>
          </div>
        </div>
      ) : (
        <>
          <p className="text-sm text-ink-700">{asking?.confirm}</p>
          <div className="mt-4 flex justify-end gap-2">
            <Button variant="ghost" onClick={() => setAsking(null)}>
              Leave it
            </Button>
            <Button
              variant={asking?.danger ? 'danger' : 'primary'}
              onClick={() => asking && send(asking)}
            >
              {asking?.label}
            </Button>
          </div>
        </>
      )}
    </Modal>
  )

  if (!compact) {
    return (
      <div className={cx('flex flex-col gap-1.5', className)}>
        <div className="flex flex-wrap gap-1.5">
          {[...headline, ...rest].map((control) => (
            <Button
              key={control.action}
              size="sm"
              // Red only while it can actually be pressed. A pink Stop on an
              // idle machine pulls the eye towards the one thing it cannot do.
              variant={control.danger && control.enabled ? 'danger' : 'secondary'}
              disabled={!control.enabled || busy !== null}
              title={control.why ?? `${control.label} this machine`}
              onClick={() => press(control)}
            >
              {busy === control.action ? <Spinner /> : null}
              {control.label}
              {/* An ellipsis is the usual way of saying "this one asks first",
                  and it is the difference between a button somebody expects to
                  act and one they expect to open something. */}
              {control.inputs.length ? '…' : ''}
            </Button>
          ))}
        </div>
        {failed ? <p className="text-xs text-red-700">{failed}</p> : null}
        {said && !failed ? <p className="text-xs text-ink-500">{said}</p> : null}
        {asked}
      </div>
    )
  }

  // The card: a single segmented control, small enough to sit on the same line
  // as whatever else the card has to say.
  // The ends are rounded on the segments themselves rather than by clipping the
  // group: `overflow-hidden` here would also crop the overflow menu, which is
  // positioned inside it.
  const segment =
    'inline-flex h-7 w-8 items-center justify-center text-ink-600 transition ' +
    'first:rounded-l-md last:rounded-r-md hover:bg-ink-100 ' +
    'disabled:cursor-not-allowed disabled:text-ink-300 ' +
    'disabled:hover:bg-transparent focus:outline-none focus-visible:ring-2 ' +
    'focus-visible:ring-inset focus-visible:ring-ink-500'
  const item =
    'block w-full px-3 py-1.5 text-left text-xs text-ink-700 hover:bg-ink-50 ' +
    'disabled:cursor-not-allowed disabled:text-ink-400 disabled:hover:bg-transparent'

  return (
    <div className={cx('flex flex-wrap items-center gap-x-2 gap-y-1', className)}>
      <div className="inline-flex divide-x divide-ink-200 rounded-md ring-1 ring-ink-200">
        {headline.map((control) => (
          <button
            key={control.action}
            type="button"
            className={cx(
              segment,
              control.danger && control.enabled && 'text-red-600 hover:bg-red-50',
            )}
            disabled={!control.enabled || busy !== null}
            title={control.why ?? `${control.label} this machine`}
            aria-label={control.label}
            onClick={() => press(control)}
          >
            {busy === control.action ? (
              <Spinner className="h-3.5 w-3.5" />
            ) : (
              <ControlGlyph action={control.action} />
            )}
          </button>
        ))}
        {rest.length ? (
          <div className="relative">
            <button
              type="button"
              className={cx(segment, 'rounded-r-md', open && 'bg-ink-100')}
              disabled={busy !== null}
              title="More controls"
              aria-label="More controls"
              aria-expanded={open}
              onClick={() => setOpen((was) => !was)}
            >
              <span className="text-sm leading-none tracking-tight">···</span>
            </button>
            {open ? (
              <div
                className="absolute right-0 z-20 mt-1 min-w-44 overflow-hidden rounded-md bg-white py-1 shadow-lg ring-1 ring-ink-200"
                onClick={(event) => event.stopPropagation()}
              >
                {rest.map((control) =>
                  // A yes/no control gets both answers in the menu rather than
                  // a form: "Light… On / Off" would be two presses for a toggle.
                  isToggle(control) ? (
                    <div
                      key={control.action}
                      className="flex items-center gap-1 px-3 py-1.5"
                    >
                      <span
                        className={cx(
                          'flex-1 text-xs',
                          control.enabled ? 'text-ink-700' : 'text-ink-400',
                        )}
                        title={control.why ?? undefined}
                      >
                        {control.label}
                      </span>
                      {[true, false].map((choice) => (
                        <Button
                          key={String(choice)}
                          size="sm"
                          variant="ghost"
                          disabled={!control.enabled}
                          onClick={() =>
                            send(control, { [control.inputs[0].name]: choice })
                          }
                        >
                          {choice ? 'On' : 'Off'}
                        </Button>
                      ))}
                    </div>
                  ) : (
                    <button
                      key={control.action}
                      type="button"
                      className={item}
                      disabled={!control.enabled}
                      title={control.why ?? undefined}
                      onClick={() => press(control)}
                    >
                      {control.label}
                      {control.inputs.length ? '…' : ''}
                      {control.why ? (
                        <span className="block text-[11px] text-ink-400">
                          {control.why}
                        </span>
                      ) : null}
                    </button>
                  ),
                )}
              </div>
            ) : null}
          </div>
        ) : null}
      </div>
      {failed ? <span className="text-xs text-red-700">{failed}</span> : null}
      {said && !failed ? <span className="text-xs text-ink-500">{said}</span> : null}
      {asked}
    </div>
  )
}

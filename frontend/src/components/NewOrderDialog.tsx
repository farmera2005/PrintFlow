import { useEffect, useState } from 'react'
import { api, errorMessage } from '../lib/api'
import type { Order, Product } from '../lib/types'
import { Alert, Badge, Button, Field, Modal, Spinner, cx, inputClass } from './ui'

/** Type in an order that did not come from a shop window, or correct one.
 *
 * A phone call, a market stall, a trade sale, a replacement sent out free.
 * Everything past this point is the same as a polled order — the lines match,
 * bundles explode, stock is decided, plates are planned — so this form's whole
 * job is to collect what a receipt would otherwise have carried.
 *
 * Which makes the price the interesting field. A polled order keeps its
 * payload and the invoice reads each line's price back out of it; there is no
 * payload here, so the price has to be typed or the line cannot be invoiced.
 * It is optional rather than required because a replacement sent out free is a
 * real order with nothing to bill, and a zero would say something different.
 *
 * **The same form edits one.** Not a second screen that drifts from this one:
 * what a person is allowed to type when correcting an order is exactly what
 * they were allowed to type when entering it, and the only difference is what
 * the shop has since done about it. The server says which parts are still
 * safe to change and why the rest are not; this greys those out and repeats
 * the reason, and sends only the parts it was allowed to touch.
 *
 * The address is not here on an edit. It has its own editor in the drawer,
 * because changing it after a label is bought is a different question, and it
 * is the one field that has to go back to ShipStation on its own.
 */

interface Line {
  /** Local only, so React can key the rows while they are being edited. */
  key: number
  product: Product | null
  quantity: string
  unitPrice: string
}

let nextKey = 1

function blankLine(): Line {
  return { key: nextKey++, product: null, quantity: '1', unitPrice: '' }
}

/** Today, in the YYYY-MM-DD an <input type="date"> wants, in local time. */
function today(): string {
  const d = new Date()
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`
}

function ProductPicker({
  onPick,
  onClose,
}: {
  onPick: (product: Product) => void
  onClose: () => void
}) {
  const [query, setQuery] = useState('')
  const [products, setProducts] = useState<Product[] | null>(null)

  useEffect(() => {
    let dropped = false
    api
      .get<{ products: Product[] }>(
        `/api/products?q=${encodeURIComponent(query)}&limit=50`,
      )
      .then((data) => !dropped && setProducts(data.products))
      .catch(() => !dropped && setProducts([]))
    return () => {
      dropped = true
    }
  }, [query])

  return (
    <Modal open title="Pick a product" onClose={onClose}>
      <input
        className={inputClass}
        placeholder="Search by code or name…"
        value={query}
        onChange={(e) => setQuery(e.target.value)}
        autoFocus
      />
      <div className="mt-3 max-h-72 space-y-1 overflow-y-auto">
        {products === null ? <Spinner /> : null}
        {products !== null && products.length === 0 ? (
          <p className="py-4 text-center text-sm text-ink-500">
            Nothing matches. Products are created on the Products screen.
          </p>
        ) : null}
        {(products ?? []).map((product) => (
          <button
            key={product.id}
            type="button"
            onClick={() => onPick(product)}
            className="flex w-full items-center gap-2 rounded-md px-2 py-2 text-left hover:bg-ink-50"
          >
            <span className="font-mono text-sm text-ink-800">{product.sku}</span>
            <span className="min-w-0 flex-1 truncate text-sm text-ink-600">
              {product.name}
            </span>
            <Badge>{product.fulfillment}</Badge>
          </button>
        ))}
      </div>
    </Modal>
  )
}

/** An order's placed date as the <input type="date"> wants it, in local
 *  time — the same way `today()` does it, so a date that goes in unchanged
 *  comes back out unchanged. */
function asDateInput(iso: string | null): string {
  if (!iso) return today()
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return today()
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`
}

/** The order's own lines, as rows of this form.
 *
 * Top level only: the components a bundle exploded into are the pipeline's
 * work, not the shop's, and offering them for editing would invite somebody
 * to correct a thing that is recomputed the moment they save. */
function linesOf(order: Order): Line[] {
  const rows = (order.lines ?? [])
    .filter((line) => line.parent_line_id === null)
    .map((line) => ({
      key: nextKey++,
      product: line.product_id
        ? ({
            id: line.product_id,
            sku: line.sku ?? '',
            name: line.name ?? '',
            fulfillment: line.fulfillment ?? 'printed',
          } as Product)
        : null,
      quantity: String(line.quantity),
      unitPrice: line.unit_price ?? '',
    }))
  return rows.length ? rows : [blankLine()]
}

export default function NewOrderDialog({
  onClose,
  onCreated,
  order,
}: {
  onClose: () => void
  /** Reload whatever is behind this. Called after a create and after a save. */
  onCreated: () => void
  /** The order being corrected. Absent means a new one is being typed. */
  order?: Order
}) {
  const editing = order ?? null
  // What the server says is still safe to change. Absent on a create, where
  // everything is, and absent on an order the server did not describe —
  // treated as allowed either way, because the server checks again anyway
  // and a form that locked itself on a missing field would be unusable.
  const can = editing?.editable
  const canMoney = can?.money.allowed ?? true
  const canLines = can?.lines.allowed ?? true

  const [reference, setReference] = useState(editing?.order_number ?? '')
  const [buyer, setBuyer] = useState(editing?.buyer_name ?? '')
  const [placed, setPlaced] = useState(
    editing ? asDateInput(editing.placed_at) : today(),
  )
  const [lines, setLines] = useState<Line[]>(
    editing ? linesOf(editing) : [blankLine()],
  )
  const [shipping, setShipping] = useState(editing?.shipping_total ?? '')
  const [tax, setTax] = useState(editing?.tax_total ?? '')
  const [discount, setDiscount] = useState(editing?.discount_total ?? '')
  const [address, setAddress] = useState({
    name: '',
    first_line: '',
    second_line: '',
    city: '',
    state: '',
    zip: '',
    country: '',
  })
  const [picking, setPicking] = useState<number | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const setLine = (key: number, patch: Partial<Line>) =>
    setLines((was) => was.map((l) => (l.key === key ? { ...l, ...patch } : l)))

  // Worked out here as well as on the server, so the figure is visible while
  // it is being typed rather than only after the order exists.
  const money = (raw: string) => {
    const n = Number(raw)
    return Number.isFinite(n) ? n : 0
  }
  const items = lines.reduce(
    (sum, l) => sum + money(l.unitPrice) * (Number(l.quantity) || 0),
    0,
  )
  const total = items + money(shipping) + money(tax) - money(discount)

  const ready = lines.some((l) => l.product) && !busy

  const typedLines = () =>
    lines
      .filter((l) => l.product)
      .map((l) => ({
        product_id: l.product!.id,
        quantity: Number(l.quantity) || 1,
        unit_price: l.unitPrice.trim() || null,
      }))

  const save = async () => {
    setBusy(true)
    setError(null)
    try {
      if (editing) {
        // Only the parts this form was allowed to touch. Sending a locked
        // section back — even unchanged — would be asking the server to
        // refuse something nobody tried to do.
        await api.patch(`/api/orders/${editing.id}`, {
          order_number: reference.trim(),
          buyer_name: buyer.trim() || null,
          // Midday rather than midnight, so a date typed here cannot land
          // on the previous day once it is turned into UTC.
          placed_at: placed ? new Date(`${placed}T12:00:00`).toISOString() : null,
          ...(canMoney
            ? {
                shipping_total: shipping.trim() || null,
                tax_total: tax.trim() || null,
                discount_total: discount.trim() || null,
              }
            : {}),
          ...(canLines ? { lines: typedLines() } : {}),
        })
      } else {
        const filled = Object.fromEntries(
          Object.entries(address).filter(([, v]) => v.trim()),
        )
        await api.post('/api/orders', {
          order_number: reference.trim() || null,
          buyer_name: buyer.trim() || null,
          placed_at: placed ? new Date(`${placed}T12:00:00`).toISOString() : null,
          ship_to: Object.keys(filled).length ? filled : null,
          shipping_total: shipping.trim() || null,
          tax_total: tax.trim() || null,
          discount_total: discount.trim() || null,
          lines: typedLines(),
        })
      }
      onCreated()
      onClose()
    } catch (err) {
      setError(errorMessage(err))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Modal
      open
      title={editing ? `Edit order #${editing.order_number}` : 'New order'}
      onClose={onClose}
    >
      <p className="mb-3 text-sm text-ink-600">
        {editing
          ? 'Typed by hand, so PrintFlow owns it outright and nothing upstream will overwrite a correction.'
          : 'For an order that did not come from Etsy or Wix. It joins the board and goes through the same matching, stock and plate planning as any other.'}
      </p>

      <div className="grid gap-3 sm:grid-cols-3">
        <Field
          label="Reference"
          hint={
            editing
              ? 'What is written on the box. It has to be something.'
              : 'Blank generates one.'
          }
        >
          <input
            className={inputClass}
            placeholder="M-1001"
            value={reference}
            onChange={(e) => setReference(e.target.value)}
          />
        </Field>
        <Field label="Buyer">
          <input
            className={inputClass}
            value={buyer}
            onChange={(e) => setBuyer(e.target.value)}
          />
        </Field>
        <Field label="Placed">
          <input
            className={inputClass}
            type="date"
            value={placed}
            onChange={(e) => setPlaced(e.target.value)}
          />
        </Field>
      </div>

      <h3 className="mt-4 text-sm font-semibold text-ink-800">Lines</h3>
      {canLines ? null : (
        <p className="mt-1 rounded-md bg-ink-100 px-2 py-1.5 text-xs text-ink-600">
          {can?.lines.reason} What is on the order can no longer be changed
          here — the work has already happened.
        </p>
      )}
      <fieldset disabled={!canLines} className={cx('mt-1 space-y-2', !canLines && 'opacity-60')}>
        {lines.map((line, index) => (
          <div
            key={line.key}
            className="flex flex-wrap items-end gap-2 rounded-md border border-ink-200 p-2"
          >
            <div className="min-w-48 flex-1">
              <Field label={`Product ${index + 1}`}>
                <button
                  type="button"
                  onClick={() => setPicking(line.key)}
                  className={cx(
                    inputClass,
                    'text-left',
                    line.product ? 'text-ink-900' : 'text-ink-400',
                  )}
                >
                  {line.product
                    ? `${line.product.sku} — ${line.product.name}`
                    : 'Choose a product…'}
                </button>
              </Field>
            </div>
            <div className="w-20">
              <Field label="Qty">
                <input
                  className={inputClass}
                  inputMode="numeric"
                  value={line.quantity}
                  onChange={(e) =>
                    setLine(line.key, { quantity: e.target.value.replace(/\D/g, '') })
                  }
                />
              </Field>
            </div>
            <div className="w-28">
              <Field label="Each">
                <input
                  className={inputClass}
                  inputMode="decimal"
                  placeholder="0.00"
                  value={line.unitPrice}
                  onChange={(e) => setLine(line.key, { unitPrice: e.target.value })}
                />
              </Field>
            </div>
            {/* A cross rather than the word: three fields and a "Remove" do
                not fit on one row at this width, and a button that wraps onto
                its own line reads as if it applied to all of them. */}
            <Button
              size="sm"
              variant="ghost"
              title="Remove this line"
              aria-label={`Remove line ${index + 1}`}
              disabled={lines.length === 1}
              onClick={() => setLines((was) => was.filter((l) => l.key !== line.key))}
            >
              ✕
            </Button>
          </div>
        ))}
        <Button size="sm" onClick={() => setLines((was) => [...was, blankLine()])}>
          Add a line
        </Button>
      </fieldset>

      <h3 className="mt-4 text-sm font-semibold text-ink-800">Money</h3>
      {canMoney ? null : (
        <p className="mt-1 rounded-md bg-ink-100 px-2 py-1.5 text-xs text-ink-600">
          {can?.money.reason} Void the invoice, or correct it in QuickBooks —
          changing the figures here would leave two sets of books that
          disagree.
        </p>
      )}
      <fieldset
        disabled={!canMoney}
        className={cx('mt-1 grid gap-3 sm:grid-cols-3', !canMoney && 'opacity-60')}
      >
        <Field label="Shipping">
          <input
            className={inputClass}
            inputMode="decimal"
            placeholder="0.00"
            value={shipping}
            onChange={(e) => setShipping(e.target.value)}
          />
        </Field>
        <Field label="Tax">
          <input
            className={inputClass}
            inputMode="decimal"
            placeholder="0.00"
            value={tax}
            onChange={(e) => setTax(e.target.value)}
          />
        </Field>
        <Field label="Discount">
          <input
            className={inputClass}
            inputMode="decimal"
            placeholder="0.00"
            value={discount}
            onChange={(e) => setDiscount(e.target.value)}
          />
        </Field>
      </fieldset>
      <p className="mt-1 text-xs text-ink-500">
        Items {items.toFixed(2)} · total{' '}
        <span className="font-medium text-ink-800">{total.toFixed(2)}</span>. A
        line with no price is left off the invoice rather than billed at zero.
      </p>

      {editing ? (
        <p className="mt-4 text-xs text-ink-500">
          The address is edited on its own, under <strong>Ship to</strong> in
          the drawer: it is the one field that has to go back to ShipStation
          by itself, and it cannot change once a label is bought.
        </p>
      ) : (
      <details className="mt-4">
        <summary className="cursor-pointer text-sm font-semibold text-ink-800">
          Ship to
        </summary>
        <p className="mt-1 text-xs text-ink-500">
          Only needed to buy a label. Leave it blank for an order being
          collected or handed over.
        </p>
        <div className="mt-2 grid gap-3 sm:grid-cols-2">
          {(
            [
              ['name', 'Name'],
              ['first_line', 'Address'],
              ['second_line', 'Address line 2'],
              ['city', 'City'],
              ['state', 'State'],
              ['zip', 'Postcode'],
              ['country', 'Country'],
            ] as const
          ).map(([field, label]) => (
            <Field key={field} label={label}>
              <input
                className={inputClass}
                value={address[field]}
                onChange={(e) =>
                  setAddress((was) => ({ ...was, [field]: e.target.value }))
                }
              />
            </Field>
          ))}
        </div>
      </details>
      )}

      {error ? (
        <div className="mt-3">
          <Alert tone="error">{error}</Alert>
        </div>
      ) : null}

      <div className="mt-4 flex flex-wrap items-center gap-2">
        <Button variant="primary" disabled={!ready} onClick={save}>
          {busy
            ? editing
              ? 'Saving…'
              : 'Creating…'
            : editing
              ? 'Save changes'
              : 'Create order'}
        </Button>
        <Button variant="ghost" onClick={onClose}>
          Cancel
        </Button>
        {!lines.some((l) => l.product) ? (
          <span className="text-xs text-ink-500">Pick a product first.</span>
        ) : null}
        {editing && canLines ? (
          <span className="text-xs text-ink-500">
            Changing the lines re-runs matching, stock and plate planning.
          </span>
        ) : null}
      </div>

      {picking !== null ? (
        <ProductPicker
          onClose={() => setPicking(null)}
          onPick={(product) => {
            setLine(picking, { product })
            setPicking(null)
          }}
        />
      ) : null}
    </Modal>
  )
}

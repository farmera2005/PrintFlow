"""Orders typed in by hand.

Not every order arrives through an API. A shop takes one over the phone, sells
from a stall, does a trade order, sends a replacement out free — and until now
none of those existed in PrintFlow, so none of them got a plate planned, a
label bought or an invoice raised. The work happened and the system did not
know about it.

**One pipeline, not two.** A manual order is an `Order` row like any other and
goes straight into `intake.process_order`, so its lines are matched to products,
its bundles explode, its stock is decided against QuickBooks and its plates are
planned by exactly the code a polled order runs. Everything downstream — the
board, the drawer, assembly, labels, invoicing, the books — needs to know
nothing about where it came from.

**What is different, and it is only this: nothing will ever update it.** A
polled order is re-read on every poll, which is how its address gets backfilled
and its fees arrive days later. There is no second look here, so what was typed
is the whole truth: the money is stored on the order rather than parsed out of a
payload, and each line carries its own price because there is no receipt to read
one back out of.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import (
    JOB_CANCELLED,
    JOB_FAILED,
    JOB_PENDING,
    LINE_NEW,
    ORDER_NEW,
    SOURCE_MANUAL,
    Order,
    OrderLine,
    PrintJob,
    Product,
)
from . import intake
from .manufacturing import money

log = logging.getLogger("printflow.manual")


class ManualOrderError(RuntimeError):
    """The order cannot be created as described. Shown verbatim."""


# What a generated reference looks like. A prefix, because an order number is
# read aloud and written on a box, and one that cannot be told apart from an
# Etsy receipt number is a number somebody will go looking for on Etsy.
REFERENCE_PREFIX = "M-"
FIRST_REFERENCE = 1001


async def next_reference(session: AsyncSession) -> str:
    """The next `M-` reference, counted from the highest already used.

    From the highest rather than from a count, so deleting nothing and
    cancelling something never hands out a reference twice. A race between two
    people pressing at once is caught by the unique index instead, which is the
    only thing that can actually be relied on.
    """
    used = (
        (
            await session.execute(
                select(Order.order_number).where(
                    Order.source == SOURCE_MANUAL,
                    Order.order_number.like(f"{REFERENCE_PREFIX}%"),
                )
            )
        )
        .scalars()
        .all()
    )
    highest = FIRST_REFERENCE - 1
    for reference in used:
        tail = str(reference)[len(REFERENCE_PREFIX) :]
        if tail.isdigit():
            highest = max(highest, int(tail))
    return f"{REFERENCE_PREFIX}{highest + 1}"


def _amount(raw: Any, *, what: str) -> Decimal | None:
    """A typed figure, or a refusal naming the box it came from.

    Blank is None rather than zero: "no shipping was charged" and "shipping has
    not been filled in" are different, and only one of them should show as
    0.00 on an invoice.
    """
    if raw is None or str(raw).strip() == "":
        return None
    try:
        value = Decimal(str(raw).strip().replace(",", ""))
    except (InvalidOperation, ValueError) as exc:
        raise ManualOrderError(f"{what} is not a number: “{raw}”.") from exc
    if value < 0:
        raise ManualOrderError(f"{what} cannot be negative.")
    return money(value)


async def prepare_lines(
    session: AsyncSession, lines: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Typed lines, read and checked.

    All of them before any of them, so a bad figure on the third line does
    not leave half an order behind — which matters more on an edit than on a
    create, because there a half-applied change lands on an order that
    already existed and was fine.

    Shared with editing on purpose. Two copies of "what counts as a valid
    line" would be two sets of rules the day one of them was relaxed.
    """
    prepared: list[dict[str, Any]] = []
    for index, raw in enumerate(lines, start=1):
        product_id = raw.get("product_id")
        if not product_id:
            raise ManualOrderError(f"Line {index} has no product.")
        product = await session.get(Product, product_id)
        if product is None:
            raise ManualOrderError(f"Line {index} names a product that no longer exists.")
        try:
            quantity = int(raw.get("quantity") or 0)
        except (TypeError, ValueError) as exc:
            raise ManualOrderError(
                f"Line {index} has a quantity that is not a whole number."
            ) from exc
        if quantity < 1:
            raise ManualOrderError(f"Line {index} needs a quantity of at least one.")
        prepared.append(
            {
                "product": product,
                "quantity": quantity,
                "unit_price": _amount(
                    raw.get("unit_price"), what=f"The price on line {index}"
                ),
            }
        )
    return prepared


def totals_for(
    prepared: list[dict[str, Any]],
    *,
    shipping: Decimal | None,
    tax: Decimal | None,
    discount: Decimal | None,
) -> tuple[Decimal, Decimal]:
    """What the lines come to, and what the buyer paid.

    Worked out rather than typed again: asking for a total as well as the
    parts is asking for two numbers that disagree.
    """
    items_total = sum(
        (row["unit_price"] * row["quantity"] for row in prepared if row["unit_price"]),
        Decimal(0),
    )
    revenue = items_total + (shipping or 0) + (tax or 0) - (discount or 0)
    return items_total, revenue


def add_lines(session: AsyncSession, order: Order, prepared: list[dict[str, Any]]) -> None:
    """Put the prepared lines on the order, ready for intake to resolve."""
    for row in prepared:
        product = row["product"]
        session.add(
            OrderLine(
                order_id=order.id,
                product_id=product.id,
                # Matched already, by construction: the product was picked from
                # a list rather than guessed at from a SKU. `sku_raw` is still
                # filled in because the drawer and the audit trail read it.
                sku_raw=product.sku,
                title=product.name,
                quantity=row["quantity"],
                unit_price=row["unit_price"],
                state=LINE_NEW,
            )
        )


async def create_order(
    session: AsyncSession, payload: dict[str, Any]
) -> Order:
    """Create an order from typed-in detail and run it through intake.

    Raises ManualOrderError with a sentence worth showing. A person is filling
    in a form, so every refusal names the field and what is wrong with it.
    """
    lines = payload.get("lines") or []
    if not lines:
        raise ManualOrderError("An order needs at least one line.")

    reference = str(payload.get("order_number") or "").strip()
    if not reference:
        reference = await next_reference(session)

    buyer = str(payload.get("buyer_name") or "").strip() or None
    placed_at = payload.get("placed_at") or datetime.now(timezone.utc)
    if placed_at.tzinfo is None:
        placed_at = placed_at.replace(tzinfo=timezone.utc)

    prepared = await prepare_lines(session, lines)

    shipping = _amount(payload.get("shipping_total"), what="Shipping")
    tax = _amount(payload.get("tax_total"), what="Tax")
    discount = _amount(payload.get("discount_total"), what="Discount")
    items_total, revenue = totals_for(
        prepared, shipping=shipping, tax=tax, discount=discount
    )

    order = Order(
        source=SOURCE_MANUAL,
        # The reference doubles as the channel id, so the partial unique index
        # on (source, external_id) refuses a second order with the same one.
        external_id=reference,
        order_number=reference,
        buyer_name=buyer,
        placed_at=placed_at,
        status=ORDER_NEW,
        ship_to=payload.get("ship_to") or None,
        currency=str(payload.get("currency") or "").strip() or None,
        items_total=money(items_total) if items_total else None,
        shipping_total=shipping,
        tax_total=tax,
        discount_total=discount,
        revenue=money(revenue) if revenue else None,
        # No payload. Nothing is going to re-read this order, and an empty
        # object here would make `finance.apply_stored` try — see its early
        # return, which is what keeps typed figures from being overwritten.
        raw=None,
    )
    session.add(order)
    await session.flush()

    add_lines(session, order, prepared)
    await session.flush()

    # The same pipeline a polled order runs: bundles explode, stock is decided
    # against QuickBooks, plates are planned. A manual order is an order.
    await intake.process_order(session, order)
    return order


# --------------------------------------------------------------------------
# Changing one afterwards
# --------------------------------------------------------------------------
#
# A typed order is the one kind PrintFlow owns outright, so it is the one kind
# it may rewrite: nothing upstream is going to argue, because there is no
# upstream. What it may not do is rewrite an order the shop has already acted
# on — the plate on a machine, the stock taken out of QuickBooks, the invoice
# sent, the label stuck to a box. None of those come back when a number on a
# screen changes.
#
# So editing is allowed in three separate pieces rather than all or nothing,
# because a wrong buyer name and a wrong quantity are not the same mistake and
# do not deserve the same refusal. Each piece says what is holding it.


async def _blocking(
    session: AsyncSession, order: Order
) -> dict[str, str | None]:
    """What has already happened to this order, in one sentence each.

    Two small counts of its own rather than a walk over `order.lines`. The
    relationship is only there if whoever loaded the order thought to ask
    for it, and a function whose answer depends on how its argument was
    fetched is one that works in the drawer and explodes everywhere else.
    """
    sent_plates = (
        await session.scalar(
            select(func.count())
            .select_from(PrintJob)
            .join(OrderLine, OrderLine.id == PrintJob.order_line_id)
            .where(
                OrderLine.order_id == order.id,
                # Pending is planned and nowhere near a machine; failed and
                # cancelled never got there and never will.
                PrintJob.status.notin_((JOB_PENDING, JOB_CANCELLED, JOB_FAILED)),
            )
        )
        or 0
    )
    removed_stock = (
        await session.scalar(
            select(func.count())
            .select_from(OrderLine)
            .where(
                OrderLine.order_id == order.id,
                OrderLine.qbo_stock_removed_at.is_not(None),
            )
        )
        or 0
    )
    return {
        "invoice": (
            f"Invoice {order.qbo_invoice_doc_number or order.qbo_invoice_id} has "
            "already been raised in QuickBooks."
            if order.qbo_invoice_id
            else None
        ),
        "label": (
            "A label has already been bought for this order."
            if order.label_created_at is not None
            else None
        ),
        "plates": (
            f"{sent_plates} plate{'s' if sent_plates != 1 else ''} already went to "
            "Bambuddy."
            if sent_plates
            else None
        ),
        "stock": (
            f"Stock has already been taken out of QuickBooks for "
            f"{removed_stock} line{'s' if removed_stock != 1 else ''}."
            if removed_stock
            else None
        ),
    }


async def editability(session: AsyncSession, order: Order) -> dict[str, Any]:
    """What can still be changed on this order, and what is stopping the rest.

    On the drawer's payload so the screen can grey out what it must and say
    why, rather than offering a box that throws an error when it is saved.
    The server checks the same rules again regardless: a disabled input is a
    courtesy, never a control.
    """
    if order.source != SOURCE_MANUAL:
        # Not a judgement about this order so much as about the channel: a
        # poll re-reads the thing and an edit here would be undone without
        # anybody being told.
        everywhere = (
            f"This order came from {order.source.title()} and is re-read on "
            "every poll, so an edit here would be undone."
        )
        return {
            "details": {"allowed": False, "reason": everywhere},
            "money": {"allowed": False, "reason": everywhere},
            "lines": {"allowed": False, "reason": everywhere},
        }

    blocked = await _blocking(session, order)
    # The buyer's name, the reference, the date it was placed. Nothing
    # downstream reads these back, so nothing downstream can be wrong about
    # them — the one exception being ShipStation, which is re-sent.
    details = {"allowed": True, "reason": None}
    # The figures. Once an invoice exists, QuickBooks has them and changing
    # them here would leave two sets of books that disagree.
    money = (
        {"allowed": False, "reason": blocked["invoice"]}
        if blocked["invoice"]
        else {"allowed": True, "reason": None}
    )
    # What is on the order. Everything above, plus the physical: a plate on a
    # machine and stock out of QuickBooks do not come back.
    stop = (
        blocked["invoice"] or blocked["label"] or blocked["plates"] or blocked["stock"]
    )
    lines = (
        {"allowed": False, "reason": stop} if stop else {"allowed": True, "reason": None}
    )
    return {"details": details, "money": money, "lines": lines}


async def update_order(
    session: AsyncSession, order: Order, payload: dict[str, Any]
) -> dict[str, Any]:
    """Change a typed order, and tell the caller what actually moved.

    Only the keys that are present are touched, so a screen that edits the
    buyer's name does not have to send the lines back and risk re-running the
    pipeline over an order it had no opinion about.

    Raises ManualOrderError with a sentence worth showing — a person is
    looking at a form, and "400" is not a sentence.
    """
    can = await editability(session, order)
    changed: list[str] = []

    wants_money = any(
        key in payload
        for key in ("currency", "shipping_total", "tax_total", "discount_total")
    )
    wants_lines = payload.get("lines") is not None
    if not can["details"]["allowed"]:
        raise ManualOrderError(can["details"]["reason"] or "This order cannot be edited.")
    if wants_money and not can["money"]["allowed"]:
        raise ManualOrderError(
            f"{can['money']['reason']} The figures cannot be changed here now — "
            "void the invoice first, or correct it in QuickBooks."
        )
    if wants_lines and not can["lines"]["allowed"]:
        raise ManualOrderError(
            f"{can['lines']['reason']} What is on the order cannot be changed now."
        )

    # Everything is read and checked before anything is written, so a refusal
    # leaves the order exactly as it was.
    reference = payload.get("order_number")
    if reference is not None:
        reference = str(reference).strip()
        if not reference:
            raise ManualOrderError("An order needs a reference.")
        if reference != order.order_number:
            clash = (
                await session.execute(
                    select(Order.id).where(
                        Order.order_number == reference, Order.id != order.id
                    )
                )
            ).first()
            if clash:
                raise ManualOrderError(
                    f"Another order is already called “{reference}”."
                )

    shipping = (
        _amount(payload.get("shipping_total"), what="Shipping")
        if "shipping_total" in payload
        else order.shipping_total
    )
    tax = (
        _amount(payload.get("tax_total"), what="Tax")
        if "tax_total" in payload
        else order.tax_total
    )
    discount = (
        _amount(payload.get("discount_total"), what="Discount")
        if "discount_total" in payload
        else order.discount_total
    )

    prepared = None
    if wants_lines:
        if not payload["lines"]:
            raise ManualOrderError("An order needs at least one line.")
        prepared = await prepare_lines(session, payload["lines"])
        # The form sends the lines every time it is saved, so without this
        # opening it and pressing Save would throw every line away, rebuild
        # it, re-run the whole pipeline and tell ShipStation about it —
        # a great deal of work to arrive back where it started.
        if await _lines_unchanged(session, order, prepared):
            prepared = None

    # ---- nothing above this line has changed anything ----

    if reference is not None and reference != order.order_number:
        order.order_number = reference
        # The reference doubles as the channel id for a typed order, so the
        # unique index on (source, external_id) goes on meaning what it meant.
        order.external_id = reference
        changed.append("reference")

    if "buyer_name" in payload:
        buyer = str(payload.get("buyer_name") or "").strip() or None
        if buyer != order.buyer_name:
            order.buyer_name = buyer
            changed.append("buyer")

    if payload.get("placed_at") is not None:
        placed_at = payload["placed_at"]
        if placed_at.tzinfo is None:
            placed_at = placed_at.replace(tzinfo=timezone.utc)
        if placed_at != order.placed_at:
            order.placed_at = placed_at
            changed.append("placed")

    if "currency" in payload:
        currency = str(payload.get("currency") or "").strip() or None
        if currency != order.currency:
            order.currency = currency
            changed.append("currency")

    if prepared is not None:
        # Out with all of them and in with the typed ones. A diff would be
        # cleverer and would have to decide what "the same line" means when
        # two rows name one product; replacing is what the form on screen
        # actually describes. Everything the old lines produced — exploded
        # components, planned plates — goes with them at the database level,
        # and the guard above is what makes that safe: nothing here reached a
        # machine or QuickBooks.
        await session.execute(delete(OrderLine).where(OrderLine.order_id == order.id))
        await session.flush()
        add_lines(session, order, prepared)
        await session.flush()
        # A bulk delete goes round the identity map, so the order is still
        # holding the collection it was loaded with — the lines that no
        # longer exist. Sessions here are built `expire_on_commit=False`, so
        # that survives the commit too: without this, intake would re-run
        # over the old lines and the reply would describe them. Found by
        # editing a quantity and being handed back the quantity before it.
        session.expire(order, ["lines"])
        changed.append("lines")

    if shipping != order.shipping_total:
        order.shipping_total = shipping
        changed.append("shipping")
    if tax != order.tax_total:
        order.tax_total = tax
        changed.append("tax")
    if discount != order.discount_total:
        order.discount_total = discount
        changed.append("discount")

    # The money is re-derived whenever anything it is made of moved, from the
    # lines as they now are rather than from what was sent: the two agree only
    # because one is computed from the other.
    if prepared is not None or {"shipping", "tax", "discount"} & set(changed):
        for_totals = prepared if prepared is not None else await _priced_lines(session, order)
        items_total, revenue = totals_for(
            for_totals, shipping=shipping, tax=tax, discount=discount
        )
        order.items_total = money(items_total) if items_total else None
        order.revenue = money(revenue) if revenue else None

    await session.flush()

    if prepared is not None:
        # The same pipeline the order was created through: bundles explode,
        # stock is decided against QuickBooks, plates are planned.
        await intake.process_order(session, order)

    return {"changed": changed}


async def _priced_lines(session: AsyncSession, order: Order) -> list[dict[str, Any]]:
    """The order's own top-level lines, in the shape `totals_for` reads.

    Used when the figures move but the lines did not: the items total is
    still theirs to decide, and reading it off the order would be reading
    back the number being recomputed.
    """
    rows = (
        (
            await session.execute(
                select(OrderLine).where(
                    OrderLine.order_id == order.id,
                    OrderLine.parent_line_id.is_(None),
                )
            )
        )
        .scalars()
        .all()
    )
    return [
        {"product": None, "quantity": line.quantity, "unit_price": line.unit_price}
        for line in rows
    ]


async def _lines_unchanged(
    session: AsyncSession, order: Order, prepared: list[dict[str, Any]]
) -> bool:
    """Whether the typed lines are what the order already has.

    As a bag rather than a list. An order does not record what order its
    lines are in — they are written in one flush, so they share a timestamp
    and sort by a random id — so there is no sequence here to have changed,
    and treating the form's row order as one would rebuild the whole order
    every time somebody dragged nothing.

    The price is part of it, because changing only a price is a real change
    and the quantity would not show it. Only the order's own lines are
    compared: the components a bundle exploded into are the pipeline's work
    and are not on the form at all.
    """
    rows = (
        (
            await session.execute(
                select(OrderLine).where(
                    OrderLine.order_id == order.id,
                    OrderLine.parent_line_id.is_(None),
                )
            )
        )
        .scalars()
        .all()
    )
    if len(rows) != len(prepared):
        return False
    # Rounded on both sides before comparing. The column is Numeric(12,4),
    # so a price stored as 10.00 reads back as `10.0000` and would never
    # match the typed figure as text — the same number, the wrong answer.
    def shape(product_id: Any, quantity: int, price: Decimal | None) -> tuple:
        return (
            str(product_id),
            quantity,
            "" if price is None else str(money(price)),
        )

    was = sorted(shape(line.product_id, line.quantity, line.unit_price) for line in rows)
    now = sorted(
        shape(row["product"].id, row["quantity"], row["unit_price"]) for row in prepared
    )
    return was == now

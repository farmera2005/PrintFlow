"""Read models for the flow board and the order detail drawer."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from ..integrations import bambuddy as bambuddy_api
from ..models import (
    BOARD_COLUMNS,
    COMPLETE_BOARD_HOURS,
    JOB_CANCELLED,
    JOB_FAILED,
    LINE_CANCELLED,
    LINE_UNMATCHED,
    ORDER_CANCELLED,
    ORDER_COMPLETE,
    Order,
    OrderLine,
    PrintJob,
)
from ..services import (
    attachments,
    credentials,
    finance,
    manual_orders,
    settings_store,
    tracking,
)
from ..services.manufacturing import money
from ..services.state import suggested_status


def _on_board(cutoff: datetime | None = None) -> Any:
    """`tracking.still_on_board`, as something a query can ask.

    One rule in two languages is a thing to be nervous about, so the Python
    one stays the definition, this follows it clause for clause, and a test
    runs both over the same orders and insists they agree.

    Takes the moment rather than reading the clock, because building a board
    asks this eight times and a card finishing its two days between two of
    them would be counted in one query and missing from the next — a heading
    one out from its own column, once in a very long while and impossible to
    reproduce.
    """
    cutoff = cutoff if cutoff is not None else tracking.board_cutoff()
    return or_(
        Order.status != ORDER_COMPLETE,
        Order.completed_at.is_(None),
        Order.completed_at > cutoff,
    )


async def _load_orders(session: AsyncSession, order_ids: list[Any]):
    """The orders behind a set of ids, with everything a card needs.

    By id, because which orders belong on the board is decided a column at a
    time — see `build_board` — and this is only the fetching.
    """
    if not order_ids:
        return []
    return (
        (
            await session.execute(
                select(Order)
                .where(Order.id.in_(order_ids))
                .options(
                    selectinload(Order.lines).selectinload(OrderLine.print_jobs),
                    selectinload(Order.lines).selectinload(OrderLine.product),
                )
            )
        )
        .scalars()
        .all()
    )


def _line_tree(order: Order) -> list[dict[str, Any]]:
    children: dict[Any, list[OrderLine]] = {}
    roots: list[OrderLine] = []
    for line in order.lines:
        if line.parent_line_id is None:
            roots.append(line)
        else:
            children.setdefault(line.parent_line_id, []).append(line)

    def serialize(line: OrderLine) -> dict[str, Any]:
        kids = children.get(line.id, [])
        return {
            "id": line.id,
            "parent_line_id": line.parent_line_id,
            "product_id": line.product_id,
            "sku": (line.product.sku if line.product else line.sku_raw),
            "sku_raw": line.sku_raw,
            "name": (line.product.name if line.product else line.title),
            "fulfillment": line.product.fulfillment if line.product else None,
            "quantity": line.quantity,
            # What this line was sold for, each. Only a typed order has one —
            # a polled order's prices are read back out of its payload when
            # an invoice is raised — and it is here so the edit form can
            # show a person the figure they typed rather than an empty box
            # that would clear it.
            "unit_price": (
                str(money(line.unit_price)) if line.unit_price is not None else None
            ),
            "qty_from_stock": line.qty_from_stock,
            "qty_to_print": line.qty_to_print,
            "state": line.state,
            "override_state": line.override_state,
            "force_print": line.force_print,
            "stock_note": line.stock_note,
            # What the buyer picked, and what those picks did to the BOM. Both
            # belong on the card: the operator making the thing needs to see
            # "Color: Red" without opening Etsy.
            "variations": line.variations or [],
            "option_effects": line.option_effects or [],
            # Which variation of its product this is, so the operator can see
            # the automatch landed where they expect.
            "variation_label": line.variation.label if line.variation else None,
            # The listing this came from, so an unmatched line can offer to
            # remember the link — a listing with no SKU has nothing else.
            "etsy_listing_id": line.etsy_listing_id,
            "etsy_product_id": line.etsy_product_id,
            # The same idea on the other channel: which catalogue item, and
            # which variant of it, Wix sold.
            "wix_catalog_item_id": line.wix_catalog_item_id,
            "wix_variant_id": line.wix_variant_id,
            "assembled_at": line.assembled_at,
            # What QuickBooks was told about these units, and what went wrong
            # if it was not told. A removal that silently did not happen is the
            # failure mode worth designing against, so the line carries its own
            # answer rather than the operator having to go and look.
            "qbo_stock_removed_at": line.qbo_stock_removed_at,
            "qbo_stock_qty": line.qbo_stock_qty,
            # What took them out — printed, or consumed assembling a bundle.
            "qbo_stock_reason": line.qbo_stock_reason,
            "qbo_stock_error": line.qbo_stock_error,
            "is_bundle": bool(kids),
            "print_jobs": [_job(job) for job in sorted(line.print_jobs, key=lambda j: j.created_at)],
            "children": [serialize(kid) for kid in sorted(kids, key=lambda c: c.created_at)],
        }

    return [serialize(line) for line in sorted(roots, key=lambda line: line.created_at)]


def _job(job: PrintJob) -> dict[str, Any]:
    return {
        "id": job.id,
        "status": job.status,
        "bambuddy_queue_id": job.bambuddy_queue_id,
        "bambuddy_archive_id": job.bambuddy_archive_id,
        "bambuddy_file_path": job.bambuddy_file_path,
        "plate_number": job.plate_number,
        "printer_id": job.printer_id,
        # Which of the product's files this plate is using, and what will take
        # it. With several files per product the product no longer says.
        "file_label": job.file_label,
        "printer_models": list(job.printer_models or []),
        "units_expected": job.units_expected,
        "queued_at": job.queued_at,
        "completed_at": job.completed_at,
        "error": job.error,
    }


def _summary(order: Order) -> dict[str, Any]:
    active = [line for line in order.lines if line.state != LINE_CANCELLED]
    unmatched = sum(1 for line in active if line.state == LINE_UNMATCHED)
    failed_jobs = sum(
        1
        for line in active
        for job in line.print_jobs
        if job.status in (JOB_FAILED, JOB_CANCELLED)
    )
    child_ids = {line.parent_line_id for line in order.lines if line.parent_line_id}
    return {
        "line_count": len([line for line in active if line.id not in child_ids]),
        "unmatched_count": unmatched,
        "failed_job_count": failed_jobs,
        "needs_attention": bool(unmatched or failed_jobs),
        "units_from_stock": sum(line.qty_from_stock for line in active),
        "units_to_print": sum(line.qty_to_print for line in active),
        "pending_assembly": [
            {"line_id": line.id, "sku": line.product.sku if line.product else line.sku_raw}
            for line in order.lines
            if line.id in child_ids and line.assembled_at is None
        ],
    }


def _amount(value: Any) -> str | None:
    """Money to the screen: a decimal string, rounded to cents."""
    return None if value is None else str(money(value))


def order_card(order: Order) -> dict[str, Any]:
    return {
        "id": order.id,
        "order_number": order.order_number,
        # Which shop window sold it. Everything past intake treats an order the
        # same whichever channel it came from, so this is for the person
        # reading the card — a shop selling in two places needs to know which
        # one to go and look at when a buyer asks.
        "source": order.source,
        "etsy_receipt_id": order.etsy_receipt_id,
        "buyer_name": order.buyer_name,
        "placed_at": order.placed_at,
        "status": order.status,
        "status_note": order.status_note,
        # The shop's own two marks on the order. Ids rather than labels for
        # the flags: what each one is called and what colour it draws in
        # comes down once with the board, not once per card, so renaming a
        # flag renames every card drawing it.
        "notes": order.notes,
        "flags": list(order.flags or []),
        # Where the rules would put it. Nothing acts on this — the board shows
        # it only when it disagrees with where the card actually is.
        "suggested_status": suggested_status(order, list(order.lines)),
        "tracking_number": order.tracking_number,
        # A number nobody can click is a number somebody retypes into a
        # carrier's website. None where PrintFlow does not know that carrier's
        # page — a link to the wrong one looks like an answer.
        "tracking_url": tracking.tracking_url(
            order.carrier_code, order.tracking_number, order.tracking_url
        ),
        "tracking_status": order.tracking_status,
        "tracking_detail": order.tracking_detail,
        "tracking_checked_at": order.tracking_checked_at,
        "delivered_at": order.delivered_at,
        "completed_at": order.completed_at,
        "label_created_at": order.label_created_at,
        # A string, not a float: this is money on its way to a screen, and
        # JSON's only number is the one that cannot hold 7.41 exactly. Rounded
        # to cents on the way out like every other figure PrintFlow shows.
        "label_cost": str(money(order.label_cost)) if order.label_cost is not None else None,
        "label_currency": order.label_currency,
        # What the order was worth and what selling it cost. All decimal
        # strings, all in `currency`; see the finance service for why the fees
        # arrive later than everything else.
        "currency": order.currency,
        **{
            field: _amount(getattr(order, field))
            for field in (
                "revenue", "items_total", "shipping_total", "tax_total",
                "discount_total", "etsy_fees", "marketing_fees", "processing_fees",
            )
        },
        "net": _amount(finance.net_of(order)),
        "finance_synced_at": order.finance_synced_at,
        # Whether the fee figures were swept out of Etsy's ledger or typed by a
        # person. The screen has to say, because the sweep treats them
        # differently and a number nobody can account for is worse than none.
        "fees_source": order.fees_source,
        # The QuickBooks invoice, when there is one. On the card rather than
        # only in the drawer because "has this been invoiced" is a question
        # asked of a whole column at once.
        "qbo_invoice_id": order.qbo_invoice_id,
        "qbo_invoice_doc_number": order.qbo_invoice_doc_number,
        "qbo_invoice_at": order.qbo_invoice_at,
        "qbo_invoice_total": _amount(order.qbo_invoice_total),
        "qbo_invoice_error": order.qbo_invoice_error,
        # What the order cost, expensed. Two bills that arrive at different
        # times from different people, so two documents and two states.
        **{
            f"qbo_{kind}_expense_{field}": (
                _amount(getattr(order, f"qbo_{kind}_expense_{field}"))
                if field == "total"
                else getattr(order, f"qbo_{kind}_expense_{field}")
            )
            for kind in ("shipping", "fee")
            for field in ("id", "at", "total", "error")
        },
        "shipstation_order_id": order.shipstation_order_id,
        "summary": _summary(order),
        "lines": _line_tree(order),
    }


# The most cards one column will ever be asked for. Not a view decision —
# the board draws every order it is given, and measurement says a few
# thousand is comfortable. This is the point past which building the reply
# is a bigger risk than not showing it: a shop whose Shipped column has
# grown to six figures should get a board and a sentence about the rest,
# not a request that runs until the 75-second budget kills it.
#
# When a column does hit this, nothing is hidden quietly: the heading still
# counts the column, and the column says underneath how many are not drawn.
COLUMN_CEILING = 5000


async def build_board(
    session: AsyncSession, *, limit_per_column: int | None = None
) -> dict[str, Any]:
    """Every column, everything in it, and what each one is holding.

    **No cap by default.** The board is the shop's work surface, and work it
    declined to draw is work somebody does not do. It used to stop at a
    hundred a column, which is a number nobody chose for any reason to do
    with this shop.

    **The count is of the column, not of the cards.** They are the same
    number now in all but the extreme case, and when they differ the one a
    person wants is how much work is there.

    **The fetch is per column.** It used to be one query for the whole
    board, limited and ordered by date, which works until one column is
    busy: eight hundred new orders are newer than everything else, they
    fill the fetch on their own, and In Production and Assembly draw
    *nothing* — not fewer cards, none. A column going silently empty is a
    worse bug than a wrong heading, and was hiding behind one.
    """
    # One clock reading for the whole build, so every query below draws
    # the same line between a card that is still on the board and one that
    # has aged off it.
    cutoff = tracking.board_cutoff()

    # What is actually in each column. The board's own rule, asked of the
    # database rather than of the rows that happened to come back.
    counts = dict(
        (
            await session.execute(
                select(Order.status, func.count())
                .where(Order.status.in_(BOARD_COLUMNS), _on_board(cutoff))
                .group_by(Order.status)
            )
        ).all()
    )

    # A delivered card stops being drawn two days later. The order is not
    # touched — it is in the Orders tab with everything it ever had — but a
    # board that only grows is a board nobody scrolls to the bottom of.
    retired = (
        await session.scalar(
            select(func.count())
            .select_from(Order)
            .where(
                Order.status == ORDER_COMPLETE,
                Order.completed_at.is_not(None),
                Order.completed_at <= cutoff,
            )
        )
        or 0
    )

    # One small query per column rather than one big one for the board. Seven
    # indexed `where status = ? order by date limit 100` is nothing next to
    # the thing it buys: no column can take another's room, whatever the shop
    # sold this week.
    wanted: dict[str, list[Any]] = {}
    for name in BOARD_COLUMNS:
        wanted[name] = list(
            (
                await session.execute(
                    select(Order.id)
                    .where(Order.status == name, _on_board(cutoff))
                    .order_by(
                        Order.placed_at.desc().nullslast(), Order.created_at.desc()
                    )
                    # `is None` rather than a falsy check: a caller asking
                    # for nought means nought, and `or` would hand it the
                    # whole column instead.
                    .limit(
                        COLUMN_CEILING
                        if limit_per_column is None
                        else min(limit_per_column, COLUMN_CEILING)
                    )
                )
            )
            .scalars()
            .all()
        )

    found = {
        order.id: order
        for order in await _load_orders(
            session, [order_id for ids in wanted.values() for order_id in ids]
        )
    }

    return {
        "columns": [
            {
                "key": name,
                # Loaded in one go and put back in the order each column
                # asked for, because a single `in_` says nothing about order
                # and a column sorted by whatever the database felt like is
                # the bug this function already had once.
                "orders": [
                    order_card(found[order_id])
                    for order_id in wanted[name]
                    if order_id in found
                ],
                "count": counts.get(name, 0),
                # How many of that count are drawn. Equal to it almost
                # always; when it is not, the screen has to say so rather
                # than quietly show a hundred and call it the column.
                "showing": len(wanted[name]),
            }
            for name in BOARD_COLUMNS
        ],
        # Said out loud, because a card that silently stopped being drawn is
        # indistinguishable from one that was deleted — and nothing here is
        # ever deleted.
        "retired_from_board": retired,
        "complete_board_hours": COMPLETE_BOARD_HOURS,
        "integrations": await credentials.status_summary(session),
        # What the shop's flags are called and how they draw. Sent once with
        # the board rather than resolved onto every card: four hundred cards
        # carrying the word "Rush" is four hundred copies of a word that can
        # be renamed in one place, and the card that carries an id nobody
        # recognises simply does not draw it.
        "flag_options": await settings_store.get_order_flags(session),
    }


async def load_order_detail(session: AsyncSession, order_id) -> dict[str, Any] | None:
    order = (
        await session.execute(
            select(Order)
            .where(Order.id == order_id)
            .options(
                selectinload(Order.lines).selectinload(OrderLine.print_jobs),
                selectinload(Order.lines).selectinload(OrderLine.product),
                selectinload(Order.attachments),
            )
        )
    ).scalar_one_or_none()
    if order is None:
        return None
    payload = order_card(order)
    payload["raw_available"] = order.raw is not None
    payload["cancelled"] = order.status == ORDER_CANCELLED
    payload["carrier_code"] = order.carrier_code
    payload["service_code"] = order.service_code
    payload["has_label_pdf"] = order.label_pdf is not None
    # The address and the fee lines are drawer-sized, not card-sized: one is
    # read when packing and the other when somebody queries a number.
    payload["ship_to"] = order.ship_to
    payload["fee_lines"] = order.fee_lines or []
    # Loaded with the order rather than fetched by the drawer: the tab shows a
    # count before anybody opens it, and a second request to find out whether
    # there is anything to count is a request for nothing most of the time.
    payload["files"] = [attachments.serialize(row) for row in order.attachments]
    # So the drawer can draw and offer the shop's flags without a second
    # request for a list it is going to need every time it opens.
    payload["flag_options"] = await settings_store.get_order_flags(session)
    # What is still safe to change, and what is stopping the rest, so the
    # screen can grey out a box rather than let somebody fill it in and then
    # be told. The server checks the same rules again on the way back.
    payload["editable"] = await manual_orders.editability(session, order)
    bambuddy = await credentials.load(session, "bambuddy")
    base_url = (bambuddy.get("base_url") or "").rstrip("/") if bambuddy else ""
    payload["bambuddy_base_url"] = base_url or None
    if base_url:
        client = bambuddy_api.BambuddyClient(bambuddy)
        _attach_job_links(payload["lines"], client)
    return payload


def _attach_job_links(lines: list[dict[str, Any]], client: bambuddy_api.BambuddyClient) -> None:
    for line in lines:
        for job in line["print_jobs"]:
            job["bambuddy_url"] = client.queue_item_url(job.get("bambuddy_queue_id"))
        _attach_job_links(line["children"], client)

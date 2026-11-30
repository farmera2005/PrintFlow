"""Correcting an order that was typed in.

A typed order is the one kind PrintFlow owns outright, so it is the one kind
it may rewrite: nothing upstream is going to argue, because there is no
upstream. That is the whole reason this is allowed at all, and it is also the
boundary — a polled order is re-read on every poll and an edit here would be
undone without anybody being told.

What it may *not* rewrite is an order the shop has already acted on. A plate
on a machine, stock taken out of QuickBooks, an invoice sent, a label stuck to
a box: none of those come back when a number on a screen changes. So editing
is allowed in three pieces rather than all or nothing — a wrong buyer name and
a wrong quantity are not the same mistake — and each piece says what is
holding it.

The other claim worth testing is that a line change goes back through the
pipeline. Changing a quantity has to re-explode the bundle, re-decide the
stock and re-plan the plates, or the order says one thing and the work queued
for it says another.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.models import AuditLog, Order, OrderLine, PrintFile, PrintJob
from app.integrations.base import IntegrationError
from app.services import manual_orders, shipping
from app.services.manual_orders import ManualOrderError

from test_manual_orders import FakeQbo, FakeShipStation, lines_of, payload, seed_catalog


@pytest.fixture
def fake_qbo(monkeypatch):
    """Enough QuickBooks for decisioning to answer. Its own rather than
    imported, because importing a fixture by name shadows it at every use
    and buries the real warnings in the noise."""
    fake = FakeQbo({"QBO-T": 10})

    async def client_for(_session):
        return fake

    monkeypatch.setattr("app.services.allocation.qbo_api.client_for", client_for)
    return fake

pytestmark = pytest.mark.asyncio


async def _printable(db, product) -> None:
    """Give a product a file, so intake has something to plan a plate from.

    The shared catalogue has none — it was written for tests about matching
    and money — and a test about plates needs one or it proves nothing by
    finding none.
    """
    db.add(PrintFile(product_id=product.id, bambuddy_archive_id=501, units_per_plate=1))
    await db.flush()


async def _typed(db, catalog, **overrides) -> Order:
    """A plain typed order: two printed parts at £10 each."""
    return await manual_orders.create_order(
        db,
        payload(
            lines=[
                {"product_id": catalog["part"].id, "quantity": 2, "unit_price": "10.00"}
            ],
            **overrides,
        ),
    )


# --------------------------------------------------------------------------
# What can be changed
# --------------------------------------------------------------------------


class TestTheEasyFields:
    async def test_the_buyer_the_reference_and_the_date(self, db, fake_qbo):
        catalog = await seed_catalog(db)
        order = await _typed(db, catalog)
        await db.commit()

        result = await manual_orders.update_order(
            db,
            order,
            {
                "order_number": "PHONE-7",
                "buyer_name": "Dana Phone",
                "placed_at": datetime(2026, 10, 2, 9, 0, tzinfo=timezone.utc),
            },
        )
        await db.commit()

        assert set(result["changed"]) == {"reference", "buyer", "placed"}
        assert order.order_number == "PHONE-7"
        assert order.buyer_name == "Dana Phone"
        assert order.placed_at == datetime(2026, 10, 2, 9, 0, tzinfo=timezone.utc)

    async def test_the_reference_stays_the_channel_id(self, db, fake_qbo):
        """It doubles as `external_id`, which is what the unique index uses
        to refuse a second order with the same one. Leaving the old value
        behind would let the next edit collide with a ghost."""
        catalog = await seed_catalog(db)
        order = await _typed(db, catalog)
        await db.commit()

        await manual_orders.update_order(db, order, {"order_number": "PHONE-7"})
        await db.commit()
        assert order.external_id == "PHONE-7"

    async def test_a_reference_another_order_has_is_refused(self, db, fake_qbo):
        catalog = await seed_catalog(db)
        first = await _typed(db, catalog)
        second = await _typed(db, catalog)
        await db.commit()

        with pytest.raises(ManualOrderError, match="already called"):
            await manual_orders.update_order(
                db, second, {"order_number": first.order_number}
            )

    async def test_keeping_its_own_reference_is_not_a_clash(self, db, fake_qbo):
        catalog = await seed_catalog(db)
        order = await _typed(db, catalog)
        await db.commit()

        result = await manual_orders.update_order(
            db, order, {"order_number": order.order_number, "buyer_name": "Someone"}
        )
        assert result["changed"] == ["buyer"]

    async def test_an_empty_reference_is_refused(self, db, fake_qbo):
        """Blank generates one on a create. On an edit it would be asking to
        delete the thing written on the box."""
        catalog = await seed_catalog(db)
        order = await _typed(db, catalog)
        await db.commit()

        with pytest.raises(ManualOrderError, match="needs a reference"):
            await manual_orders.update_order(db, order, {"order_number": "   "})

    async def test_a_field_not_sent_is_a_field_not_touched(self, db, fake_qbo):
        """Absent and null are different instructions: one leaves the buyer
        alone, the other clears it."""
        catalog = await seed_catalog(db)
        order = await _typed(db, catalog, buyer_name="Dana Buyer")
        await db.commit()

        await manual_orders.update_order(db, order, {"currency": "GBP"})
        assert order.buyer_name == "Dana Buyer"

        await manual_orders.update_order(db, order, {"buyer_name": None})
        assert order.buyer_name is None

    async def test_nothing_changed_is_reported_as_nothing_changed(self, db, fake_qbo):
        catalog = await seed_catalog(db)
        order = await _typed(db, catalog, buyer_name="Dana Buyer")
        await db.commit()

        result = await manual_orders.update_order(db, order, {"buyer_name": "Dana Buyer"})
        assert result["changed"] == []


class TestTheFigures:
    async def test_shipping_moves_the_total(self, db, fake_qbo):
        catalog = await seed_catalog(db)
        order = await _typed(db, catalog)
        await db.commit()
        assert order.revenue == Decimal("20.00")

        await manual_orders.update_order(db, order, {"shipping_total": "4.50"})
        await db.commit()
        assert order.shipping_total == Decimal("4.50")
        assert order.revenue == Decimal("24.50")

    async def test_the_items_total_is_recomputed_from_the_lines(self, db, fake_qbo):
        """Not read back off the order. The two agree only because one is
        computed from the other, and reading it back would make them agree
        by accident instead."""
        catalog = await seed_catalog(db)
        order = await _typed(db, catalog)
        await db.commit()

        await manual_orders.update_order(db, order, {"tax_total": "1.00"})
        await db.commit()
        assert order.items_total == Decimal("20.00")
        assert order.revenue == Decimal("21.00")

    async def test_a_figure_that_is_not_a_number_names_its_box(self, db, fake_qbo):
        catalog = await seed_catalog(db)
        order = await _typed(db, catalog)
        await db.commit()

        with pytest.raises(ManualOrderError, match="Shipping is not a number"):
            await manual_orders.update_order(db, order, {"shipping_total": "lots"})
        assert order.shipping_total is None


class TestTheLines:
    async def test_changing_a_quantity_re_runs_the_pipeline(self, db, fake_qbo):
        """Not just the row: the plates planned for it have to follow, or the
        order says one thing and the queue says another."""
        catalog = await seed_catalog(db)
        order = await _typed(db, catalog)
        await db.commit()
        assert [line.qty_to_print for line in await lines_of(db, order)] == [2]

        await manual_orders.update_order(
            db,
            order,
            {
                "lines": [
                    {
                        "product_id": catalog["part"].id,
                        "quantity": 7,
                        "unit_price": "10.00",
                    }
                ]
            },
        )
        await db.commit()

        lines = await lines_of(db, order)
        assert [line.quantity for line in lines] == [7]
        assert [line.qty_to_print for line in lines] == [7]
        assert order.items_total == Decimal("70.00")

    async def test_the_old_lines_are_gone_not_added_to(self, db, fake_qbo):
        catalog = await seed_catalog(db)
        order = await _typed(db, catalog)
        await db.commit()

        await manual_orders.update_order(
            db,
            order,
            {
                "lines": [
                    {
                        "product_id": catalog["trinket"].id,
                        "quantity": 1,
                        "unit_price": "3.00",
                    }
                ]
            },
        )
        await db.commit()

        lines = await lines_of(db, order)
        assert [line.sku_raw for line in lines] == ["TRINKET"]

    async def test_a_bundle_re_explodes(self, db, fake_qbo):
        """The components are the pipeline's work, so they have to be redone
        from the new quantity rather than left at the old one."""
        catalog = await seed_catalog(db)
        order = await manual_orders.create_order(
            db,
            payload(
                lines=[
                    {"product_id": catalog["bundle"].id, "quantity": 1, "unit_price": "30.00"}
                ]
            ),
        )
        await db.commit()
        children = [line for line in await lines_of(db, order) if line.parent_line_id]
        assert [child.quantity for child in children] == [2]

        await manual_orders.update_order(
            db,
            order,
            {
                "lines": [
                    {"product_id": catalog["bundle"].id, "quantity": 3, "unit_price": "30.00"}
                ]
            },
        )
        await db.commit()

        children = [line for line in await lines_of(db, order) if line.parent_line_id]
        # Three gift sets of two parts each.
        assert [child.quantity for child in children] == [6]

    async def test_the_plates_planned_for_the_old_lines_go_with_them(self, db, fake_qbo):
        catalog = await seed_catalog(db)
        await _printable(db, catalog["part"])
        order = await _typed(db, catalog)
        await db.commit()
        before = (
            (await db.execute(select(PrintJob))).scalars().all()
        )
        assert before  # the create planned something

        await manual_orders.update_order(
            db,
            order,
            {
                "lines": [
                    {"product_id": catalog["trinket"].id, "quantity": 1, "unit_price": "3.00"}
                ]
            },
        )
        await db.commit()

        after = (await db.execute(select(PrintJob))).scalars().all()
        # Nothing is printed for a stocked item, and the plates for the part
        # that is no longer on the order are not left behind pointing at a
        # line that does not exist.
        assert after == []

    async def test_an_empty_line_list_is_refused(self, db, fake_qbo):
        catalog = await seed_catalog(db)
        order = await _typed(db, catalog)
        await db.commit()

        with pytest.raises(ManualOrderError, match="at least one line"):
            await manual_orders.update_order(db, order, {"lines": []})

    async def test_a_bad_line_leaves_the_order_as_it_was(self, db, fake_qbo):
        """Checked before anything is written. A half-applied edit lands on
        an order that already existed and was fine."""
        catalog = await seed_catalog(db)
        order = await _typed(db, catalog)
        await db.commit()

        with pytest.raises(ManualOrderError):
            await manual_orders.update_order(
                db,
                order,
                {
                    "lines": [
                        {"product_id": catalog["part"].id, "quantity": 4},
                        {"product_id": catalog["part"].id, "quantity": 0},
                    ]
                },
            )
        lines = await lines_of(db, order)
        assert [line.quantity for line in lines] == [2]


# --------------------------------------------------------------------------
# What cannot
# --------------------------------------------------------------------------


class TestWhatStopsAnEdit:
    async def test_a_polled_order_cannot_be_edited_at_all(self, db):
        """Not a judgement about the order so much as about the channel: the
        next poll would undo it and say nothing."""
        order = Order(
            source="etsy",
            etsy_receipt_id=9001,
            order_number="9001",
            buyer_name="Dana Buyer",
        )
        db.add(order)
        await db.commit()

        can = await manual_orders.editability(db, order)
        assert can["details"]["allowed"] is False
        assert "Etsy" in can["details"]["reason"]
        with pytest.raises(ManualOrderError, match="re-read on every poll"):
            await manual_orders.update_order(db, order, {"buyer_name": "Nope"})

    async def test_an_invoice_closes_the_figures_and_the_lines(self, db, fake_qbo):
        catalog = await seed_catalog(db)
        order = await _typed(db, catalog)
        order.qbo_invoice_id = "42"
        order.qbo_invoice_doc_number = "INV-42"
        await db.commit()

        can = await manual_orders.editability(db, order)
        assert can["money"]["allowed"] is False
        assert "INV-42" in can["money"]["reason"]
        assert can["lines"]["allowed"] is False

        with pytest.raises(ManualOrderError, match="INV-42"):
            await manual_orders.update_order(db, order, {"shipping_total": "1.00"})

    async def test_but_the_buyer_can_still_be_corrected(self, db, fake_qbo):
        """An invoice in QuickBooks is a reason not to move money about. It
        is not a reason to make somebody live with a misspelling."""
        catalog = await seed_catalog(db)
        order = await _typed(db, catalog)
        order.qbo_invoice_id = "42"
        await db.commit()

        assert (await manual_orders.editability(db, order))["details"]["allowed"] is True
        result = await manual_orders.update_order(db, order, {"buyer_name": "Fixed"})
        assert result["changed"] == ["buyer"]

    async def test_a_label_closes_the_lines(self, db, fake_qbo):
        """The parcel is made up. What is in it is no longer a question for
        this form."""
        catalog = await seed_catalog(db)
        order = await _typed(db, catalog)
        order.label_created_at = datetime.now(timezone.utc)
        await db.commit()

        can = await manual_orders.editability(db, order)
        assert can["lines"]["allowed"] is False
        assert "label" in can["lines"]["reason"].lower()
        assert can["money"]["allowed"] is True

    async def test_a_plate_that_reached_bambuddy_closes_the_lines(self, db, fake_qbo):
        catalog = await seed_catalog(db)
        order = await _typed(db, catalog)
        line = (await lines_of(db, order))[0]
        db.add(
            PrintJob(
                order_line_id=line.id,
                bambuddy_archive_id=501,
                units_expected=2,
                status="printing",
            )
        )
        await db.commit()
        await db.refresh(order)

        can = await manual_orders.editability(db, order)
        assert can["lines"]["allowed"] is False
        assert "Bambuddy" in can["lines"]["reason"]

    async def test_a_plate_still_only_planned_does_not(self, db, fake_qbo):
        """Pending means nothing has been sent anywhere. Those plates are
        thrown away and re-planned, which is the whole point."""
        catalog = await seed_catalog(db)
        await _printable(db, catalog["part"])
        order = await _typed(db, catalog)
        await db.commit()
        await db.refresh(order)

        jobs = (await db.execute(select(PrintJob))).scalars().all()
        assert jobs and {job.status for job in jobs} == {"pending"}
        assert (await manual_orders.editability(db, order))["lines"]["allowed"] is True

    async def test_a_failed_plate_does_not_either(self, db, fake_qbo):
        """It is not on a machine and never will be. Treating it as
        irreversible would lock an order precisely when somebody needs to
        change it."""
        catalog = await seed_catalog(db)
        order = await _typed(db, catalog)
        line = (await lines_of(db, order))[0]
        db.add(
            PrintJob(
                order_line_id=line.id,
                bambuddy_archive_id=501,
                units_expected=2,
                status="failed",
            )
        )
        await db.commit()
        await db.refresh(order)

        assert (await manual_orders.editability(db, order))["lines"]["allowed"] is True

    async def test_stock_out_of_quickbooks_closes_the_lines(self, db, fake_qbo):
        catalog = await seed_catalog(db)
        order = await _typed(db, catalog)
        line = (await lines_of(db, order))[0]
        line.qbo_stock_removed_at = datetime.now(timezone.utc)
        line.qbo_stock_qty = 2
        await db.commit()
        await db.refresh(order)

        can = await manual_orders.editability(db, order)
        assert can["lines"]["allowed"] is False
        assert "QuickBooks" in can["lines"]["reason"]


# --------------------------------------------------------------------------
# Over the wire
# --------------------------------------------------------------------------


class TestOverTheWire:
    async def test_an_edit_comes_back_as_the_order_it_made(self, db, signed_in, fake_qbo):
        """The screen re-renders from this reply, so it has to describe the
        order as it now is — found by editing a quantity and being handed
        back the quantity before it."""
        catalog = await seed_catalog(db)
        order = await _typed(db, catalog)
        await db.commit()

        response = await signed_in.patch(
            f"/api/orders/{order.id}",
            json={
                "lines": [
                    {
                        "product_id": str(catalog["part"].id),
                        "quantity": 9,
                        "unit_price": "10.00",
                    }
                ]
            },
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["edit"]["changed"] == ["lines"]
        assert [line["quantity"] for line in body["lines"]] == [9]
        assert body["items_total"] == "90.00"

    async def test_the_drawer_says_what_can_be_changed(self, db, signed_in, fake_qbo):
        catalog = await seed_catalog(db)
        order = await _typed(db, catalog)
        await db.commit()

        body = (await signed_in.get(f"/api/orders/{order.id}")).json()
        assert body["editable"]["lines"]["allowed"] is True
        # And the price is there, so the form can show the figure that was
        # typed rather than an empty box that would clear it.
        assert body["lines"][0]["unit_price"] == "10.00"

    async def test_a_polled_order_offers_no_edit(self, db, signed_in):
        order = Order(
            source="etsy", etsy_receipt_id=9100, order_number="9100", buyer_name="Dana"
        )
        db.add(order)
        await db.commit()

        body = (await signed_in.get(f"/api/orders/{order.id}")).json()
        assert body["editable"]["details"]["allowed"] is False

    async def test_a_refusal_is_a_sentence(self, db, signed_in, fake_qbo):
        """A person is looking at a form, and 400 is not a sentence."""
        catalog = await seed_catalog(db)
        order = await _typed(db, catalog)
        order.qbo_invoice_doc_number = "INV-9"
        order.qbo_invoice_id = "9"
        await db.commit()

        response = await signed_in.patch(
            f"/api/orders/{order.id}", json={"shipping_total": "2.00"}
        )
        assert response.status_code == 400
        assert "INV-9" in response.json()["detail"]

    async def test_the_edit_is_logged_with_what_moved(self, db, signed_in, fake_qbo):
        catalog = await seed_catalog(db)
        order = await _typed(db, catalog)
        await db.commit()

        await signed_in.patch(
            f"/api/orders/{order.id}", json={"buyer_name": "Dana Phone"}
        )
        row = (
            (
                await db.execute(
                    select(AuditLog)
                    .where(AuditLog.action == "order_edited")
                    .order_by(AuditLog.created_at.desc())
                )
            )
            .scalars()
            .first()
        )
        assert row.detail["changed"] == ["buyer"]

    async def test_it_takes_a_signed_in_user(self, db, client, fake_qbo):
        catalog = await seed_catalog(db)
        order = await _typed(db, catalog)
        await db.commit()
        response = await client.patch(
            f"/api/orders/{order.id}", json={"buyer_name": "Nope"}
        )
        assert response.status_code == 401


class TestItStaysOneOrder:
    async def test_an_edited_order_still_has_one_of_everything(self, db, fake_qbo):
        """Replacing lines deletes rows that other tables point at. The
        cascade is the database's, so this is the check that it is actually
        wired up rather than assumed."""
        catalog = await seed_catalog(db)
        order = await _typed(db, catalog)
        await db.commit()

        await manual_orders.update_order(
            db,
            order,
            {
                "lines": [
                    {"product_id": catalog["part"].id, "quantity": 1, "unit_price": "5.00"}
                ]
            },
        )
        await db.commit()

        orphans = (
            (
                await db.execute(
                    select(PrintJob).where(
                        PrintJob.order_line_id.notin_(
                            select(OrderLine.id)
                        )
                    )
                )
            )
            .scalars()
            .all()
        )
        assert orphans == []

    async def test_the_date_keeps_its_timezone(self, db, fake_qbo):
        """A naive datetime arriving from a form is read as UTC, the same as
        it is on a create."""
        catalog = await seed_catalog(db)
        order = await _typed(db, catalog)
        await db.commit()

        await manual_orders.update_order(
            db, order, {"placed_at": datetime(2026, 10, 2, 9, 0)}
        )
        await db.commit()
        assert order.placed_at == datetime(2026, 10, 2, 9, 0, tzinfo=timezone.utc)

    async def test_an_edit_does_not_disturb_the_note_or_the_flags(self, db, fake_qbo):
        """They are the shop's own marks and have nothing to do with what
        was typed on the order form."""
        catalog = await seed_catalog(db)
        order = await _typed(db, catalog)
        order.notes = "Ring before delivery."
        order.flags = ["rush"]
        await db.commit()

        await manual_orders.update_order(
            db,
            order,
            {
                "buyer_name": "Dana Phone",
                "lines": [
                    {"product_id": catalog["part"].id, "quantity": 1, "unit_price": "5.00"}
                ],
            },
        )
        await db.commit()
        assert order.notes == "Ring before delivery."
        assert order.flags == ["rush"]

    async def test_an_edit_does_not_move_the_card(self, db, fake_qbo):
        """Where a card sits is the operator's to decide. Re-running intake
        plans work; it does not get an opinion about the column."""
        catalog = await seed_catalog(db)
        order = await _typed(db, catalog)
        order.status = "assembly"
        await db.commit()

        await manual_orders.update_order(
            db,
            order,
            {
                "lines": [
                    {"product_id": catalog["part"].id, "quantity": 4, "unit_price": "5.00"}
                ]
            },
        )
        await db.commit()
        assert order.status == "assembly"

    async def test_an_old_order_can_be_dated_in_the_past(self, db, fake_qbo):
        catalog = await seed_catalog(db)
        order = await _typed(db, catalog)
        await db.commit()

        long_ago = datetime.now(timezone.utc) - timedelta(days=400)
        await manual_orders.update_order(db, order, {"placed_at": long_ago})
        await db.commit()
        assert order.placed_at == long_ago


class TestShipStationHearsAboutIt:
    """A correction that stops at PrintFlow is half a correction.

    ShipStation holds the order so somebody can pack it, and what is in the
    box and who it is for are exactly the things being changed here.
    """

    @pytest.fixture
    def fake_shipstation(self, monkeypatch):
        fake = FakeShipStation()

        async def client_for(_session):
            return fake

        monkeypatch.setattr("app.services.shipping.ss_api.client_for", client_for)
        return fake

    async def _sent(self, db, catalog, fake_shipstation) -> Order:
        order = await manual_orders.create_order(
            db,
            payload(
                lines=[
                    {"product_id": catalog["part"].id, "quantity": 2, "unit_price": "10.00"}
                ],
                ship_to={
                    "name": "Dana Buyer",
                    "first_line": "1 High Street",
                    "city": "Leeds",
                    "zip": "LS1 1AA",
                    "country": "GB",
                },
            ),
        )
        await shipping.send_to_shipstation(db, order)
        await db.commit()
        return order

    async def test_an_edit_is_carried_across(self, db, signed_in, fake_qbo, fake_shipstation):
        catalog = await seed_catalog(db)
        order = await self._sent(db, catalog, fake_shipstation)
        assert len(fake_shipstation.created) == 1

        response = await signed_in.patch(
            f"/api/orders/{order.id}", json={"buyer_name": "Dana Corrected"}
        )
        assert response.status_code == 200
        assert response.json()["edit"]["note"] is None
        # Under the same key, so ShipStation updates its order rather than
        # leaving two parcels to pack.
        assert len(fake_shipstation.created) == 2
        first, second = fake_shipstation.created
        assert first["orderKey"] == second["orderKey"]

    async def test_an_edit_that_changed_nothing_sends_nothing(
        self, db, signed_in, fake_qbo, fake_shipstation
    ):
        """Opening a form and closing it is not news."""
        catalog = await seed_catalog(db)
        order = await self._sent(db, catalog, fake_shipstation)

        await signed_in.patch(
            f"/api/orders/{order.id}", json={"buyer_name": order.buyer_name}
        )
        assert len(fake_shipstation.created) == 1

    async def test_an_order_shipstation_never_had_is_not_sent_now(
        self, db, signed_in, fake_qbo, fake_shipstation
    ):
        """Editing is not the moment to decide it should be over there."""
        catalog = await seed_catalog(db)
        order = await _typed(db, catalog)
        await db.commit()

        await signed_in.patch(
            f"/api/orders/{order.id}", json={"buyer_name": "Dana Corrected"}
        )
        assert fake_shipstation.created == []

    async def test_shipstation_falling_over_does_not_lose_the_edit(
        self, db, signed_in, fake_qbo, fake_shipstation, monkeypatch
    ):
        """The change is the shop's. ShipStation being unreachable is worth
        saying and not worth throwing it away over."""
        catalog = await seed_catalog(db)
        order = await self._sent(db, catalog, fake_shipstation)

        async def falls_over(_body):
            raise IntegrationError("shipstation", "ShipStation is not answering")

        monkeypatch.setattr(fake_shipstation, "create_order", falls_over)

        body = (
            await signed_in.patch(
                f"/api/orders/{order.id}", json={"buyer_name": "Dana Corrected"}
            )
        ).json()
        assert "ShipStation was not updated" in body["edit"]["note"]
        await db.refresh(order)
        assert order.buyer_name == "Dana Corrected"


class TestSavingWithoutChangingAnything:
    """The form sends its lines every time, so this is the common case."""

    async def test_the_same_lines_are_not_a_change(self, db, fake_qbo):
        catalog = await seed_catalog(db)
        order = await _typed(db, catalog)
        await db.commit()
        before = [line.id for line in await lines_of(db, order)]

        result = await manual_orders.update_order(
            db,
            order,
            {
                "lines": [
                    {"product_id": catalog["part"].id, "quantity": 2, "unit_price": "10.00"}
                ]
            },
        )
        await db.commit()

        assert result["changed"] == []
        # The same rows, not rebuilt ones with the same numbers on them.
        assert [line.id for line in await lines_of(db, order)] == before

    async def test_moving_a_row_alone_is_not_a_change(self, db, fake_qbo):
        """An order does not record what order its lines are in — they are
        written in one flush, share a timestamp and sort by a random id. So
        there is no sequence to have changed, and pretending there was would
        rebuild the whole order every time somebody dragged nothing."""
        catalog = await seed_catalog(db)
        order = await manual_orders.create_order(
            db,
            payload(
                lines=[
                    {"product_id": catalog["part"].id, "quantity": 1, "unit_price": "1.00"},
                    {"product_id": catalog["trinket"].id, "quantity": 1, "unit_price": "2.00"},
                ]
            ),
        )
        await db.commit()
        before = {line.id for line in await lines_of(db, order)}

        result = await manual_orders.update_order(
            db,
            order,
            {
                "lines": [
                    {"product_id": catalog["trinket"].id, "quantity": 1, "unit_price": "2.00"},
                    {"product_id": catalog["part"].id, "quantity": 1, "unit_price": "1.00"},
                ]
            },
        )
        await db.commit()
        assert result["changed"] == []
        assert {line.id for line in await lines_of(db, order)} == before

    async def test_two_rows_of_the_same_thing_are_still_counted(self, db, fake_qbo):
        """A bag, not a set: dropping one of two identical rows is a change
        even though the distinct things on the order did not move."""
        catalog = await seed_catalog(db)
        order = await manual_orders.create_order(
            db,
            payload(
                lines=[
                    {"product_id": catalog["part"].id, "quantity": 1, "unit_price": "1.00"},
                    {"product_id": catalog["part"].id, "quantity": 1, "unit_price": "1.00"},
                ]
            ),
        )
        await db.commit()

        result = await manual_orders.update_order(
            db,
            order,
            {
                "lines": [
                    {"product_id": catalog["part"].id, "quantity": 1, "unit_price": "1.00"}
                ]
            },
        )
        await db.commit()
        assert result["changed"] == ["lines"]
        assert len(await lines_of(db, order)) == 1

    async def test_only_the_price_moving_is_still_a_change(self, db, fake_qbo):
        catalog = await seed_catalog(db)
        order = await _typed(db, catalog)
        await db.commit()

        result = await manual_orders.update_order(
            db,
            order,
            {
                "lines": [
                    {"product_id": catalog["part"].id, "quantity": 2, "unit_price": "11.00"}
                ]
            },
        )
        await db.commit()
        assert result["changed"] == ["lines"]
        assert order.items_total == Decimal("22.00")

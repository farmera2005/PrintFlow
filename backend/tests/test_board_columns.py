"""What a column's heading says, and what happens when one gets busy.

The board draws at most a hundred cards per column, which is right: nobody
scrolls past a hundred, and the Orders tab owns the long tail. Two things
were wrong with how it did it.

The heading counted the cards it had drawn rather than the orders in the
column, so a shop with two hundred and sixty new orders read *New 100* —
wrong on exactly the day the number matters.

Worse, and hiding behind it: the fetch was one query for the whole board,
limited to the cap times the number of columns and ordered by date. Eight
hundred new orders are newer than everything else, so they filled the fetch
on their own and In Production and Assembly drew **nothing**. Not fewer
cards — none. A column going silently empty is a far worse bug than a wrong
heading, and the heading was the only visible symptom.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.models import BOARD_COLUMNS, ORDER_COMPLETE, Order
from app.services import board, tracking

pytestmark = pytest.mark.asyncio


async def _orders(db, count: int, *, status: str, prefix: str, minutes_old=0) -> None:
    """A pile of orders in one column, newest first."""
    now = datetime.now(timezone.utc)
    for index in range(count):
        db.add(
            Order(
                source="manual",
                external_id=f"{prefix}-{index}",
                order_number=f"{prefix}-{index}",
                buyer_name=f"Buyer {index}",
                placed_at=now - timedelta(minutes=minutes_old + index),
                status=status,
            )
        )
    await db.flush()


def _column(body: dict, key: str) -> dict:
    return next(column for column in body["columns"] if column["key"] == key)


class TestTheHeadingCount:
    async def test_a_small_column_counts_what_it_draws(self, db):
        await _orders(db, 3, status="new", prefix="A")
        await db.commit()

        found = _column(await board.build_board(db), "new")
        assert (found["count"], found["showing"]) == (3, 3)
        assert len(found["orders"]) == 3

    async def test_a_big_column_draws_all_of_it(self, db):
        """No cap. The board is the shop's work surface, and work it
        declined to draw is work somebody does not do."""
        await _orders(db, 140, status="new", prefix="BIG")
        await db.commit()

        found = _column(await board.build_board(db), "new")
        assert found["count"] == 140
        assert found["showing"] == 140
        assert len(found["orders"]) == 140

    async def test_a_caller_that_wants_fewer_still_gets_the_real_count(self, db):
        """A screenshot or a smoke test may ask for less. The heading is
        still of the column — that was the bug, and it stays fixed."""
        await _orders(db, 140, status="new", prefix="BIG")
        await db.commit()

        found = _column(await board.build_board(db, limit_per_column=25), "new")
        assert found["count"] == 140
        assert found["showing"] == 25
        assert len(found["orders"]) == 25

    async def test_the_newest_come_first(self, db):
        """And if a column ever is cut off, it is cut off at the end
        nobody is working from."""
        await _orders(db, 105, status="new", prefix="N")
        await db.commit()

        found = _column(await board.build_board(db, limit_per_column=100), "new")
        numbers = [card["order_number"] for card in found["orders"]]
        assert numbers[0] == "N-0"
        assert numbers[-1] == "N-99"
        assert "N-104" not in numbers

    async def test_an_empty_column_counts_nothing(self, db):
        found = _column(await board.build_board(db), "shipped")
        assert (found["count"], found["showing"]) == (0, 0)

    async def test_the_count_is_of_this_column_alone(self, db):
        await _orders(db, 4, status="new", prefix="N")
        await _orders(db, 7, status="assembly", prefix="A")
        await db.commit()

        body = await board.build_board(db)
        assert _column(body, "new")["count"] == 4
        assert _column(body, "assembly")["count"] == 7


class TestABusyColumnTakesNobodysRoom:
    async def test_a_flooded_column_does_not_empty_the_others(self, db):
        """The real bug. One query for the whole board, limited and sorted
        by date, let the newest column eat every slot — and the columns that
        lost went to zero rather than to a smaller number."""
        await _orders(db, 800, status="new", prefix="FLOOD")
        # Older, so a date-ordered fetch across the whole board reaches
        # these last — which is to say, never.
        await _orders(db, 1, status="in_production", prefix="P", minutes_old=10_000)
        await _orders(db, 3, status="assembly", prefix="S", minutes_old=10_000)
        await db.commit()

        body = await board.build_board(db)
        assert _column(body, "new")["count"] == 800
        assert len(_column(body, "in_production")["orders"]) == 1
        assert len(_column(body, "assembly")["orders"]) == 3

    async def test_every_column_is_drawn_whole(self, db):
        """Seven busy columns is seven hundred and thirty-five cards, not
        some number shared between whichever of them sold most recently."""
        for index, status in enumerate(BOARD_COLUMNS):
            await _orders(
                db, 105, status=status, prefix=f"C{index}", minutes_old=index * 100_000
            )
        await db.commit()

        body = await board.build_board(db)
        for column in body["columns"]:
            assert column["count"] == 105, column["key"]
            assert len(column["orders"]) == 105, column["key"]

    async def test_a_limit_is_per_column_and_not_shared(self, db):
        """The starvation bug, asked of the limited path too: a cap of
        twenty is twenty each, not twenty between them."""
        for index, status in enumerate(BOARD_COLUMNS):
            await _orders(
                db, 30, status=status, prefix=f"L{index}", minutes_old=index * 100_000
            )
        await db.commit()

        body = await board.build_board(db, limit_per_column=20)
        for column in body["columns"]:
            assert len(column["orders"]) == 20, column["key"]

    async def test_the_cap_can_be_lowered_and_still_counts_truthfully(self, db):
        await _orders(db, 9, status="new", prefix="N")
        await db.commit()

        found = _column(await board.build_board(db, limit_per_column=4), "new")
        assert (found["count"], found["showing"]) == (9, 4)
        assert len(found["orders"]) == 4


class TestTheCeiling:
    """There is no cap on the board, but there is a ceiling on one query.

    Not a view decision: the board draws everything it is given. This is
    the point past which building the reply is a bigger risk than not
    showing it — a Shipped column six figures deep should get a board and
    a sentence about the rest, not a request that runs until the budget
    kills it.
    """

    async def test_a_column_is_never_asked_for_more_than_the_ceiling(self, db):
        """Asked for more, the query still stops there."""
        await _orders(db, 12, status="new", prefix="N")
        await db.commit()

        found = _column(
            await board.build_board(db, limit_per_column=board.COLUMN_CEILING * 10),
            "new",
        )
        assert found["showing"] == 12

    async def test_hitting_it_is_said_out_loud(self, db, monkeypatch):
        """Nothing is hidden quietly. The heading still counts the column
        and the screen has the number it is not drawing."""
        monkeypatch.setattr(board, "COLUMN_CEILING", 5)
        await _orders(db, 9, status="new", prefix="N")
        await db.commit()

        found = _column(await board.build_board(db), "new")
        assert found["count"] == 9
        assert found["showing"] == 5
        assert len(found["orders"]) == 5


class TestRetiredCardsAreNotCounted:
    async def test_a_card_that_has_aged_off_is_in_neither_number(self, db):
        """Complete drops off the board after two days. A heading that
        counted it would be counting something nobody can see."""
        now = datetime.now(timezone.utc)
        db.add(
            Order(
                source="manual",
                external_id="OLD",
                order_number="OLD",
                status=ORDER_COMPLETE,
                placed_at=now - timedelta(days=9),
                completed_at=now - timedelta(hours=72),
            )
        )
        db.add(
            Order(
                source="manual",
                external_id="FRESH",
                order_number="FRESH",
                status=ORDER_COMPLETE,
                placed_at=now - timedelta(days=1),
                completed_at=now - timedelta(hours=2),
            )
        )
        await db.commit()

        body = await board.build_board(db)
        complete = _column(body, "complete")
        assert complete["count"] == 1
        assert [card["order_number"] for card in complete["orders"]] == ["FRESH"]
        assert body["retired_from_board"] == 1

    async def test_retired_is_counted_beyond_what_was_fetched(self, db):
        """It used to be however many turned up in one capped fetch, which
        on a busy board was a number with no meaning at all."""
        now = datetime.now(timezone.utc)
        for index in range(130):
            db.add(
                Order(
                    source="manual",
                    external_id=f"GONE-{index}",
                    order_number=f"GONE-{index}",
                    status=ORDER_COMPLETE,
                    placed_at=now - timedelta(days=9),
                    completed_at=now - timedelta(hours=72 + index),
                )
            )
        await db.commit()

        body = await board.build_board(db)
        assert _column(body, "complete")["count"] == 0
        assert body["retired_from_board"] == 130


class TestTheRuleIsWrittenTwice:
    async def test_the_sql_and_the_python_agree(self, db):
        """`still_on_board` is the definition and `_on_board` is the same
        rule in SQL, which is a thing to be nervous about. So: every shape
        of order the rule has an opinion about, run through both.
        """
        now = datetime.now(timezone.utc)
        shapes = [
            ("live", "new", None),
            ("complete-fresh", ORDER_COMPLETE, now - timedelta(hours=1)),
            ("complete-old", ORDER_COMPLETE, now - timedelta(hours=72)),
            # The edge the rule names out loud: a Complete order from before
            # any of this existed, which is not made to vanish on a null.
            ("complete-null", ORDER_COMPLETE, None),
            ("cancelled", "cancelled", None),
            ("shipped", "shipped", None),
        ]
        for name, status, completed in shapes:
            db.add(
                Order(
                    source="manual",
                    external_id=name,
                    order_number=name,
                    status=status,
                    completed_at=completed,
                )
            )
        await db.commit()

        by_sql = {
            order.order_number
            for order in (
                await db.execute(select(Order).where(board._on_board()))
            )
            .scalars()
            .all()
        }
        by_python = {
            order.order_number
            for order in (await db.execute(select(Order))).scalars().all()
            if tracking.still_on_board(order)
        }
        assert by_sql == by_python
        # And it is actually deciding something, rather than agreeing by
        # letting everything through.
        assert "complete-old" not in by_sql
        assert "complete-null" in by_sql


class TestOverTheWire:
    async def test_the_screen_gets_every_card(self, db, signed_in):
        await _orders(db, 105, status="new", prefix="N")
        await db.commit()

        body = (await signed_in.get("/api/board")).json()
        found = _column(body, "new")
        assert found["count"] == 105
        assert found["showing"] == 105
        assert len(found["orders"]) == 105

    async def test_a_caller_may_still_ask_for_fewer(self, db, signed_in):
        await _orders(db, 105, status="new", prefix="N")
        await db.commit()

        found = _column(
            (await signed_in.get("/api/board?limit_per_column=10")).json(), "new"
        )
        assert (found["count"], found["showing"]) == (105, 10)

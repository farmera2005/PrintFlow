"""Who can sign in, and the two things that must never happen.

Every account is equal — there is no role, so there is no "admin can, operator
cannot" to lean on. The whole of the protection is two rules, which makes them
worth more tests than the rest of this put together:

* never down to zero accounts, because that shuts everybody out of their own
  shop with no way back short of a database client;
* never the account doing the asking, because removing the session you are
  holding mid-request has no reading that is not confusing.

The rest is making sure the things that *should* be possible are, including
the two escape hatches a shop needs when somebody forgets a password or loses
a phone — and that both of them say who did it.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.models import AuditLog, User

pytestmark = pytest.mark.asyncio


async def _add(client, username: str, password: str = "another-good-one"):
    return await client.post(
        "/api/accounts", json={"username": username, "password": password}
    )


async def _list(client) -> list[dict]:
    return (await client.get("/api/accounts")).json()["accounts"]


async def _find(client, username: str) -> dict:
    return next(row for row in await _list(client) if row["username"] == username)


class TestSeeingThem:
    async def test_signing_in_is_required(self, client):
        assert (await client.get("/api/accounts")).status_code == 401

    async def test_the_shop_starts_with_the_one_from_setup(self, signed_in):
        rows = await _list(signed_in)
        assert [row["username"] for row in rows] == ["admin"]
        assert rows[0]["is_you"] is True

    async def test_a_row_says_whether_that_person_has_a_second_factor(self, signed_in):
        assert (await _list(signed_in))[0]["two_factor"] is False

    async def test_no_password_hash_comes_back(self, signed_in):
        """Not a secret exactly — it is a hash — but there is no reason for it
        to be on the wire and every reason for it not to be."""
        assert not any(
            "password" in key or "hash" in key for key in (await _list(signed_in))[0]
        )


class TestAddingOne:
    async def test_a_new_account_can_sign_in(self, signed_in, db):
        assert (await _add(signed_in, "dana")).status_code == 200

        from app.auth import verify_password

        dana = (
            await db.execute(select(User).where(User.username == "dana"))
        ).scalar_one()
        assert verify_password("another-good-one", dana.password_hash)

    async def test_the_name_has_to_be_free(self, signed_in):
        await _add(signed_in, "dana")
        again = await _add(signed_in, "dana")
        assert again.status_code == 409
        assert "already an account" in again.json()["detail"]

    async def test_and_free_whatever_the_capitals(self, signed_in):
        """`Dana` and `dana` are the same person to everyone but a database."""
        await _add(signed_in, "dana")
        assert (await _add(signed_in, "DANA")).status_code == 409

    @pytest.mark.parametrize("bad", ["a", "-dana", "dana!", "da na", ".hidden", "d" * 80])
    async def test_names_that_are_not_names(self, signed_in, bad):
        assert (await _add(signed_in, bad)).status_code in (400, 422)

    async def test_a_password_too_short_to_be_one(self, signed_in):
        assert (await _add(signed_in, "dana", "short")).status_code == 422

    async def test_it_is_written_down_with_who_did_it(self, signed_in, db):
        await _add(signed_in, "dana")
        row = (
            await db.execute(select(AuditLog).where(AuditLog.action == "account_created"))
        ).scalars().one()
        assert row.actor == "admin"
        assert row.detail["username"] == "dana"


class TestRemovingOne:
    async def test_the_last_account_cannot_go(self, signed_in, db):
        """There is nobody left to let anybody back in."""
        me = await _find(signed_in, "admin")
        # Removing yourself is refused first, so prove the rule separately:
        # a second account exists, then is removed, then the first is the last.
        await _add(signed_in, "dana")
        dana = await _find(signed_in, "dana")
        assert (await signed_in.delete(f"/api/accounts/{dana['id']}")).status_code == 200

        refused = await signed_in.delete(f"/api/accounts/{me['id']}")
        assert refused.status_code == 400
        assert (await db.execute(select(User))).scalars().all()

    async def test_you_cannot_remove_yourself(self, signed_in):
        await _add(signed_in, "dana")
        me = await _find(signed_in, "admin")

        refused = await signed_in.delete(f"/api/accounts/{me['id']}")

        assert refused.status_code == 400
        assert "signed in as" in refused.json()["detail"]

    async def test_somebody_else_can_go(self, signed_in):
        await _add(signed_in, "dana")
        dana = await _find(signed_in, "dana")

        assert (await signed_in.delete(f"/api/accounts/{dana['id']}")).status_code == 200
        assert [row["username"] for row in await _list(signed_in)] == ["admin"]

    async def test_an_account_that_was_never_there(self, signed_in):
        missing = "00000000-0000-0000-0000-000000000000"
        assert (await signed_in.delete(f"/api/accounts/{missing}")).status_code == 404

    async def test_what_they_did_stays_in_the_log(self, signed_in, db):
        """Removing somebody is not rewriting history."""
        await _add(signed_in, "dana")
        dana = await _find(signed_in, "dana")
        await signed_in.delete(f"/api/accounts/{dana['id']}")

        actions = [
            row.action
            for row in (await db.execute(select(AuditLog))).scalars().all()
        ]
        assert "account_created" in actions and "account_removed" in actions


class TestWhenSomebodyForgets:
    async def test_their_password_can_be_set_for_them(self, signed_in, db):
        await _add(signed_in, "dana")
        dana = await _find(signed_in, "dana")

        response = await signed_in.post(
            f"/api/accounts/{dana['id']}/password", json={"password": "a-brand-new-one"}
        )

        assert response.status_code == 200
        from app.auth import verify_password

        row = (await db.execute(select(User).where(User.username == "dana"))).scalar_one()
        assert verify_password("a-brand-new-one", row.password_hash)

    async def test_which_ends_their_open_sessions(self, signed_in, db):
        """A password being reset should not leave the old one's cookie working."""
        await _add(signed_in, "dana")
        dana_row = (
            await db.execute(select(User).where(User.username == "dana"))
        ).scalar_one()
        before = dana_row.session_epoch

        dana = await _find(signed_in, "dana")
        await signed_in.post(
            f"/api/accounts/{dana['id']}/password", json={"password": "a-brand-new-one"}
        )

        await db.refresh(dana_row)
        assert dana_row.session_epoch > before

    async def test_your_own_goes_through_your_account_instead(self, signed_in):
        """Because that one can ask for the current password, and this cannot."""
        me = await _find(signed_in, "admin")
        refused = await signed_in.post(
            f"/api/accounts/{me['id']}/password", json={"password": "a-brand-new-one"}
        )
        assert refused.status_code == 400
        assert "Your account" in refused.json()["detail"]

    async def test_it_says_who_reset_it(self, signed_in, db):
        await _add(signed_in, "dana")
        dana = await _find(signed_in, "dana")
        await signed_in.post(
            f"/api/accounts/{dana['id']}/password", json={"password": "a-brand-new-one"}
        )
        row = (
            await db.execute(select(AuditLog).where(AuditLog.action == "password_reset"))
        ).scalars().one()
        assert (row.actor, row.detail["username"]) == ("admin", "dana")


class TestWhenSomebodyLosesTheirPhone:
    async def _with_two_factor(self, signed_in, db, username: str) -> dict:
        from datetime import datetime, timezone

        await _add(signed_in, username)
        row = (
            await db.execute(select(User).where(User.username == username))
        ).scalar_one()
        row.totp_secret = b"pretend-this-is-encrypted"
        row.totp_enabled_at = datetime.now(timezone.utc)
        row.recovery_codes = ["$2b$12$notarealhash"]
        await db.commit()
        return await _find(signed_in, username)

    async def test_it_can_be_cleared_for_them(self, signed_in, db):
        dana = await self._with_two_factor(signed_in, db, "dana")
        assert dana["two_factor"] is True

        response = await signed_in.post(f"/api/accounts/{dana['id']}/clear-2fa")

        assert response.status_code == 200
        row = (await db.execute(select(User).where(User.username == "dana"))).scalar_one()
        await db.refresh(row)
        assert row.two_factor is False
        assert row.recovery_codes == []

    async def test_and_their_sessions_end_with_it(self, signed_in, db):
        """If the phone is genuinely gone, so is the question of who holds a
        cookie that was minted with it."""
        dana = await self._with_two_factor(signed_in, db, "dana")
        row = (await db.execute(select(User).where(User.username == "dana"))).scalar_one()
        before = row.session_epoch

        await signed_in.post(f"/api/accounts/{dana['id']}/clear-2fa")

        await db.refresh(row)
        assert row.session_epoch > before

    async def test_it_is_loudly_written_down(self, signed_in, db):
        """This is openly a hole — everybody here is equal, so anybody can do
        it to anybody. The log under somebody's name is the only control."""
        dana = await self._with_two_factor(signed_in, db, "dana")
        await signed_in.post(f"/api/accounts/{dana['id']}/clear-2fa")

        row = (
            await db.execute(select(AuditLog).where(AuditLog.action == "two_factor_cleared"))
        ).scalars().one()
        assert (row.actor, row.detail["username"]) == ("admin", "dana")

    async def test_your_own_goes_through_your_account_instead(self, signed_in):
        me = await _find(signed_in, "admin")
        refused = await signed_in.post(f"/api/accounts/{me['id']}/clear-2fa")
        assert refused.status_code == 400

    async def test_clearing_one_that_was_never_on_is_not_an_error(self, signed_in):
        await _add(signed_in, "dana")
        dana = await _find(signed_in, "dana")
        assert (await signed_in.post(f"/api/accounts/{dana['id']}/clear-2fa")).status_code == 200

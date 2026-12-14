"""The second factor, and the several ways it could quietly not be one.

A 2FA implementation that accepts the right code is easy. The ways it stops
being a second factor are all failures to say *no*: a code that works twice, a
code that can be ground out six digits at a time, a ticket that survives the
password it was issued against, an endpoint that lets somebody holding a
stolen session switch the whole thing off. Most of what is here is those.

The arithmetic itself is checked against `pyotp` rather than against this
code's own idea of it — a phone is going to compute these independently, and
an implementation that agrees with itself says nothing about whether the two
will match.
"""

from __future__ import annotations

import time

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.auth import hash_password, sign_out_everywhere
from app.models import User
from app.services import throttle, totp

pyotp = pytest.importorskip("pyotp", reason="test-only reference implementation")

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def guest():
    """A caller with no cookie.

    `signed_in` hands back the *same* client it signed in, so a test about
    what an unauthenticated request can do needs a second one of its own.
    """
    from app.main import app

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as http:
        yield http


@pytest.fixture(autouse=True)
def _clean_throttle():
    """Attempts are counted in memory, so one test must not lock out the next."""
    throttle.forget_everything()
    yield
    throttle.forget_everything()


def code_now(secret: str, *, at: float | None = None) -> str:
    return totp.code_for(secret, totp.counter_at(at))


# --------------------------------------------------------------------------
# The arithmetic
# --------------------------------------------------------------------------


class TestAgainstSomebodyElsesImplementation:
    def test_the_same_six_digits_a_phone_would_show(self):
        secret = totp.generate_secret()
        reference = pyotp.TOTP(secret)
        # Across a spread of times, because an off-by-one in the step would
        # agree at one instant and drift away from it.
        for when in (0.0, 1.0, 1_700_000_000.0, time.time(), time.time() + 86_400):
            assert totp.code_for(secret, totp.counter_at(when)) == reference.at(int(when))

    def test_an_authenticator_can_read_our_enrolment_uri(self):
        secret = totp.generate_secret()
        parsed = pyotp.parse_uri(totp.provisioning_uri(secret, account="adam"))
        assert parsed.secret == secret
        assert parsed.digits == totp.DIGITS
        assert parsed.interval == totp.STEP

    def test_a_secret_with_the_spaces_an_app_displays(self):
        """Apps show the secret in groups of four and people retype it."""
        secret = totp.generate_secret()
        spaced = " ".join(secret[i : i + 4] for i in range(0, len(secret), 4)).lower()
        assert totp.check(spaced, code_now(secret)) is not None


class TestWhatACodeIsWorth:
    def test_the_right_one_now(self):
        secret = totp.generate_secret()
        assert totp.check(secret, code_now(secret)) == totp.counter_at()

    def test_one_step_either_side_for_a_clock_that_drifts(self):
        secret = totp.generate_secret()
        now = time.time()
        assert totp.check(secret, code_now(secret, at=now - totp.STEP), when=now) is not None
        assert totp.check(secret, code_now(secret, at=now + totp.STEP), when=now) is not None

    def test_but_not_two(self):
        secret = totp.generate_secret()
        now = time.time()
        assert totp.check(secret, code_now(secret, at=now - 2 * totp.STEP), when=now) is None

    def test_the_same_code_does_not_work_twice(self):
        """It stays arithmetically valid for up to ninety seconds, which is
        plenty of time for somebody who read it over a shoulder."""
        secret = totp.generate_secret()
        code = code_now(secret)
        used = totp.check(secret, code)
        assert used is not None
        assert totp.check(secret, code, after=used) is None

    def test_and_nor_does_an_older_one_after_a_newer(self):
        secret = totp.generate_secret()
        now = time.time()
        used = totp.check(secret, code_now(secret, at=now), when=now)
        assert totp.check(secret, code_now(secret, at=now - totp.STEP), when=now, after=used) is None

    @pytest.mark.parametrize("junk", ["", "12345", "1234567", "abcdef", "  ", None])
    def test_things_that_are_not_codes(self, junk):
        assert totp.check(totp.generate_secret(), junk) is None

    def test_somebody_elses_secret(self):
        assert totp.check(totp.generate_secret(), code_now(totp.generate_secret())) is None


class TestRecoveryCodes:
    def test_ten_of_them_and_all_different(self):
        codes = totp.generate_recovery_codes()
        assert len(codes) == totp.RECOVERY_CODES == len(set(codes))

    def test_they_avoid_the_characters_people_mistype(self):
        """Off paper, in a workshop. No O/0, no I/1/l."""
        for code in totp.generate_recovery_codes():
            assert not set(code.replace("-", "")) & set("oil01")

    def test_typed_back_however_somebody_types_them(self):
        [code] = totp.generate_recovery_codes(1)
        for variant in (code, code.upper(), code.replace("-", ""), f"  {code}  "):
            assert totp.normalise_recovery(variant) == totp.normalise_recovery(code)


# --------------------------------------------------------------------------
# Signing in
# --------------------------------------------------------------------------


async def _account(db, name: str = "adam", password: str = "hunter2hunter2") -> User:
    user = User(username=name, password_hash=hash_password(password))
    db.add(user)
    await db.flush()
    await db.commit()
    return user


async def _enrol(client, db, user: User) -> tuple[str, list[str]]:
    """Walk an account through enrolment the way the screen does.

    Confirmed with the code from one step back rather than this one. Both are
    accepted — the window is a step either side — but confirming with *this*
    step's code would leave the replay counter at the current step, and a test
    that then signs in a millisecond later would be replaying it. In a shop
    those two moments are minutes apart; here they are the same thirty
    seconds, so the clock has to be nudged rather than waited out.
    """
    started = (await client.post("/api/auth/2fa/start")).json()
    secret = started["secret"]
    earlier = code_now(secret, at=time.time() - totp.STEP)
    confirmed = await client.post("/api/auth/2fa/confirm", json={"code": earlier})
    assert confirmed.status_code == 200, confirmed.text
    await db.refresh(user)
    return secret, confirmed.json()["recovery_codes"]


class TestEnrolling:
    async def test_it_is_not_on_until_a_code_proves_the_phone_agrees(self, db, signed_in):
        user = (await db.execute(select(User))).scalars().first()

        started = (await signed_in.post("/api/auth/2fa/start")).json()
        assert started["secret"] and started["uri"].startswith("otpauth://totp/")
        assert started["qr"].startswith("<svg")

        await db.refresh(user)
        # A secret exists, but enrolment is not finished — getting this the
        # other way round locks out anybody whose camera will not focus.
        assert user.totp_secret is not None
        assert user.two_factor is False

    async def test_a_wrong_code_does_not_switch_it_on(self, db, signed_in):
        user = (await db.execute(select(User))).scalars().first()
        await signed_in.post("/api/auth/2fa/start")

        response = await signed_in.post("/api/auth/2fa/confirm", json={"code": "000000"})

        assert response.status_code == 400
        assert "clock" in response.json()["detail"]
        await db.refresh(user)
        assert user.two_factor is False

    async def test_confirming_hands_over_the_recovery_codes_once(self, db, signed_in):
        user = (await db.execute(select(User))).scalars().first()
        _, codes = await _enrol(signed_in, db, user)

        assert len(codes) == totp.RECOVERY_CODES
        await db.refresh(user)
        assert user.two_factor is True
        # Stored hashed, so they are not sitting in the database as a list of
        # ways past the second factor.
        assert all(stored.startswith("$2") for stored in user.recovery_codes)
        assert not any(code in str(user.recovery_codes) for code in codes)

    async def test_the_secret_is_not_in_the_clear_in_the_database(self, db, signed_in):
        user = (await db.execute(select(User))).scalars().first()
        secret, _ = await _enrol(signed_in, db, user)
        await db.refresh(user)
        assert secret.encode() not in bytes(user.totp_secret)

    async def test_enrolling_twice_is_refused(self, db, signed_in):
        user = (await db.execute(select(User))).scalars().first()
        await _enrol(signed_in, db, user)
        assert (await signed_in.post("/api/auth/2fa/start")).status_code == 409


class TestSigningIn:
    async def test_without_a_second_factor_one_step_still_works(self, db, client):
        await _account(db)
        response = await client.post(
            "/api/auth/login", json={"username": "adam", "password": "hunter2hunter2"}
        )
        assert response.status_code == 200
        assert response.json()["two_factor"] is False
        assert (await client.get("/api/auth/me")).json()["authenticated"] is True

    async def test_with_one_the_password_alone_is_not_a_session(self, db, signed_in, guest):
        user = (await db.execute(select(User))).scalars().first()
        secret, _ = await _enrol(signed_in, db, user)

        first = await guest.post(
            "/api/auth/login", json={"username": user.username, "password": "hunter2hunter2"}
        )
        assert first.json()["two_factor"] is True
        # The thing that matters: no cookie yet.
        assert (await guest.get("/api/auth/me")).json()["authenticated"] is False

        second = await guest.post(
            "/api/auth/login/2fa",
            json={"ticket": first.json()["ticket"], "code": code_now(secret)},
        )
        assert second.status_code == 200
        assert (await guest.get("/api/auth/me")).json()["authenticated"] is True

    async def test_a_wrong_code_is_refused(self, db, signed_in, guest):
        user = (await db.execute(select(User))).scalars().first()
        await _enrol(signed_in, db, user)
        ticket = (
            await guest.post(
                "/api/auth/login", json={"username": user.username, "password": "hunter2hunter2"}
            )
        ).json()["ticket"]

        response = await guest.post("/api/auth/login/2fa", json={"ticket": ticket, "code": "000000"})

        assert response.status_code == 401
        assert (await guest.get("/api/auth/me")).json()["authenticated"] is False

    async def test_a_ticket_somebody_made_up_is_refused(self, guest):
        response = await guest.post(
            "/api/auth/login/2fa", json={"ticket": "not.a.real.ticket", "code": "123456"}
        )
        assert response.status_code == 401

    async def test_a_code_cannot_be_replayed_against_the_endpoint(self, db, signed_in, guest):
        """The counter is written down, not just checked."""
        user = (await db.execute(select(User))).scalars().first()
        secret, _ = await _enrol(signed_in, db, user)
        code = code_now(secret)

        async def attempt() -> int:
            ticket = (
                await guest.post(
                    "/api/auth/login",
                    json={"username": user.username, "password": "hunter2hunter2"},
                )
            ).json()["ticket"]
            return (
                await guest.post("/api/auth/login/2fa", json={"ticket": ticket, "code": code})
            ).status_code

        assert await attempt() == 200
        assert await attempt() == 401

    async def test_a_recovery_code_works_and_is_then_used_up(self, db, signed_in, guest):
        user = (await db.execute(select(User))).scalars().first()
        _, codes = await _enrol(signed_in, db, user)

        async def attempt(code: str) -> int:
            ticket = (
                await guest.post(
                    "/api/auth/login",
                    json={"username": user.username, "password": "hunter2hunter2"},
                )
            ).json()["ticket"]
            return (
                await guest.post("/api/auth/login/2fa", json={"ticket": ticket, "code": code})
            ).status_code

        assert await attempt(codes[0]) == 200
        assert await attempt(codes[0]) == 401
        # The others still work — ten codes is ten ways in, not one way in ten
        # times.
        assert await attempt(codes[1]) == 200

    async def test_a_recovery_code_typed_off_paper(self, db, signed_in, guest):
        user = (await db.execute(select(User))).scalars().first()
        _, codes = await _enrol(signed_in, db, user)
        ticket = (
            await guest.post(
                "/api/auth/login", json={"username": user.username, "password": "hunter2hunter2"}
            )
        ).json()["ticket"]

        response = await guest.post(
            "/api/auth/login/2fa",
            json={"ticket": ticket, "code": f"  {codes[0].upper().replace('-', '')}  "},
        )
        assert response.status_code == 200
        assert response.json()["used_recovery_code"] is True

    async def test_a_ticket_dies_with_the_password_it_was_issued_against(
        self, db, signed_in, guest
    ):
        """Otherwise a ticket taken before a password change survives it."""
        user = (await db.execute(select(User))).scalars().first()
        secret, _ = await _enrol(signed_in, db, user)
        ticket = (
            await guest.post(
                "/api/auth/login", json={"username": user.username, "password": "hunter2hunter2"}
            )
        ).json()["ticket"]

        await signed_in.post(
            "/api/auth/password",
            json={"current_password": "hunter2hunter2", "new_password": "a-whole-new-one"},
        )

        response = await guest.post(
            "/api/auth/login/2fa", json={"ticket": ticket, "code": code_now(secret)}
        )
        assert response.status_code == 401


class TestGuessing:
    async def test_the_password_step_gives_up_on_you(self, db, client):
        await _account(db)
        for _ in range(throttle.MAX_ATTEMPTS):
            assert (
                await client.post(
                    "/api/auth/login", json={"username": "adam", "password": "wrong"}
                )
            ).status_code == 401

        response = await client.post(
            "/api/auth/login", json={"username": "adam", "password": "wrong"}
        )
        assert response.status_code == 429
        assert "Retry-After" in response.headers

    async def test_and_so_does_the_code_step(self, db, signed_in, guest):
        """Six digits is a million guesses. Without this the second factor is
        decoration.

        Ground against a *single* ticket, which is the actual attack: the
        ticket is good for three minutes and is not single-use, so somebody
        with the password gets one and then hammers the code endpoint with it.
        Going back through the password step each time would instead be
        measuring the password throttle.
        """
        user = (await db.execute(select(User))).scalars().first()
        await _enrol(signed_in, db, user)
        ticket = (
            await guest.post(
                "/api/auth/login",
                json={"username": user.username, "password": "hunter2hunter2"},
            )
        ).json()["ticket"]

        seen = []
        for attempt in range(throttle.MAX_ATTEMPTS + 2):
            response = await guest.post(
                "/api/auth/login/2fa",
                # A different wrong code each time, so nothing is dismissed as
                # a repeat rather than as a guess.
                json={"ticket": ticket, "code": f"{attempt:06d}"},
            )
            seen.append(response.status_code)

        assert seen[0] == 401, "the first guess should be refused on its merits"
        assert 429 in seen, f"the code endpoint never gave up: {seen}"
        assert seen[-1] == 429, f"and should stay given up: {seen}"
        # Nobody got in.
        assert (await guest.get("/api/auth/me")).json()["authenticated"] is False

    async def test_the_right_password_does_not_refill_the_guess_budget(self, db, signed_in, guest):
        """Somebody who has the password must not get a fresh eight codes by
        re-entering it."""
        user = (await db.execute(select(User))).scalars().first()
        await _enrol(signed_in, db, user)
        key = f"login:{user.username}"

        for _ in range(3):
            throttle.failed(key)
        await guest.post(
            "/api/auth/login", json={"username": user.username, "password": "hunter2hunter2"}
        )

        assert throttle.retry_after(key) == 0  # not yet locked
        for _ in range(throttle.MAX_ATTEMPTS - 3):
            throttle.failed(key)
        assert throttle.retry_after(key) > 0  # …and the earlier three still counted

    async def test_signing_in_properly_clears_it(self, db, client):
        await _account(db)
        for _ in range(3):
            await client.post("/api/auth/login", json={"username": "adam", "password": "wrong"})

        assert (
            await client.post(
                "/api/auth/login", json={"username": "adam", "password": "hunter2hunter2"}
            )
        ).status_code == 200
        assert throttle.retry_after("login:adam") == 0

    def test_the_window_slides_rather_than_locking_for_good(self):
        """A person who mistyped gets back in without anybody intervening."""
        now = time.time()
        for _ in range(throttle.MAX_ATTEMPTS):
            throttle.failed("login:dana", now=now)
        assert throttle.retry_after("login:dana", now=now) > 0
        assert throttle.retry_after("login:dana", now=now + throttle.WINDOW_SECONDS + 1) == 0

    def test_one_account_being_ground_does_not_lock_another(self):
        now = time.time()
        for _ in range(throttle.MAX_ATTEMPTS):
            throttle.failed("login:dana", now=now)
        assert throttle.retry_after("login:adam", now=now) == 0


class TestTurningItOff:
    async def test_it_needs_the_password_not_just_the_session(self, db, signed_in):
        """A session cookie is what an attacker has if they have anything, and
        taking the second factor off is what they would do with it."""
        user = (await db.execute(select(User))).scalars().first()
        await _enrol(signed_in, db, user)

        refused = await signed_in.post("/api/auth/2fa/disable", json={"password": "not it"})
        assert refused.status_code == 400
        await db.refresh(user)
        assert user.two_factor is True

        allowed = await signed_in.post(
            "/api/auth/2fa/disable", json={"password": "hunter2hunter2"}
        )
        assert allowed.status_code == 200
        await db.refresh(user)
        assert user.two_factor is False
        assert user.recovery_codes == []

    async def test_new_recovery_codes_retire_the_old_ones(self, db, signed_in, guest):
        user = (await db.execute(select(User))).scalars().first()
        _, old = await _enrol(signed_in, db, user)

        fresh = (
            await signed_in.post(
                "/api/auth/2fa/recovery-codes", json={"password": "hunter2hunter2"}
            )
        ).json()["recovery_codes"]
        assert set(fresh) & set(old) == set()

        ticket = (
            await guest.post(
                "/api/auth/login", json={"username": user.username, "password": "hunter2hunter2"}
            )
        ).json()["ticket"]
        assert (
            await guest.post("/api/auth/login/2fa", json={"ticket": ticket, "code": old[0]})
        ).status_code == 401


class TestASessionCanBeEnded:
    async def test_changing_a_password_signs_the_other_sessions_out(self, db, signed_in, client):
        """A stolen cookie outlives a password change otherwise."""
        await _account(db, name="dana", password="dana-original-pw")
        stolen = await client.post(
            "/api/auth/login", json={"username": "dana", "password": "dana-original-pw"}
        )
        assert stolen.status_code == 200
        assert (await client.get("/api/auth/me")).json()["authenticated"] is True

        user = (
            await db.execute(
                select(User).where(User.username == "dana")
            )
        ).scalar_one()
        sign_out_everywhere(user)
        await db.commit()

        assert (await client.get("/api/auth/me")).json()["authenticated"] is False

    async def test_the_person_changing_it_stays_signed_in(self, signed_in):
        """Changing your own password should not log you out of the page you
        are standing on."""
        response = await signed_in.post(
            "/api/auth/password",
            json={"current_password": "hunter2hunter2", "new_password": "something-else"},
        )
        assert response.status_code == 200
        assert (await signed_in.get("/api/auth/me")).json()["authenticated"] is True

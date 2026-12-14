"""Signing in, and the second factor if the account has one.

Sign-in is two requests when 2FA is on, because the password and the code are
two separate things to get wrong and the person needs to be told which. Between
them is a short-lived signed ticket rather than a half-made session: a cookie
that means "password accepted, code outstanding" is a cookie that has to be
checked for incompleteness at every single endpoint, and the one place that
forgets is the whole second factor gone.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

import bcrypt
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..auth import (
    clear_session,
    current_user,
    hash_password,
    issue_session,
    require_user,
    sign_out_everywhere,
    verify_password,
)
from ..config import get_config
from ..crypto import CredentialDecryptionError, decrypt_json, encrypt_json
from ..db import get_session
from ..models import User
from ..services import audit, throttle, totp

router = APIRouter(prefix="/api/auth", tags=["auth"])

# How long the half-signed-in ticket is good for. Long enough to find a phone
# and read it, short enough that one left on a shared screen is no use.
TICKET_SECONDS = 180
_TICKET_SALT = "printflow-2fa-ticket-v1"


def _tickets() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(get_config().secret_key, salt=_TICKET_SALT)


def _secret_of(user: User) -> str:
    """This account's TOTP secret, out of the encrypted blob it lives in."""
    return str(decrypt_json(user.totp_secret).get("secret") or "")


def _store_secret(user: User, secret: str) -> None:
    user.totp_secret = encrypt_json({"secret": secret})


# --------------------------------------------------------------------------
# Signing in
# --------------------------------------------------------------------------


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=200)
    password: str = Field(min_length=1, max_length=200)


@router.post("/login")
async def login(
    body: LoginRequest,
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_session),
) -> dict:
    name = body.username.strip()
    wait = throttle.retry_after(f"login:{name}")
    if wait:
        # Refused before anything is checked, so a locked-out name costs no
        # password hashing and no database read.
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            f"Too many attempts. Try again in {max(1, wait // 60)} minute"
            f"{'' if wait // 60 == 1 else 's'}.",
            headers={"Retry-After": str(wait)},
        )

    user = (
        await session.execute(select(User).where(User.username == name))
    ).scalar_one_or_none()
    if user is None or not verify_password(body.password, user.password_hash):
        throttle.failed(f"login:{name}")
        # Same message either way — don't leak whether the username exists.
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Incorrect username or password")

    if user.two_factor:
        # Deliberately *not* clearing the throttle here. The password was
        # right, but this sign-in is not finished, and clearing it would hand
        # a fresh budget of code guesses to anybody who has the password.
        return {
            "two_factor": True,
            "ticket": _tickets().dumps({"uid": str(user.id), "epoch": int(user.session_epoch or 0)}),
        }

    throttle.succeeded(f"login:{name}")
    issue_session(response, user, request)
    return {"username": user.username, "two_factor": False}


class SecondFactorRequest(BaseModel):
    ticket: str = Field(min_length=1, max_length=2000)
    # Long enough for a recovery code with its hyphen, which is the other
    # thing that can be typed here.
    code: str = Field(min_length=1, max_length=40)


@router.post("/login/2fa")
async def login_second_factor(
    body: SecondFactorRequest,
    request: Request,
    response: Response,
    session: AsyncSession = Depends(get_session),
) -> dict:
    try:
        claim = _tickets().loads(body.ticket, max_age=TICKET_SECONDS)
    except SignatureExpired as exc:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, "That took too long — sign in again."
        ) from exc
    except BadSignature as exc:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Sign in again.") from exc

    try:
        user = await session.get(User, uuid.UUID(str(claim.get("uid"))))
    except (TypeError, ValueError):
        user = None
    if user is None or not user.two_factor:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Sign in again.")
    # The ticket was minted against a particular state of the account. If the
    # password was changed or the account signed out everywhere in the ninety
    # seconds since, the ticket is stale.
    if int(claim.get("epoch") or 0) != int(user.session_epoch or 0):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Sign in again.")

    key = f"login:{user.username}"
    wait = throttle.retry_after(key)
    if wait:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            f"Too many attempts. Try again in {max(1, wait // 60)} minute"
            f"{'' if wait // 60 == 1 else 's'}.",
            headers={"Retry-After": str(wait)},
        )

    used_recovery = False
    try:
        counter = totp.check(
            _secret_of(user), body.code, after=int(user.totp_last_counter or 0)
        )
    except (CredentialDecryptionError, ValueError, TypeError):
        counter = None

    if counter is not None:
        # Remembered so this code cannot be used a second time inside the
        # ninety seconds it stays arithmetically valid.
        user.totp_last_counter = counter
    else:
        used_recovery = _spend_recovery_code(user, body.code)
        if not used_recovery:
            # Nothing is written. A wrong code spends a recovery code only if
            # it *was* one, and the attempt itself is counted in memory — so
            # committing here would only imply a change that did not happen.
            throttle.failed(key)
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "That code is not right.")

    throttle.succeeded(key)
    if used_recovery:
        await audit.record(
            session,
            entity_type="user",
            entity_id=user.id,
            action="recovery_code_used",
            detail={"remaining": len(user.recovery_codes or [])},
            actor=user.username,
        )
    issue_session(response, user, request)
    await session.commit()
    return {
        "username": user.username,
        "used_recovery_code": used_recovery,
        "recovery_codes_left": len(user.recovery_codes or []),
    }


def _spend_recovery_code(user: User, given: str) -> bool:
    """Try the typed code against each stored hash, and burn the one that fits.

    Single use: the hash comes out of the list on success. Ten codes means ten
    ways back in, not one way back in ten times.
    """
    cleaned = totp.normalise_recovery(given)
    if not cleaned:
        return False
    remaining = list(user.recovery_codes or [])
    for stored in remaining:
        try:
            if bcrypt.checkpw(cleaned.encode("utf-8"), str(stored).encode("utf-8")):
                remaining.remove(stored)
                user.recovery_codes = remaining
                return True
        except ValueError:
            continue
    return False


@router.post("/logout")
async def logout(response: Response) -> dict:
    clear_session(response)
    return {"ok": True}


@router.get("/me")
async def me(user: User | None = Depends(current_user)) -> dict:
    if user is None:
        return {"authenticated": False}
    return {
        "authenticated": True,
        "username": user.username,
        "two_factor": user.two_factor,
        "recovery_codes_left": len(user.recovery_codes or []),
    }


# --------------------------------------------------------------------------
# Your own password
# --------------------------------------------------------------------------


class ChangePasswordRequest(BaseModel):
    current_password: str
    new_password: str = Field(min_length=8, max_length=72)


@router.post("/password")
async def change_password(
    body: ChangePasswordRequest,
    request: Request,
    response: Response,
    user: User = Depends(require_user),
    session: AsyncSession = Depends(get_session),
) -> dict:
    if not verify_password(body.current_password, user.password_hash):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Current password is incorrect")
    try:
        user.password_hash = hash_password(body.new_password)
    except ValueError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    # Everywhere else, including wherever the old password may have been
    # used. Then straight back in here, so changing it does not sign the
    # person doing it out of the page they are standing on.
    sign_out_everywhere(user)
    await audit.record(
        session,
        entity_type="user",
        entity_id=user.id,
        action="password_changed",
        detail={},
        actor=user.username,
    )
    await session.commit()
    issue_session(response, user, request)
    return {"ok": True}


# --------------------------------------------------------------------------
# The second factor
# --------------------------------------------------------------------------


@router.post("/2fa/start")
async def start_two_factor(
    user: User = Depends(require_user), session: AsyncSession = Depends(get_session)
) -> dict:
    """Mint a secret and show it, as a QR and as text.

    Not switched on yet. The secret is stored so the confirm step can check a
    code against it, but `totp_enabled_at` stays null until a code proves the
    phone and this server agree — enabling first would lock out anybody whose
    camera did not focus.
    """
    if user.two_factor:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "Two-factor is already on for this account. Turn it off first to re-enrol.",
        )
    secret = totp.generate_secret()
    _store_secret(user, secret)
    await session.commit()
    uri = totp.provisioning_uri(secret, account=user.username)
    return {"secret": secret, "uri": uri, "qr": totp.qr_svg(uri)}


class ConfirmRequest(BaseModel):
    code: str = Field(min_length=1, max_length=10)


@router.post("/2fa/confirm")
async def confirm_two_factor(
    body: ConfirmRequest,
    user: User = Depends(require_user),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Prove the phone agrees, then switch it on and hand over the way back in."""
    if user.two_factor:
        raise HTTPException(status.HTTP_409_CONFLICT, "Two-factor is already on.")
    secret = _secret_of(user)
    if not secret:
        raise HTTPException(status.HTTP_409_CONFLICT, "Start the setup again.")

    key = f"enrol:{user.username}"
    wait = throttle.retry_after(key)
    if wait:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "Too many attempts. Wait a little.")

    counter = totp.check(secret, body.code, after=int(user.totp_last_counter or 0))
    if counter is None:
        throttle.failed(key)
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "That code is not right. If it keeps failing, check the phone's clock —"
            " these codes are the time, and a phone a minute out shows the wrong ones.",
        )
    throttle.succeeded(key)

    user.totp_enabled_at = datetime.now(timezone.utc)
    user.totp_last_counter = counter
    codes = totp.generate_recovery_codes()
    user.recovery_codes = [
        bcrypt.hashpw(totp.normalise_recovery(code).encode("utf-8"), bcrypt.gensalt()).decode()
        for code in codes
    ]
    await audit.record(
        session,
        entity_type="user",
        entity_id=user.id,
        action="two_factor_enabled",
        detail={},
        actor=user.username,
    )
    await session.commit()
    # The only time these are ever readable. They are stored hashed, so
    # PrintFlow cannot show them again and does not pretend it can.
    return {"enabled": True, "recovery_codes": codes}


class PasswordConfirmRequest(BaseModel):
    password: str = Field(min_length=1, max_length=200)


@router.post("/2fa/disable")
async def disable_two_factor(
    body: PasswordConfirmRequest,
    user: User = Depends(require_user),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Turn it off — which needs the password, since a live session is not proof.

    A session cookie is what an attacker has if they have anything. Taking the
    second factor off an account is exactly what they would do with it, so the
    one thing they may not have is asked for.
    """
    if not verify_password(body.password, user.password_hash):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "That password is not right.")
    user.totp_secret = None
    user.totp_enabled_at = None
    user.totp_last_counter = None
    user.recovery_codes = []
    await audit.record(
        session,
        entity_type="user",
        entity_id=user.id,
        action="two_factor_disabled",
        detail={},
        actor=user.username,
    )
    await session.commit()
    return {"enabled": False}


@router.post("/2fa/recovery-codes")
async def new_recovery_codes(
    body: PasswordConfirmRequest,
    user: User = Depends(require_user),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """A fresh set, which retires the old ones.

    For the shop that printed them, used three, and would rather not wonder
    where the paper went.
    """
    if not user.two_factor:
        raise HTTPException(status.HTTP_409_CONFLICT, "Two-factor is not on for this account.")
    if not verify_password(body.password, user.password_hash):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "That password is not right.")
    codes = totp.generate_recovery_codes()
    user.recovery_codes = [
        bcrypt.hashpw(totp.normalise_recovery(code).encode("utf-8"), bcrypt.gensalt()).decode()
        for code in codes
    ]
    await audit.record(
        session,
        entity_type="user",
        entity_id=user.id,
        action="recovery_codes_replaced",
        detail={},
        actor=user.username,
    )
    await session.commit()
    return {"recovery_codes": codes}

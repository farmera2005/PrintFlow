"""The people who can sign in.

All equal, deliberately. Accounts exist so each person has their own login and
their own second factor, and so somebody leaving can be removed — not to fence
one off from another. Everybody who can sign in can do everything, including
this; a shop where everyone does everything is not served by a permission
system it has to maintain, and the audit log already answers who did what.

Which makes the two protections here the important part, because there is no
role to fall back on. Never down to zero accounts, and never the account doing
the asking.
"""

from __future__ import annotations

import re
import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..auth import hash_password, require_user, sign_out_everywhere
from ..db import get_session
from ..models import User
from ..services import audit

router = APIRouter(prefix="/api/accounts", tags=["accounts"])

# Letters, digits and the three separators people actually use. Not a security
# boundary — it is so a username is something a person can say out loud and
# type back, and so the audit log reads like names rather than paste
# accidents.
USERNAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{1,63}$")


def _row(user: User, *, you: User) -> dict:
    return {
        "id": str(user.id),
        "username": user.username,
        "two_factor": user.two_factor,
        "created_at": user.created_at,
        # So the screen can grey out the two things it must not offer for
        # this row, rather than offering them and failing.
        "is_you": user.id == you.id,
    }


async def _count(session: AsyncSession) -> int:
    return int((await session.execute(select(func.count()).select_from(User))).scalar_one())


async def _get(session: AsyncSession, account_id: uuid.UUID) -> User:
    user = await session.get(User, account_id)
    if user is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such account")
    return user


@router.get("")
async def list_accounts(
    you: User = Depends(require_user), session: AsyncSession = Depends(get_session)
) -> dict:
    rows = (
        (await session.execute(select(User).order_by(User.created_at))).scalars().all()
    )
    return {"accounts": [_row(user, you=you) for user in rows]}


class NewAccount(BaseModel):
    username: str = Field(min_length=2, max_length=64)
    # Eight is the floor everywhere else in PrintFlow; seventy-two is where
    # bcrypt stops reading, and silently ignoring the rest would be worse
    # than refusing.
    password: str = Field(min_length=8, max_length=72)


@router.post("")
async def add_account(
    body: NewAccount,
    you: User = Depends(require_user),
    session: AsyncSession = Depends(get_session),
) -> dict:
    name = body.username.strip()
    if not USERNAME.match(name):
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "A username is letters and digits, and may contain . _ or - after the first "
            "character.",
        )
    taken = (
        await session.execute(select(User).where(func.lower(User.username) == name.lower()))
    ).scalar_one_or_none()
    if taken is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, f"There is already an account called {name}.")

    try:
        user = User(username=name, password_hash=hash_password(body.password))
    except ValueError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    session.add(user)
    await session.flush()
    await audit.record(
        session,
        entity_type="user",
        entity_id=user.id,
        action="account_created",
        detail={"username": name},
        actor=you.username,
    )
    await session.commit()
    return _row(user, you=you)


class SetPassword(BaseModel):
    password: str = Field(min_length=8, max_length=72)


@router.post("/{account_id}/password")
async def set_password(
    account_id: uuid.UUID,
    body: SetPassword,
    you: User = Depends(require_user),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Give somebody a new password, because they have forgotten theirs.

    Your own goes through Settings instead, which asks for the current one.
    This one cannot: the whole point is that the person does not have it. What
    it does do is sign that account out everywhere, so a password being reset
    also ends whatever sessions were open under the old one.
    """
    user = await _get(session, account_id)
    if user.id == you.id:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "Change your own password under Your account — it asks for the current one.",
        )
    try:
        user.password_hash = hash_password(body.password)
    except ValueError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    sign_out_everywhere(user)
    await audit.record(
        session,
        entity_type="user",
        entity_id=user.id,
        action="password_reset",
        detail={"username": user.username},
        actor=you.username,
    )
    await session.commit()
    return {"ok": True, "username": user.username}


@router.post("/{account_id}/clear-2fa")
async def clear_two_factor(
    account_id: uuid.UUID,
    you: User = Depends(require_user),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Take the second factor off an account whose phone is gone.

    The lost-phone escape hatch, and openly a hole: anybody who can sign in
    can take anybody's second factor off, because everybody here is equal.
    Recovery codes are the first answer and this is the second, for the shop
    that lost the phone and the paper. It is written to the audit log under
    the name of whoever did it, which is the only control there is — so the
    screen says that out loud rather than letting somebody discover it.
    """
    user = await _get(session, account_id)
    if user.id == you.id:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "Turn your own two-factor off under Your account — it asks for your password.",
        )
    if not user.two_factor:
        return {"ok": True, "username": user.username, "two_factor": False}
    user.totp_secret = None
    user.totp_enabled_at = None
    user.totp_last_counter = None
    user.recovery_codes = []
    # That account's sessions end too: if the phone is genuinely lost, so is
    # the question of who is holding a cookie minted with it.
    sign_out_everywhere(user)
    await audit.record(
        session,
        entity_type="user",
        entity_id=user.id,
        action="two_factor_cleared",
        detail={"username": user.username},
        actor=you.username,
    )
    await session.commit()
    return {"ok": True, "username": user.username, "two_factor": False}


@router.delete("/{account_id}")
async def remove_account(
    account_id: uuid.UUID,
    you: User = Depends(require_user),
    session: AsyncSession = Depends(get_session),
) -> dict:
    user = await _get(session, account_id)
    if user.id == you.id:
        # Not a safety rule so much as a sane one: removing the account you
        # are holding ends the request that did it, and there is no reading
        # of that which is not confusing.
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "You cannot remove the account you are signed in as. Ask somebody else to.",
        )
    if await _count(session) <= 1:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            "This is the only account. Removing it would shut everybody out of PrintFlow.",
        )
    name = user.username
    await audit.record(
        session,
        entity_type="user",
        entity_id=user.id,
        action="account_removed",
        detail={"username": name},
        actor=you.username,
    )
    await session.delete(user)
    await session.commit()
    return {"removed": True, "username": name}

"""Being told when nobody is looking at the screen.

The browser does the asking — permission is its to grant and PrintFlow cannot
request it from here — so these endpoints are the two halves either side of
that: what the browser needs before it can subscribe (the public key), and
somewhere to put the subscription it comes back with.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from ..auth import require_user
from ..db import get_session
from ..models import User
from ..services import audit, notifications

router = APIRouter(prefix="/api/notifications", tags=["notifications"])


@router.get("")
async def read_notifications(
    _: User = Depends(require_user), session: AsyncSession = Depends(get_session)
) -> dict:
    """Everything the Settings panel draws, in one call.

    The public key is here rather than behind its own endpoint because the
    page needs it at the same moment it needs the switches, and it is public:
    it is in every subscription every browser makes against this server.
    """
    config = await notifications.settings(session)
    # Generating the key pair the first time anyone looks would mean a shop
    # that only opened Settings out of curiosity is holding an identity it
    # never asked for. It is made when notifications are first switched on.
    public = None
    if config["enabled"]:
        public = (await notifications.keys(session)).public
        await session.commit()
    return {
        **config,
        "public_key": public,
        "devices": await notifications.devices(session),
    }


class NotificationSettings(BaseModel):
    enabled: bool
    print_done: bool = True
    trouble: bool = True
    # Where the push service should write about abuse. Required by the spec,
    # and the shop's own address: they are the one sending.
    contact: str = Field(default="", max_length=200)


@router.put("")
async def write_notifications(
    body: NotificationSettings,
    user: User = Depends(require_user),
    session: AsyncSession = Depends(get_session),
) -> dict:
    was = await notifications.settings(session)
    config = await notifications.save_settings(session, body.model_dump())
    public = (await notifications.keys(session)).public if config["enabled"] else None
    if was != config:
        await audit.record(
            session,
            entity_type="settings",
            entity_id=None,
            action="notification_settings_changed",
            detail={"enabled": config["enabled"],
                    "print_done": config[notifications.EVENT_PRINT_DONE],
                    "trouble": config[notifications.EVENT_TROUBLE]},
            actor=user.username,
        )
    await session.commit()
    return {**config, "public_key": public, "devices": await notifications.devices(session)}


class DeviceKeys(BaseModel):
    p256dh: str = Field(min_length=1, max_length=256)
    auth: str = Field(min_length=1, max_length=256)


class Device(BaseModel):
    """A PushSubscription as the browser serialises one, passed through."""

    endpoint: str = Field(min_length=1, max_length=2000)
    keys: DeviceKeys


@router.post("/devices")
async def add_device(
    body: Device,
    request: Request,
    user: User = Depends(require_user),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Remember this browser.

    The label is worked out from the user agent here rather than sent by the
    page, because the page would be describing itself and a list of devices
    is only useful if the descriptions are consistent.
    """
    try:
        row = await notifications.subscribe(
            session,
            body.model_dump(),
            label=notifications.describe_browser(request.headers.get("user-agent", "")),
        )
    except ValueError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    await audit.record(
        session,
        entity_type="settings",
        entity_id=None,
        action="notification_device_added",
        # The endpoint identifies a device to its push service, so it is not
        # written to a log anybody browses. What it was called is enough.
        detail={"label": row.label},
        actor=user.username,
    )
    await session.commit()
    return {"subscribed": True, "label": row.label}


class DeviceRef(BaseModel):
    endpoint: str = Field(min_length=1, max_length=2000)


@router.post("/devices/remove")
async def remove_device(
    body: DeviceRef,
    user: User = Depends(require_user),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Forget a browser — the one asking, or one picked out of the list.

    A POST rather than a DELETE because the endpoint it names is two thousand
    characters of opaque id, which belongs in a body rather than in a URL that
    proxies and access logs will write down.
    """
    removed = await notifications.unsubscribe(session, body.endpoint)
    if removed:
        await audit.record(
            session,
            entity_type="settings",
            entity_id=None,
            action="notification_device_removed",
            detail={},
            actor=user.username,
        )
    await session.commit()
    return {"removed": removed}


@router.post("/test")
async def send_test(
    user: User = Depends(require_user), session: AsyncSession = Depends(get_session)
) -> dict:
    """Prove the whole path, which is the only way to know it works.

    Permission granted, a service worker running, a subscription stored, a key
    pair that the push service accepts, and a device that is actually
    listening — five things, and the first four can all look right while the
    notification never arrives.
    """
    config = await notifications.settings(session)
    if not config["enabled"]:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "Turn notifications on before sending a test."
        )
    result = await notifications.send(
        session,
        title="PrintFlow",
        body="Notifications are working. This is the only one you asked for.",
        url="/#/settings",
        tag="test",
    )
    await session.commit()
    if not result.get("sent"):
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "Nothing was sent — "
            + str(result.get("skipped") or f"{result.get('failed', 0)} device(s) refused it")
            + ".",
        )
    return result

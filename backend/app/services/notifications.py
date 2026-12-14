"""Telling somebody, when nobody is looking at the screen.

A print farm is the case where a dashboard is not enough. The shop is shut, a
nozzle clogs at nine in the evening, and the machine sits there heating an
empty plate until somebody walks past in the morning. The Printers page says
so perfectly — to nobody.

So: two things get announced, both chosen by the shop, both the kind of thing
that costs a night if it goes unseen.

* **A print finished.** The plate is done and the machine will not start the
  next one until it is cleared.
* **A machine faulted, or a print failed.** Something stopped, and the
  firmware usually knows why.

What it is *not*: a feed. Nothing here announces an order arriving, a label
printing or a sync completing, because a notification that fires forty times a
day is one people turn off, and the next thing they miss is the one that
mattered. The things that are merely worth knowing stay on the board.

Delivery is web push, which is the only way to reach a phone that is not
looking at the site — see `webpush` for the protocol. This module decides
*whether* and *what*; that one does *how*.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Any

import httpx
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models import PushSubscription
from . import webpush
from .settings_store import KEY_PUBLIC_BASE_URL, get_setting, set_setting

log = logging.getLogger("printflow")

KEY_NOTIFICATIONS = "notifications"
# The VAPID key pair, kept apart from the switches above because it is this
# server's identity to every push service and regenerating it silently breaks
# every device already subscribed. Nothing in the UI offers to change it.
KEY_PUSH_KEYS = "push_keys"
# What was already announced, so one fault is announced once. See `_seen`.
KEY_SEEN = "notifications_seen"

# The two things worth waking somebody for, and what PrintFlow calls them.
EVENT_PRINT_DONE = "print_done"
EVENT_TROUBLE = "trouble"

DEFAULTS: dict[str, Any] = {
    # Off until somebody turns it on. A browser will not grant permission
    # without being asked anyway, but a shop that has never opened this should
    # not find PrintFlow holding a key pair it did not ask for.
    "enabled": False,
    EVENT_PRINT_DONE: True,
    EVENT_TROUBLE: True,
    # Where a push service writes to about abuse. Required by the spec, and
    # the shop's own address rather than anything of ours, since they are the
    # one sending.
    "contact": "",
}

# The last resort when the shop has given no contact and this instance has no
# public address either. A push service requires `sub` to be a mailto: or an
# https: it could reach the sender at; `.invalid` is reserved by RFC 2606 for
# exactly this, so it is syntactically a contact and visibly not one, which
# beats inventing an address that might reach a stranger.
FALLBACK_CONTACT = "mailto:printflow@shop.invalid"


async def settings(session: AsyncSession) -> dict[str, Any]:
    stored = await get_setting(session, KEY_NOTIFICATIONS)
    if not isinstance(stored, dict):
        return dict(DEFAULTS)
    return {**DEFAULTS, **{k: v for k, v in stored.items() if k in DEFAULTS}}


async def save_settings(session: AsyncSession, values: dict[str, Any]) -> dict[str, Any]:
    merged = {**await settings(session), **{k: v for k, v in values.items() if k in DEFAULTS}}
    merged["enabled"] = bool(merged["enabled"])
    merged[EVENT_PRINT_DONE] = bool(merged[EVENT_PRINT_DONE])
    merged[EVENT_TROUBLE] = bool(merged[EVENT_TROUBLE])
    merged["contact"] = str(merged["contact"] or "").strip()[:200]
    await set_setting(session, KEY_NOTIFICATIONS, merged)
    return merged


async def keys(session: AsyncSession) -> webpush.Keys:
    """This server's VAPID pair, made once and then never again.

    Made on first use rather than at install: a shop that never turns
    notifications on never generates one, and the key that does get made is
    the one every subscription is then bound to.
    """
    stored = await get_setting(session, KEY_PUSH_KEYS)
    if isinstance(stored, dict) and stored.get("private") and stored.get("public"):
        return webpush.Keys(private=str(stored["private"]), public=str(stored["public"]))
    fresh = webpush.generate_keys()
    await set_setting(session, KEY_PUSH_KEYS, {"private": fresh.private, "public": fresh.public})
    return fresh


async def contact_for(session: AsyncSession) -> str:
    """Who the push service should complain to about this sender.

    The shop's own address where they have given one, their instance's public
    address where they have not — both reach the person actually sending, and
    neither is anything of ours.
    """
    where = str((await settings(session)).get("contact") or "").strip()
    if where.startswith(("mailto:", "https://")):
        return where
    if "@" in where and " " not in where:
        return f"mailto:{where}"
    public = str(await get_setting(session, KEY_PUBLIC_BASE_URL) or "").strip()
    if public.startswith("https://"):
        return public.rstrip("/")
    return FALLBACK_CONTACT


# --------------------------------------------------------------------------
# The devices
# --------------------------------------------------------------------------


async def subscribe(
    session: AsyncSession, raw: dict[str, Any], *, label: str | None = None
) -> PushSubscription:
    """Remember a browser, or update the row it already had.

    Updating rather than inserting matters more than it looks: a second tab, a
    reload during the permission prompt, or a service worker re-registering
    all produce the same endpoint again, and a shop with four rows for one
    phone gets four notifications for one fault.
    """
    found = webpush.Subscription.from_payload(raw)
    if not found.valid():
        raise ValueError(
            "That is not a usable push subscription — the browser sent no endpoint "
            "or a key PrintFlow could not read."
        )
    existing = (
        await session.execute(
            select(PushSubscription).where(PushSubscription.endpoint == found.endpoint)
        )
    ).scalar_one_or_none()
    if existing is None:
        existing = PushSubscription(endpoint=found.endpoint)
        session.add(existing)
    existing.p256dh = found.p256dh
    existing.auth = found.auth
    if label:
        existing.label = label[:200]
    # A device coming back is a device that works. Whatever went wrong before
    # it re-subscribed is history, and leaving a stale error on the row would
    # have Settings reporting a fault on a phone that is plainly fine.
    existing.failures = 0
    existing.last_error = None
    await session.flush()
    return existing


async def unsubscribe(session: AsyncSession, endpoint: str) -> bool:
    result = await session.execute(
        delete(PushSubscription).where(PushSubscription.endpoint == endpoint.strip())
    )
    return bool(result.rowcount)


async def devices(session: AsyncSession) -> list[dict[str, Any]]:
    """The devices signed up, for the Settings list.

    Without their keys. They are not secrets of PrintFlow's — they are useless
    to anyone without the private key that never leaves the device — but there
    is no reason for them to travel, and the endpoint is enough to identify a
    row for removal.
    """
    rows = (
        (await session.execute(select(PushSubscription).order_by(PushSubscription.created_at)))
        .scalars()
        .all()
    )
    return [
        {
            "endpoint": row.endpoint,
            "label": row.label or "A browser",
            "created_at": row.created_at,
            "last_sent_at": row.last_sent_at,
            "last_error": row.last_error,
            "failures": row.failures,
        }
        for row in rows
    ]


def describe_browser(user_agent: str) -> str:
    """"Safari on iPhone", off the user agent, for a list a person can prune.

    Crude on purpose. The only job is to tell one row from another in a list
    of two or three, and a wrong guess costs nothing — the endpoint is what
    identifies the device, this is only what it is called.
    """
    agent = user_agent or ""
    browser = next(
        (
            name
            for marker, name in (
                ("Edg/", "Edge"),
                ("OPR/", "Opera"),
                ("Firefox", "Firefox"),
                ("Chrome", "Chrome"),
                ("Safari", "Safari"),
            )
            if marker in agent
        ),
        "A browser",
    )
    system = next(
        (
            name
            for marker, name in (
                ("iPhone", "iPhone"),
                ("iPad", "iPad"),
                ("Android", "Android"),
                ("Macintosh", "a Mac"),
                ("Windows", "Windows"),
                ("Linux", "Linux"),
            )
            if marker in agent
        ),
        None,
    )
    return f"{browser} on {system}" if system else browser


# --------------------------------------------------------------------------
# Sending
# --------------------------------------------------------------------------


async def send(
    session: AsyncSession,
    *,
    title: str,
    body: str,
    url: str = "/#/printers",
    tag: str | None = None,
    event: str | None = None,
) -> dict[str, Any]:
    """Say one thing to every device signed up.

    Returns what happened rather than raising. This is called from a poll that
    has real work to finish — advancing print jobs, booking stock — and a push
    service having a bad afternoon must not take that down with it.
    """
    config = await settings(session)
    if not config["enabled"]:
        return {"sent": 0, "skipped": "notifications are off"}
    if event and not config.get(event, True):
        return {"sent": 0, "skipped": f"{event} notifications are off"}

    rows = (await session.execute(select(PushSubscription))).scalars().all()
    if not rows:
        return {"sent": 0, "skipped": "no devices"}

    pair = await keys(session)
    subject = await contact_for(session)
    payload = json.dumps(
        {"title": title, "body": body, "url": url, "tag": tag or event or "printflow"},
        separators=(",", ":"),
    ).encode()

    sent, gone, failed = 0, [], 0
    now = datetime.now(timezone.utc)
    # One client for the whole fan-out. A shop has a handful of devices and
    # they are usually at two or three push services, so the connection reuse
    # is worth having and the timeout is per request either way.
    async with httpx.AsyncClient(timeout=httpx.Timeout(10.0)) as client:
        for row in rows:
            try:
                endpoint, headers, encrypted = webpush.request_for(
                    pair,
                    webpush.Subscription(row.endpoint, row.p256dh, row.auth),
                    payload,
                    subject=subject,
                )
                response = await client.post(endpoint, headers=headers, content=encrypted)
            except Exception as exc:  # noqa: BLE001 - one bad device must not stop the rest
                row.failures += 1
                row.last_error = str(exc)[:500]
                failed += 1
                continue
            if response.status_code in webpush.GONE:
                # The browser is never coming back for this one: site data
                # cleared, permission revoked, app removed. Keeping it would
                # mean failing against it forever.
                gone.append(row.endpoint)
            elif response.is_success:
                row.failures = 0
                row.last_error = None
                row.last_sent_at = now
                sent += 1
            else:
                row.failures += 1
                row.last_error = f"{response.status_code} from the push service"[:500]
                failed += 1

    for endpoint in gone:
        await session.execute(
            delete(PushSubscription).where(PushSubscription.endpoint == endpoint)
        )
    await session.flush()
    if failed or gone:
        log.info(
            "push: %s sent, %s failed, %s subscriptions had gone away", sent, failed, len(gone)
        )
    return {"sent": sent, "failed": failed, "gone": len(gone)}


# --------------------------------------------------------------------------
# What was already said
# --------------------------------------------------------------------------
#
# A fault is a *state*, not an occurrence: a machine with a clogged nozzle
# reports the same fault on every poll until somebody clears it. Announcing
# what the poll found would be a notification every two minutes all night,
# which is worse than silence — the phone gets muted and the next one is
# missed too.
#
# So what has already been announced is remembered, and a fault is announced
# when it appears and not again until it has gone away and come back. Kept as
# an app setting rather than a table: it is one small object, it is rewritten
# whole every poll, and it is *allowed* to be lost — the worst a fresh start
# costs is one repeated notification about a fault that is still there, which
# is the right way round for a thing that errs.


async def _seen(session: AsyncSession) -> dict[str, list[str]]:
    stored = await get_setting(session, KEY_SEEN)
    if not isinstance(stored, dict):
        return {}
    return {
        str(k): [str(code) for code in v]
        for k, v in stored.items()
        if isinstance(v, list)
    }


async def _remember(session: AsyncSession, state: dict[str, list[str]]) -> None:
    await set_setting(session, KEY_SEEN, state)


async def check_machines(session: AsyncSession, printers: list[dict[str, Any]]) -> dict[str, Any]:
    """Announce faults that are new since the last look.

    Takes the farm rather than reading it, so the poll that already has the
    machines in hand does not fetch them twice, and so a test can hand it a
    shape without a Bambuddy.
    """
    config = await settings(session)
    before = await _seen(session)
    after: dict[str, list[str]] = {}
    fresh: list[tuple[str, dict[str, Any]]] = []

    for printer in printers:
        key = str(printer.get("id"))
        if key == "None":
            continue
        faults = [f for f in (printer.get("faults") or []) if isinstance(f, dict)]
        codes = [str(f.get("full_code") or f.get("code") or "") for f in faults]
        after[key] = [code for code in codes if code]
        known = set(before.get(key, []))
        for fault, code in zip(faults, codes):
            if code and code not in known:
                fresh.append((str(printer.get("name") or f"Printer {key}"), fault))

    await _remember(session, after)
    if not fresh or not config["enabled"] or not config[EVENT_TROUBLE]:
        return {"new": len(fresh), "sent": 0}

    # One notification per machine even where it raised three faults at once,
    # because three buzzes about one printer is three times the interruption
    # and none of the extra information.
    by_machine: dict[str, list[dict[str, Any]]] = {}
    for name, fault in fresh:
        by_machine.setdefault(name, []).append(fault)

    sent = 0
    for name, faults in by_machine.items():
        worst = min(faults, key=lambda f: _rank(f.get("level")))
        body = str(worst.get("description") or f"Code {worst.get('code') or 'unknown'}")
        if len(faults) > 1:
            body += f" (and {len(faults) - 1} more)"
        result = await send(
            session,
            title=name,
            body=body,
            url="/#/printers",
            # One notification per machine replaces the last, so a printer
            # that faults twice does not leave two stale cards on a lock
            # screen saying different things about the same machine.
            tag=f"fault:{name}",
            event=EVENT_TROUBLE,
        )
        sent += int(result.get("sent") or 0)
    return {"new": len(fresh), "sent": sent}


def _rank(level: Any) -> int:
    return {"error": 0, "warning": 1, "notice": 2}.get(str(level), 1)


async def announce_prints(
    session: AsyncSession, finished: list[dict[str, Any]], failed: list[dict[str, Any]]
) -> dict[str, Any]:
    """What the reconcile just saw happen to PrintFlow's own plates.

    Finished and failed are two different notifications with two different
    urgencies, so they are two calls rather than one summary — and a batch of
    each is one notification apiece, because five plates coming off five
    machines in the same two-minute poll is one trip to the shop.
    """
    sent = 0
    if finished:
        sent += int(
            (
                await send(
                    session,
                    title="Print finished",
                    body=_plates(finished, "is ready to come off"),
                    url="/#/printers",
                    tag="print-done",
                    event=EVENT_PRINT_DONE,
                )
            ).get("sent")
            or 0
        )
    if failed:
        sent += int(
            (
                await send(
                    session,
                    title="Print failed",
                    body=_plates(failed, "did not finish"),
                    url="/#/printers",
                    tag="print-failed",
                    event=EVENT_TROUBLE,
                )
            ).get("sent")
            or 0
        )
    return {"sent": sent}


def _plates(plates: list[dict[str, Any]], ending: str) -> str:
    """"Small knob on Workshop H2D is ready to come off."

    Named rather than counted wherever there is one, because "1 plate
    finished" sends somebody to look up which.
    """
    if len(plates) == 1:
        plate = plates[0]
        what = plate.get("name") or "A plate"
        where = plate.get("printer")
        return f"{what} on {where} {ending}." if where else f"{what} {ending}."
    names = [str(p.get("name") or "a plate") for p in plates[:3]]
    rest = len(plates) - len(names)
    listed = ", ".join(names) + (f" and {rest} more" if rest > 0 else "")
    return f"{len(plates)} plates {ending}: {listed}."

"""Being told, once, about the things worth being told about.

Two failure modes run through all of this and they pull in opposite
directions. Say too little and the shop finds a cold machine in the morning —
the thing notifications exist to prevent. Say too much and the phone gets
muted, which produces the same cold machine by a longer route.

The second is the one the code has to work at, because a fault is a *state*
rather than an event: a clogged nozzle reports itself on every poll until
somebody clears it, and a poll that announces what it found would buzz every
two minutes all night. So most of what is tested here is silence — the second
poll, the unchanged fault, the switch that is off, the plate somebody
cancelled themselves.
"""

from __future__ import annotations

import json

import httpx
import pytest
import respx
from sqlalchemy import select

from app.models import PushSubscription
from app.services import intake, notifications, printing, webpush
from app.services.settings_store import KEY_PUBLIC_BASE_URL, set_setting

from test_intake_pipeline import fake_bambuddy, fake_qbo, seed_catalog  # noqa: F401
from test_webpush import Browser

pytestmark = pytest.mark.asyncio

PUSH = "https://push.example.invalid/f/"


def machine(printer_id: int, name: str, *codes: str, level: str = "error") -> dict:
    return {
        "id": printer_id,
        "name": name,
        "faults": [
            {
                "code": code,
                "full_code": code,
                "level": level,
                "severity": 1,
                "description": f"Something is wrong: {code}.",
                "actions": [],
                "job_id": None,
            }
            for code in codes
        ],
    }


async def _on(db, **switches) -> None:
    await notifications.save_settings(db, {"enabled": True, **switches})
    await db.flush()


async def _device(db, *, endpoint: str = PUSH + "one") -> Browser:
    browser = Browser()
    await notifications.subscribe(
        db,
        {"endpoint": endpoint, "keys": {"p256dh": browser.p256dh, "auth": browser.auth_b64}},
        label="Chrome on Windows",
    )
    await db.flush()
    return browser


class TestTheSwitches:
    async def test_off_until_somebody_turns_it_on(self, db):
        """A shop that has never opened this is not holding a key pair, and
        is certainly not sending anything."""
        assert (await notifications.settings(db))["enabled"] is False

    async def test_what_is_saved_comes_back(self, db):
        saved = await notifications.save_settings(
            db, {"enabled": True, "print_done": False, "contact": "shop@example.invalid"}
        )
        assert saved["enabled"] is True
        assert saved[notifications.EVENT_PRINT_DONE] is False
        assert (await notifications.settings(db))["contact"] == "shop@example.invalid"

    async def test_nothing_else_can_be_written_through_it(self, db):
        """The settings blob is not a bucket somebody can post anything into."""
        saved = await notifications.save_settings(db, {"enabled": True, "sneaky": "value"})
        assert "sneaky" not in saved

    async def test_the_key_pair_is_made_once_and_then_kept(self, db):
        """Every subscription a browser makes is bound to it, so a second one
        would silently orphan every device already signed up."""
        first = await notifications.keys(db)
        await db.flush()
        assert (await notifications.keys(db)).private == first.private


class TestWhoToContact:
    async def test_a_plain_address_is_made_into_a_mailto(self, db):
        await notifications.save_settings(db, {"enabled": True, "contact": "shop@example.invalid"})
        assert await notifications.contact_for(db) == "mailto:shop@example.invalid"

    async def test_one_already_written_properly_is_left_alone(self, db):
        await notifications.save_settings(
            db, {"enabled": True, "contact": "mailto:shop@example.invalid"}
        )
        assert await notifications.contact_for(db) == "mailto:shop@example.invalid"

    async def test_otherwise_this_instance_speaks_for_itself(self, db):
        await set_setting(db, KEY_PUBLIC_BASE_URL, "https://printflow.example.invalid/")
        assert await notifications.contact_for(db) == "https://printflow.example.invalid"

    async def test_and_failing_that_something_visibly_not_a_person(self, db):
        """Rather than inventing an address that might reach a stranger."""
        assert (await notifications.contact_for(db)).endswith(".invalid")


class TestRememberingADevice:
    async def test_a_browser_is_stored_with_what_it_is(self, db):
        await _device(db)
        [device] = await notifications.devices(db)
        assert device["label"] == "Chrome on Windows"
        assert device["last_sent_at"] is None

    async def test_signing_up_twice_is_one_device(self, db):
        """Two tabs, or a reload during the permission prompt. Four rows for
        one phone is four buzzes for one fault."""
        await _device(db)
        await _device(db)
        assert len(await notifications.devices(db)) == 1

    async def test_coming_back_clears_what_went_wrong_before(self, db):
        row = await _device(db)
        stored = (await db.execute(select(PushSubscription))).scalar_one()
        stored.failures, stored.last_error = 3, "500 from the push service"
        await db.flush()

        await _device(db)
        [device] = await notifications.devices(db)
        assert (device["failures"], device["last_error"]) == (0, None)
        assert row is not None

    async def test_a_subscription_that_could_never_work_is_refused_now(self, db):
        """Rather than at two in the morning, inside a background job."""
        with pytest.raises(ValueError):
            await notifications.subscribe(
                db, {"endpoint": "https://push.example.invalid/x", "keys": {"p256dh": "no", "auth": "no"}}
            )

    async def test_the_keys_never_come_back_out(self, db):
        await _device(db)
        [device] = await notifications.devices(db)
        assert "p256dh" not in device and "auth" not in device

    async def test_forgetting_one(self, db):
        await _device(db)
        assert await notifications.unsubscribe(db, PUSH + "one") is True
        assert await notifications.devices(db) == []

    @pytest.mark.parametrize(
        "agent,expected",
        [
            ("Mozilla/5.0 (iPhone; CPU iPhone OS 17_0) Version/17.0 Mobile Safari/604.1",
             "Safari on iPhone"),
            ("Mozilla/5.0 (Windows NT 10.0; Win64) Chrome/131.0 Safari/537.36", "Chrome on Windows"),
            ("Mozilla/5.0 (X11; Linux x86_64) Firefox/133.0", "Firefox on Linux"),
            ("Mozilla/5.0 (Linux; Android 14) Chrome/131.0 Mobile Safari/537.36", "Chrome on Android"),
            ("something nobody has ever sent", "A browser"),
        ],
    )
    def test_what_a_device_gets_called(self, agent, expected):
        assert notifications.describe_browser(agent) == expected


class TestSending:
    @respx.mock
    async def test_it_reaches_the_device_encrypted(self, db):
        await _on(db)
        browser = await _device(db)
        route = respx.post(PUSH + "one").mock(return_value=httpx.Response(201))

        result = await notifications.send(db, title="Workshop H2D", body="Nozzle clogged")

        assert result["sent"] == 1
        request = route.calls.last.request
        assert request.headers["content-encoding"] == "aes128gcm"
        assert request.headers["authorization"].startswith("vapid t=")
        # And the device can actually read it, which is the only part that matters.
        assert json.loads(browser.read(request.content)) == {
            "title": "Workshop H2D",
            "body": "Nozzle clogged",
            "url": "/#/printers",
            "tag": "printflow",
        }

    @respx.mock
    async def test_nothing_is_sent_while_it_is_switched_off(self, db):
        await _device(db)
        route = respx.post(PUSH + "one").mock(return_value=httpx.Response(201))

        assert (await notifications.send(db, title="x", body="y"))["sent"] == 0
        assert not route.called

    @respx.mock
    async def test_an_event_the_shop_turned_off_is_not_sent(self, db):
        await _on(db, print_done=False)
        await _device(db)
        route = respx.post(PUSH + "one").mock(return_value=httpx.Response(201))

        result = await notifications.send(
            db, title="x", body="y", event=notifications.EVENT_PRINT_DONE
        )
        assert result["sent"] == 0 and not route.called

    @respx.mock
    async def test_a_subscription_the_push_service_says_is_finished_is_dropped(self, db):
        """410 means the browser is never coming back for it. Keeping it would
        mean failing against it forever."""
        await _on(db)
        await _device(db)
        respx.post(PUSH + "one").mock(return_value=httpx.Response(410))

        result = await notifications.send(db, title="x", body="y")

        assert (result["sent"], result["gone"]) == (0, 1)
        assert await notifications.devices(db) == []

    @respx.mock
    async def test_a_push_service_having_a_bad_afternoon_keeps_its_devices(self, db):
        """A 500 is not a phone that has gone away, and a shop whose devices
        unsubscribed themselves during an outage would find out the next time
        a printer caught fire."""
        await _on(db)
        await _device(db)
        respx.post(PUSH + "one").mock(return_value=httpx.Response(503))

        result = await notifications.send(db, title="x", body="y")

        assert (result["sent"], result["failed"]) == (0, 1)
        [device] = await notifications.devices(db)
        assert device["failures"] == 1

    @respx.mock
    async def test_one_bad_device_does_not_stop_the_others(self, db):
        await _on(db)
        await _device(db, endpoint=PUSH + "one")
        await _device(db, endpoint=PUSH + "two")
        respx.post(PUSH + "one").mock(side_effect=httpx.ConnectError("no route"))
        respx.post(PUSH + "two").mock(return_value=httpx.Response(201))

        result = await notifications.send(db, title="x", body="y")
        assert (result["sent"], result["failed"]) == (1, 1)

    @respx.mock
    async def test_with_no_devices_there_is_nothing_to_do(self, db):
        await _on(db)
        assert (await notifications.send(db, title="x", body="y"))["sent"] == 0


class TestAFaultIsAnnouncedOnce:
    @respx.mock
    async def test_a_new_fault_is_announced(self, db):
        await _on(db)
        await _device(db)
        route = respx.post(PUSH + "one").mock(return_value=httpx.Response(201))

        result = await notifications.check_machines(db, [machine(1, "Workshop H2D", "0C00_0300")])

        assert (result["new"], result["sent"]) == (1, 1)
        assert route.call_count == 1

    @respx.mock
    async def test_and_not_again_on_the_next_poll(self, db):
        """The whole point. A clogged nozzle reports itself every two minutes
        until somebody clears it; announcing the poll's findings would buzz
        all night and teach the shop to mute the phone."""
        await _on(db)
        await _device(db)
        route = respx.post(PUSH + "one").mock(return_value=httpx.Response(201))
        farm = [machine(1, "Workshop H2D", "0C00_0300")]

        await notifications.check_machines(db, farm)
        second = await notifications.check_machines(db, farm)
        third = await notifications.check_machines(db, farm)

        assert (second["new"], third["new"]) == (0, 0)
        assert route.call_count == 1

    @respx.mock
    async def test_a_fault_that_clears_and_returns_is_announced_again(self, db):
        """It is a new thing to walk over for, even under the same code."""
        await _on(db)
        await _device(db)
        route = respx.post(PUSH + "one").mock(return_value=httpx.Response(201))

        await notifications.check_machines(db, [machine(1, "H2D", "0C00_0300")])
        await notifications.check_machines(db, [machine(1, "H2D")])
        await notifications.check_machines(db, [machine(1, "H2D", "0C00_0300")])

        assert route.call_count == 2

    @respx.mock
    async def test_a_second_fault_on_a_machine_already_faulted_is_announced(self, db):
        await _on(db)
        await _device(db)
        route = respx.post(PUSH + "one").mock(return_value=httpx.Response(201))

        await notifications.check_machines(db, [machine(1, "H2D", "AAAA")])
        await notifications.check_machines(db, [machine(1, "H2D", "AAAA", "BBBB")])

        assert route.call_count == 2

    @respx.mock
    async def test_three_faults_at_once_is_one_notification(self, db):
        """Three buzzes about one printer is three times the interruption and
        none of the extra information."""
        await _on(db)
        await _device(db)
        route = respx.post(PUSH + "one").mock(return_value=httpx.Response(201))
        browser = await _device(db)

        await notifications.check_machines(db, [machine(1, "H2D", "AAAA", "BBBB", "CCCC")])

        assert route.call_count == 1
        body = json.loads(browser.read(route.calls.last.request.content))["body"]
        assert "and 2 more" in body

    @respx.mock
    async def test_two_machines_are_two_notifications(self, db):
        await _on(db)
        await _device(db)
        route = respx.post(PUSH + "one").mock(return_value=httpx.Response(201))

        await notifications.check_machines(
            db, [machine(1, "H2D", "AAAA"), machine(2, "P1S", "BBBB")]
        )
        assert route.call_count == 2

    @respx.mock
    async def test_the_machine_is_the_title(self, db):
        """So the lock screen says which one to walk to without being opened."""
        await _on(db)
        browser = await _device(db)
        route = respx.post(PUSH + "one").mock(return_value=httpx.Response(201))

        await notifications.check_machines(db, [machine(1, "Workshop H2D", "0C00_0300")])

        said = json.loads(browser.read(route.calls.last.request.content))
        assert said["title"] == "Workshop H2D"
        assert said["url"] == "/#/printers"

    @respx.mock
    async def test_what_was_seen_is_still_recorded_while_switched_off(self, db):
        """Otherwise turning notifications on would announce every fault that
        was already standing, which is a shop being shouted at for history."""
        await _device(db)
        route = respx.post(PUSH + "one").mock(return_value=httpx.Response(201))

        await notifications.check_machines(db, [machine(1, "H2D", "AAAA")])
        await _on(db)
        result = await notifications.check_machines(db, [machine(1, "H2D", "AAAA")])

        assert result["new"] == 0
        assert not route.called

    @respx.mock
    async def test_a_healthy_farm_says_nothing(self, db):
        await _on(db)
        await _device(db)
        route = respx.post(PUSH + "one").mock(return_value=httpx.Response(201))

        assert (await notifications.check_machines(db, [machine(1, "H2D")]))["new"] == 0
        assert not route.called


class TestAnnouncingPlates:
    @respx.mock
    async def test_one_finished_plate_is_named(self, db):
        """"1 plate finished" sends somebody to look up which one."""
        await _on(db)
        browser = await _device(db)
        route = respx.post(PUSH + "one").mock(return_value=httpx.Response(201))

        await notifications.announce_prints(
            db, [{"name": "Small knob", "printer": "Workshop H2D"}], []
        )

        said = json.loads(browser.read(route.calls.last.request.content))
        assert said["title"] == "Print finished"
        assert said["body"] == "Small knob on Workshop H2D is ready to come off."

    @respx.mock
    async def test_a_plate_whose_machine_is_unknown_still_gets_announced(self, db):
        await _on(db)
        browser = await _device(db)
        route = respx.post(PUSH + "one").mock(return_value=httpx.Response(201))

        await notifications.announce_prints(db, [{"name": "Small knob", "printer": None}], [])
        assert "Small knob is ready" in json.loads(browser.read(route.calls.last.request.content))["body"]

    @respx.mock
    async def test_a_batch_is_one_notification(self, db):
        """Five plates off five machines in one two-minute poll is one trip."""
        await _on(db)
        browser = await _device(db)
        route = respx.post(PUSH + "one").mock(return_value=httpx.Response(201))

        await notifications.announce_prints(
            db, [{"name": f"Plate {n}"} for n in range(5)], []
        )

        assert route.call_count == 1
        assert "5 plates" in json.loads(browser.read(route.calls.last.request.content))["body"]

    @respx.mock
    async def test_finished_and_failed_are_two_different_messages(self, db):
        await _on(db)
        await _device(db)
        route = respx.post(PUSH + "one").mock(return_value=httpx.Response(201))

        await notifications.announce_prints(db, [{"name": "A"}], [{"name": "B"}])
        assert route.call_count == 2

    @respx.mock
    async def test_a_failure_still_arrives_with_finished_prints_switched_off(self, db):
        """They are different switches because they are different questions:
        one is "come and fetch it", the other is "something is wrong"."""
        await _on(db, print_done=False, trouble=True)
        browser = await _device(db)
        route = respx.post(PUSH + "one").mock(return_value=httpx.Response(201))

        await notifications.announce_prints(db, [{"name": "A"}], [{"name": "B"}])

        assert route.call_count == 1
        assert json.loads(browser.read(route.calls.last.request.content))["title"] == "Print failed"

    @respx.mock
    async def test_nothing_happened_nothing_is_said(self, db):
        await _on(db)
        await _device(db)
        route = respx.post(PUSH + "one").mock(return_value=httpx.Response(201))

        assert (await notifications.announce_prints(db, [], []))["sent"] == 0
        assert not route.called


class TestOverTheWire:
    async def test_signing_in_is_required(self, client):
        assert (await client.get("/api/notifications")).status_code == 401
        assert (await client.post("/api/notifications/test")).status_code == 401

    async def test_the_panel_reads_its_state(self, signed_in):
        body = (await signed_in.get("/api/notifications")).json()
        assert body["enabled"] is False
        # No key pair until somebody turns it on.
        assert body["public_key"] is None
        assert body["devices"] == []

    async def test_turning_it_on_mints_the_key_the_browser_needs(self, signed_in):
        body = (
            await signed_in.put(
                "/api/notifications",
                json={"enabled": True, "print_done": True, "trouble": True, "contact": ""},
            )
        ).json()
        assert body["enabled"] is True
        assert body["public_key"]
        # It is a P-256 point, which is what the Push API will insist on.
        assert len(webpush.unb64(body["public_key"])) == 65

    async def test_a_browser_can_sign_itself_up(self, signed_in):
        browser = Browser()
        response = await signed_in.post(
            "/api/notifications/devices",
            json={
                "endpoint": PUSH + "wire",
                "keys": {"p256dh": browser.p256dh, "auth": browser.auth_b64},
            },
        )
        assert response.status_code == 200
        assert (await signed_in.get("/api/notifications")).json()["devices"][0]["endpoint"] == (
            PUSH + "wire"
        )

    async def test_a_browser_that_sends_nonsense_is_told_so(self, signed_in):
        response = await signed_in.post(
            "/api/notifications/devices",
            json={"endpoint": PUSH + "x", "keys": {"p256dh": "zzzz", "auth": "zzzz"}},
        )
        assert response.status_code == 400

    async def test_a_device_can_be_forgotten(self, signed_in):
        browser = Browser()
        await signed_in.post(
            "/api/notifications/devices",
            json={"endpoint": PUSH + "bye", "keys": {"p256dh": browser.p256dh, "auth": browser.auth_b64}},
        )
        removed = await signed_in.post(
            "/api/notifications/devices/remove", json={"endpoint": PUSH + "bye"}
        )
        assert removed.json() == {"removed": True}

    async def test_a_test_before_turning_it_on_explains_itself(self, signed_in):
        response = await signed_in.post("/api/notifications/test")
        assert response.status_code == 409
        assert "Turn notifications on" in response.json()["detail"]

    @respx.mock
    async def test_a_test_with_no_devices_says_that_rather_than_claiming_success(self, signed_in):
        await signed_in.put(
            "/api/notifications",
            json={"enabled": True, "print_done": True, "trouble": True, "contact": ""},
        )
        response = await signed_in.post("/api/notifications/test")
        assert response.status_code == 409
        assert "no devices" in response.json()["detail"]


class TestWhatTheReconcileSawHappen:
    """The poll that advances plates is the only moment either event is known.

    A later pass could find the finished plates easily enough, but not which
    of them finished *just now* — and "your print is ready" an hour late, or
    again every two minutes, is the thing this whole feature is trying not to
    be. So the reconcile reports what it changed, and whoever is sending the
    notifications reads that.
    """

    async def test_a_finished_plate_comes_back_named(self, db, fake_qbo, fake_bambuddy):
        await seed_catalog(db)
        await intake.ingest_receipt(
            db,
            {
                "receipt_id": 801,
                "transactions": [{"transaction_id": 1, "sku": "PART-Y", "quantity": 1}],
            },
        )
        await db.commit()
        await printing.dispatch_pending(db)
        await db.commit()

        for item in fake_bambuddy.queue:
            item["status"] = "finished"
        stats = await printing.reconcile(db)
        await db.commit()

        assert stats["done"] == len(stats["finished"])
        # The product's name, because that is what the shop calls the thing —
        # not the file, which is what the slicer called it.
        assert stats["finished"][0]["name"] == "Printed part Y"
        assert stats["failed_plates"] == []

    async def test_a_failed_plate_comes_back_separately(self, db, fake_qbo, fake_bambuddy):
        await seed_catalog(db)
        await intake.ingest_receipt(
            db,
            {
                "receipt_id": 802,
                "transactions": [{"transaction_id": 1, "sku": "PART-Y", "quantity": 2}],
            },
        )
        await db.commit()
        await printing.dispatch_pending(db)
        await db.commit()

        fake_bambuddy.queue[0]["status"] = "finished"
        fake_bambuddy.queue[1]["status"] = "failed"
        stats = await printing.reconcile(db)
        await db.commit()

        assert len(stats["finished"]) == 1
        assert len(stats["failed_plates"]) == 1

    async def test_cancelling_a_plate_yourself_is_not_announced(
        self, db, fake_qbo, fake_bambuddy
    ):
        """Somebody pressed the button. Telling them what they just did is how
        people learn to ignore the rest."""
        await seed_catalog(db)
        await intake.ingest_receipt(
            db,
            {
                "receipt_id": 803,
                "transactions": [{"transaction_id": 1, "sku": "PART-Y", "quantity": 1}],
            },
        )
        await db.commit()
        await printing.dispatch_pending(db)
        await db.commit()

        fake_bambuddy.queue[0]["status"] = "cancelled"
        stats = await printing.reconcile(db)
        await db.commit()

        assert stats["failed"] == 1  # it still counts as not-finished work
        assert stats["failed_plates"] == []  # …and still says nothing

    async def test_a_quiet_poll_reports_nothing_to_say(self, db, fake_qbo, fake_bambuddy):
        await seed_catalog(db)
        await intake.ingest_receipt(
            db,
            {
                "receipt_id": 804,
                "transactions": [{"transaction_id": 1, "sku": "PART-Y", "quantity": 1}],
            },
        )
        await db.commit()
        await printing.dispatch_pending(db)
        await db.commit()

        stats = await printing.reconcile(db)
        assert (stats["finished"], stats["failed_plates"]) == ([], [])


class TestThePollSaysSoOutLoud:
    """The glue, which is the part that silently does nothing when it breaks.

    `check_machines` and `announce_prints` can both be perfect while the poll
    never calls either, and every test above would still pass. So this drives
    the scheduler's own hook.
    """

    @pytest.fixture
    def farm(self, monkeypatch):
        """A Bambuddy whose machines this test decides."""
        state: dict = {"printers": []}

        async def client_for(_session):
            return object()

        async def read_farm(_session, _client, **_kw):
            return {"printers": list(state["printers"]), "detailed": True, "detail_error": None}

        monkeypatch.setattr("app.scheduler.bambuddy_api.client_for", client_for)
        monkeypatch.setattr("app.scheduler.bambuddy_api.read_farm", read_farm)
        return state

    @respx.mock
    async def test_a_fault_found_by_the_poll_is_sent(self, db, farm):
        from app import scheduler

        await _on(db)
        await _device(db)
        route = respx.post(PUSH + "one").mock(return_value=httpx.Response(201))
        farm["printers"] = [machine(1, "Workshop H2D", "0C00_0300")]

        told = await scheduler._announce(db, {"finished": [], "failed_plates": []})

        assert told == 1 and route.call_count == 1

    @respx.mock
    async def test_a_finished_plate_gets_its_machine_s_name_from_the_farm(self, db, farm):
        """The reconcile knows a Bambuddy printer id; only the farm knows it is
        called Workshop H2D, and that is what a person reads on a phone."""
        from app import scheduler

        await _on(db)
        browser = await _device(db)
        route = respx.post(PUSH + "one").mock(return_value=httpx.Response(201))
        farm["printers"] = [machine(1, "Workshop H2D")]

        await scheduler._announce(
            db, {"finished": [{"name": "Small knob", "printer_id": 1}], "failed_plates": []}
        )

        body = json.loads(browser.read(route.calls.last.request.content))["body"]
        assert body == "Small knob on Workshop H2D is ready to come off."

    @respx.mock
    async def test_with_notifications_off_the_farm_is_not_even_read(self, db, farm, monkeypatch):
        """Reading it costs a call per printer on every poll. A shop that has
        not turned this on pays nothing for it."""
        from app import scheduler

        asked = []

        async def read_farm(_session, _client, **_kw):
            asked.append(1)
            return {"printers": [], "detailed": True, "detail_error": None}

        monkeypatch.setattr("app.scheduler.bambuddy_api.read_farm", read_farm)

        assert await scheduler._announce(db, {"finished": [], "failed_plates": []}) == 0
        assert asked == []

    @respx.mock
    async def test_a_farm_that_cannot_be_read_still_announces_the_plates(self, db, monkeypatch):
        """They are PrintFlow's own record and do not depend on it. They just
        lose the machine's name."""
        from app import scheduler
        from app.integrations.base import IntegrationError

        await _on(db)
        browser = await _device(db)
        route = respx.post(PUSH + "one").mock(return_value=httpx.Response(201))

        async def client_for(_session):
            raise IntegrationError("bambuddy", "not answering")

        monkeypatch.setattr("app.scheduler.bambuddy_api.client_for", client_for)

        told = await scheduler._announce(
            db, {"finished": [{"name": "Small knob", "printer_id": 1}], "failed_plates": []}
        )

        assert told == 1
        assert "Small knob is ready" in json.loads(browser.read(route.calls.last.request.content))["body"]

    @respx.mock
    async def test_a_push_service_falling_over_does_not_fail_the_poll(self, db, farm, monkeypatch):
        """The job's real work is advancing plates and booking stock."""
        from app import scheduler

        await _on(db)
        await _device(db)
        farm["printers"] = [machine(1, "H2D", "AAAA")]

        async def explode(*_args, **_kwargs):
            raise RuntimeError("the push service is on fire")

        monkeypatch.setattr("app.services.notifications.check_machines", explode)

        assert await scheduler._announce(db, {"finished": [], "failed_plates": []}) == 0

    @respx.mock
    async def test_a_quiet_poll_on_a_healthy_farm_says_nothing(self, db, farm):
        from app import scheduler

        await _on(db)
        await _device(db)
        route = respx.post(PUSH + "one").mock(return_value=httpx.Response(201))
        farm["printers"] = [machine(1, "H2D")]

        assert await scheduler._announce(db, {"finished": [], "failed_plates": []}) == 0
        assert not route.called

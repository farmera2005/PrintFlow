"""Telling a machine what to do, rather than only watching it.

Two separate questions run through all of this, and keeping them apart is the
whole design. *Can this Bambuddy pause a print* is the instance's answer, read
off its own API document — these are self-hosted builds that differ, and a Pause
button that posts nothing anywhere is worse than no button because the operator
walks away believing the machine stopped. *Should Pause be pressable right now*
is a question about what the machine is doing, and it is asked twice: once to
draw the card, and once on the way through, because the card is up to fifteen
seconds old and the print it offers to pause may have finished.

The cases worth pinning are the awkward ones: a build that spells cancel where
another says stop, a control PrintFlow has never heard of, a machine whose state
the build does not report at all, and a page that has gone stale.
"""

from __future__ import annotations

import pytest

from app.integrations import bambuddy as bambuddy_api
from app.integrations.bambuddy import (
    control_name,
    discover_paths,
    discover_printer_controls,
    ensure_controls,
)
from app.models import PROVIDER_BAMBUDDY, AuditLog
from app.services import controls, credentials, farm

from test_printer_models import printer
from test_printers_page import FarmBambuddy, FarmClient

pytestmark = pytest.mark.asyncio


def spec(*paths: str) -> dict:
    """An OpenAPI paths block where every one of these is a POST."""
    return {path: {"post": {}} for path in paths}


PRINTER_PARAM = {
    "name": "printer_id",
    "in": "path",
    "required": True,
    "schema": {"type": "integer"},
}


def query(name: str, kind: str, required: bool = True, **schema) -> dict:
    """One query parameter, written the way FastAPI writes one."""
    described = schema.pop("description", None)
    param = {
        "name": name,
        "in": "query",
        "required": required,
        "schema": {"type": kind, **schema},
    }
    if described:
        param["description"] = described
    return param


def takes(path: str, *params: dict) -> dict:
    """A POST under a printer that wants these parameters."""
    return {path: {"post": {"parameters": [PRINTER_PARAM, *params]}}}


def paths_of(found: dict) -> dict:
    """Just where each control lives, for the cases that are about the path."""
    return {name: control["path"] for name, control in found.items()}


def inputs_of(found: dict, name: str) -> dict:
    """What one discovered control asks for, keyed by parameter name."""
    return {field["name"]: field for field in found[name]["inputs"]}


# --------------------------------------------------------------------------
# What the build says it can do
# --------------------------------------------------------------------------


class TestDiscovery:
    def test_the_plain_shape(self):
        found = discover_printer_controls(
            spec(
                "/api/printers/{printer_id}/pause",
                "/api/printers/{printer_id}/resume",
                "/api/printers/{printer_id}/stop",
            )
        )
        assert paths_of(found) == {
            "pause": "/api/printers/{printer_id}/pause",
            "resume": "/api/printers/{printer_id}/resume",
            "stop": "/api/printers/{printer_id}/stop",
        }

    def test_controls_behind_a_wrapper(self):
        """Some builds file all of them under /control or /command."""
        found = discover_printer_controls(
            spec("/api/v1/printers/{id}/control/pause",
                 "/api/v1/printers/{id}/commands/resume")
        )
        assert set(found) == {"pause", "resume"}
        # The parameter is renamed to ours, whatever this build called it.
        assert found["pause"]["path"] == "/api/v1/printers/{printer_id}/control/pause"

    def test_a_build_that_spells_it_differently(self):
        """`cancel`, `abort` and `stop` are one button, not three."""
        assert control_name("cancel") == "stop"
        assert control_name("abort") == "stop"
        assert control_name("unpause") == "resume"
        assert control_name("chamber_light") == "light"

        found = discover_printer_controls(spec("/api/printers/{printer_id}/cancel"))
        assert paths_of(found) == {"stop": "/api/printers/{printer_id}/cancel"}

    def test_two_paths_for_the_same_control_is_one_button(self):
        found = discover_printer_controls(
            spec("/api/printers/{printer_id}/pause",
                 "/api/printers/{printer_id}/control/pause")
        )
        assert paths_of(found) == {"pause": "/api/printers/{printer_id}/pause"}

    def test_a_control_printflow_has_never_heard_of_still_appears(self):
        """The point of reading the spec is the ones nobody hardcoded.

        A build that can level the bed says so in its own document, and dropping
        it because PrintFlow's list is short is how a shop misses a control it
        already owns.
        """
        found = discover_printer_controls(spec("/api/printers/{printer_id}/bed-level"))
        assert paths_of(found) == {"bed-level": "/api/printers/{printer_id}/bed-level"}
        assert controls.label_for("bed-level") == "Bed level"

    def test_printing_a_file_is_not_a_control(self):
        """Dispatch has a whole service behind it; it is not a button on a card."""
        assert discover_printer_controls(spec("/api/printers/{printer_id}/print")) == {}

    def test_plumbing_is_not_a_control(self):
        assert discover_printer_controls(
            spec(
                "/api/printers/{printer_id}/upload",
                "/api/printers/{printer_id}/camera",
                "/api/printers/{printer_id}/login",
                "/api/printers/{printer_id}/files",
            )
        ) == {}

    def test_something_that_is_only_readable_is_not_a_control(self):
        assert discover_printer_controls({"/api/printers/{id}/pause": {"get": {}}}) == {}

    def test_it_has_to_be_one_machine(self):
        """A farm-wide /pause-everything is not a button on one card."""
        assert discover_printer_controls(spec("/api/pause")) == {}
        assert discover_printer_controls(spec("/api/queue/{queue_id}/pause")) == {}
        assert discover_printer_controls(
            spec("/api/printers/{printer_id}/jobs/{job_id}/pause")
        ) == {}

    def test_the_controls_ride_along_with_every_other_path(self):
        """Discovery is one read of the document, not a second pass."""
        found = discover_paths(
            {"/api/printers": {"get": {}}, **spec("/api/printers/{printer_id}/pause")}
        )
        assert found["control_pause"]["path"] == "/api/printers/{printer_id}/pause"


# --------------------------------------------------------------------------
# The shapes Bambuddy actually serves
# --------------------------------------------------------------------------


# Written from Bambuddy's own printer routes rather than invented, because
# everything above this line was invented and every one of it passed while the
# feature did not work. A test whose fixtures are built from the same guesses
# as the code is a test that can only confirm the guess.
#
# Two things were wrong and both were invisible that way. Bambuddy keeps the
# three controls that matter under `/print/` — so Pause, Resume and Stop were
# never discovered at all, while a dozen peripheral ones were. And the ones
# that *were* discovered mostly take a required query parameter, which nothing
# sent, so they could only ever answer 422.
REAL = {
    **spec(
        "/api/printers/{printer_id}/print/pause",
        "/api/printers/{printer_id}/print/resume",
        "/api/printers/{printer_id}/print/stop",
        "/api/printers/{printer_id}/clear-plate",
        "/api/printers/{printer_id}/refresh-status",
        "/api/printers/{printer_id}/connect",
        "/api/printers/{printer_id}/disconnect",
        "/api/printers/{printer_id}/hms/clear",
        # Dispatch, which PrintFlow does through its own service.
        "/api/printers/{printer_id}/print",
    ),
    **takes(
        "/api/printers/{printer_id}/chamber-light",
        query("on", "boolean", description="True to turn on, False to turn off"),
    ),
    **takes(
        "/api/printers/{printer_id}/print-speed",
        query("mode", "integer", minimum=1, maximum=4,
              description="Speed mode (1=silent, 2=standard, 3=sport, 4=ludicrous)"),
    ),
    **takes(
        "/api/printers/{printer_id}/fan-speed",
        query("fan", "string", enum=["part", "aux", "chamber"]),
        query("speed", "integer", minimum=0, maximum=100),
    ),
    **takes(
        "/api/printers/{printer_id}/home-axes",
        query("axes", "string", False, default="all"),
    ),
    **takes(
        "/api/printers/{printer_id}/ams/load",
        query("tray_id", "integer", minimum=0, maximum=15),
    ),
    **takes(
        "/api/printers/{printer_id}/temperature/bed",
        query("target", "integer", minimum=0, maximum=140),
    ),
    # A list of object ids: nothing PrintFlow could put a field on a screen for.
    **takes(
        "/api/printers/{printer_id}/print/skip-objects",
        {"name": "object_ids", "in": "query", "required": True,
         "schema": {"type": "array", "items": {"type": "integer"}}},
    ),
}


class TestTheRealBambuddy:
    def test_pause_resume_and_stop_are_found(self):
        """The regression. These three are the reason the feature exists."""
        found = discover_printer_controls(REAL)
        assert paths_of(found)["pause"] == "/api/printers/{printer_id}/print/pause"
        assert paths_of(found)["resume"] == "/api/printers/{printer_id}/print/resume"
        assert paths_of(found)["stop"] == "/api/printers/{printer_id}/print/stop"

    def test_and_they_need_nothing_told_to_them(self):
        found = discover_printer_controls(REAL)
        assert [found[name]["inputs"] for name in ("pause", "resume", "stop")] == [[], [], []]

    def test_dispatch_is_still_not_a_button(self):
        """`print` is a control parent now, which must not make it a control."""
        assert "print" not in discover_printer_controls(REAL)

    def test_the_rest_of_what_this_build_offers(self):
        found = discover_printer_controls(REAL)
        assert set(found) == {
            "pause", "resume", "stop", "clear_plate", "refresh",
            "light", "speed", "fan", "home", "load",
        }

    def test_a_control_nobody_could_fill_in_is_not_offered(self):
        """Skipping objects wants a list of ids. There is no field for that.

        Left in, it would be a button that answers 422 — which is the state
        every parameterised control was in, and the reason a shop looking at
        this screen learned to distrust the whole row.
        """
        assert "skip-objects" not in discover_printer_controls(REAL)

    def test_plumbing_is_still_not_a_control(self):
        found = discover_printer_controls(REAL)
        assert "connect" not in found and "disconnect" not in found

    def test_faults_are_not_mistaken_for_a_control(self):
        """Clearing a fault is an answer to a fault, not a verb on a card."""
        assert "clear" not in discover_printer_controls(REAL)
        assert bambuddy_api.discover_fault_endpoints(REAL)["hms_clear"] == (
            "/api/printers/{printer_id}/hms/clear"
        )

    def test_temperature_is_left_alone(self):
        """Not every POST under a printer belongs on a farm board.

        `/temperature/bed` is a real endpoint and PrintFlow could discover it,
        but `temperature` is not a control wrapper and making it one would put
        "set the bed to 140" one click from Pause.
        """
        assert "target" not in discover_printer_controls(REAL)
        assert "bed" not in discover_printer_controls(REAL)


class TestWhatAControlNeeds:
    """The other half of "controls that work": what to ask before sending."""

    def test_an_on_off_control_says_so(self):
        field = inputs_of(discover_printer_controls(REAL), "light")["on"]
        assert (field["type"], field["required"], field["in"]) == ("boolean", True, "query")

    def test_a_numbered_control_carries_its_range(self):
        field = inputs_of(discover_printer_controls(REAL), "speed")["mode"]
        assert (field["type"], field["minimum"], field["maximum"]) == ("integer", 1, 4)
        # The build's own sentence about it, so the screen does not need one.
        assert "ludicrous" in field["help"]

    def test_a_control_with_a_choice_offers_the_choices(self):
        field = inputs_of(discover_printer_controls(REAL), "fan")["fan"]
        assert field["choices"] == ["part", "aux", "chamber"]

    def test_a_parameter_with_a_default_is_not_asked_for(self):
        """Homing takes `axes`, but it already knows what to do without one."""
        field = inputs_of(discover_printer_controls(REAL), "home")["axes"]
        assert (field["required"], field["default"]) == (False, "all")

    def test_a_control_asking_for_two_things_asks_for_both(self):
        assert set(inputs_of(discover_printer_controls(REAL), "fan")) == {"fan", "speed"}

    def test_an_optional_parameter_written_as_a_union(self):
        """`tray_id: int | None` is `anyOf: [integer, null]` in the document."""
        found = discover_printer_controls(
            takes(
                "/api/printers/{printer_id}/ams/unload",
                {"name": "tray_id", "in": "query", "required": False,
                 "schema": {"anyOf": [{"type": "integer"}, {"type": "null"}]}},
            )
        )
        field = inputs_of(found, "unload")["tray_id"]
        assert (field["type"], field["required"]) == ("integer", False)

    def test_a_body_is_read_as_well_as_a_query(self):
        """Some builds take the same thing as JSON."""
        found = discover_printer_controls(
            {
                "/api/printers/{printer_id}/control/light": {
                    "post": {
                        "parameters": [PRINTER_PARAM],
                        "requestBody": {
                            "required": True,
                            "content": {"application/json": {"schema": {
                                "type": "object",
                                "required": ["on"],
                                "properties": {"on": {"type": "boolean"}},
                            }}},
                        },
                    }
                }
            }
        )
        field = inputs_of(found, "light")["on"]
        assert (field["in"], field["required"]) == ("body", True)

    def test_a_type_hidden_behind_a_reference(self):
        """FastAPI writes an enum as a $ref into the document's own schemas."""
        found = discover_printer_controls(
            takes(
                "/api/printers/{printer_id}/airduct-mode",
                {"name": "mode", "in": "query", "required": True,
                 "schema": {"$ref": "#/components/schemas/Airduct"}},
            ),
            {"schemas": {"Airduct": {"type": "string", "enum": ["cooling", "heating"]}}},
        )
        field = inputs_of(found, "airduct-mode")["mode"]
        assert (field["type"], field["choices"]) == ("string", ["cooling", "heating"])

    def test_a_reference_that_leads_nowhere_drops_the_control(self):
        """Required and undescribable is the case that must not reach a screen."""
        assert discover_printer_controls(
            takes(
                "/api/printers/{printer_id}/mystery",
                {"name": "what", "in": "query", "required": True,
                 "schema": {"$ref": "#/components/schemas/Missing"}},
            ),
            {"schemas": {}},
        ) == {}

    def test_but_an_optional_one_only_drops_the_parameter(self):
        found = discover_printer_controls(
            takes(
                "/api/printers/{printer_id}/mystery",
                {"name": "what", "in": "query", "required": False,
                 "schema": {"type": "object"}},
            )
        )
        assert found["mystery"]["inputs"] == []


class TestCheckingAValue:
    """Checked here rather than at Bambuddy, because this is a POST at a
    machine that may be mid-print and a 422 from a self-hosted build is a wall
    of JSON about a field name."""

    def test_a_number_inside_the_range(self):
        field = {"name": "mode", "type": "integer", "minimum": 1, "maximum": 4}
        assert bambuddy_api.coerce_control_value(field, "3") == 3

    def test_a_number_outside_it_is_refused_rather_than_clamped(self):
        """A speed of 9 on a machine whose fastest is 4 is a mistake to say
        out loud, not one to quietly turn into 4."""
        field = {"name": "mode", "type": "integer", "minimum": 1, "maximum": 4}
        with pytest.raises(ValueError) as raised:
            bambuddy_api.coerce_control_value(field, 9)
        assert "4 or less" in str(raised.value)

    def test_on_and_off_in_the_spellings_a_screen_sends(self):
        field = {"name": "on", "type": "boolean"}
        assert [
            bambuddy_api.coerce_control_value(field, given)
            for given in (True, "true", "1", "on", False, "false", "0", "off")
        ] == [True, True, True, True, False, False, False, False]

    def test_a_choice_that_is_not_one_of_the_choices(self):
        field = {"name": "fan", "type": "string", "choices": ["part", "aux"]}
        with pytest.raises(ValueError):
            bambuddy_api.coerce_control_value(field, "chamber")

    def test_a_whole_number_means_a_whole_number(self):
        with pytest.raises(ValueError):
            bambuddy_api.coerce_control_value({"name": "n", "type": "integer"}, "2.5")


# --------------------------------------------------------------------------
# When a button applies
# --------------------------------------------------------------------------


OFFERED = {
    "pause": "/api/printers/{printer_id}/pause",
    "resume": "/api/printers/{printer_id}/resume",
    "stop": "/api/printers/{printer_id}/stop",
    "home": "/api/printers/{printer_id}/home",
}


def enabled_at(state: str) -> set[str]:
    return {
        row["action"] for row in controls.for_state(OFFERED, state) if row["enabled"]
    }


class TestWhenItApplies:
    def test_a_printing_machine(self):
        assert enabled_at("printing") == {"pause", "stop"}

    def test_a_paused_machine(self):
        assert enabled_at("paused") == {"resume", "stop"}

    def test_a_free_machine(self):
        """Nothing to pause or stop, and homing is safe only now."""
        assert enabled_at("idle") == {"home"}

    def test_a_failed_machine_can_still_be_cleared(self):
        assert "stop" in enabled_at("failed")
        assert "home" in enabled_at("failed")

    def test_an_offline_machine_takes_no_orders(self):
        assert enabled_at("offline") == set()

    def test_a_build_that_reports_no_state_is_not_locked_out(self):
        """`unknown` means the build did not say, not that nothing is happening.

        Some builds report no live status at all. Greying every button out over
        a reading PrintFlow never got would be an opinion dressed up as a fact,
        and it would take the controls away from exactly the shops that most
        need them.
        """
        assert enabled_at("unknown") == set(OFFERED)

    def test_what_does_not_apply_stays_on_the_card_with_a_reason(self):
        """A row that rearranges itself between the glance and the click.

        The button beside Resume is Stop. If Resume disappears when a print
        starts, Stop moves under the cursor.
        """
        rows = controls.for_state(OFFERED, "printing")
        assert [row["action"] for row in rows] == ["pause", "resume", "stop", "home"]
        resume = next(row for row in rows if row["action"] == "resume")
        assert (resume["enabled"], resume["why"]) == (False, "Nothing is paused")

    def test_offline_says_offline_rather_than_the_usual_reason(self):
        rows = controls.for_state(OFFERED, "offline")
        assert {row["why"] for row in rows} == {"The machine is offline"}

    def test_stopping_a_print_asks_first(self):
        stop = next(
            row for row in controls.for_state(OFFERED, "printing", printer="H2D-01")
            if row["action"] == "stop"
        )
        assert stop["danger"] is True
        assert "H2D-01" in stop["confirm"]

    def test_pausing_does_not(self):
        pause = next(
            row for row in controls.for_state(OFFERED, "printing")
            if row["action"] == "pause"
        )
        assert (pause["danger"], pause["confirm"]) == (False, None)

    def test_a_control_nobody_recognises_asks_first(self):
        """PrintFlow cannot say what it does, which is reason enough to ask."""
        row = controls.for_state({"bed-level": "/x"}, "idle")[0]
        assert row["confirm"] == "Send bed level to this printer?"

    def test_a_build_with_no_controls_gets_no_buttons(self):
        assert controls.for_state({}, "printing") == []


class TestHowProminent:
    """Ten machines showing five controls each is fifty buttons.

    Which is why the card gets only the three that act on the print in front of
    you and everything else goes behind one more button. The split is decided
    here rather than in the page so that a control PrintFlow has never heard of
    lands somewhere sensible by rule instead of by whichever screen drew it.
    """

    def test_the_three_that_act_on_the_print_are_the_headline(self):
        groups = {row["action"]: row["group"] for row in controls.for_state(OFFERED, "idle")}
        assert groups == {
            "pause": "primary", "resume": "primary", "stop": "primary", "home": "more"
        }

    def test_a_control_nobody_recognises_does_not_push_stop_off_the_card(self):
        """PrintFlow cannot know a strange verb is urgent, so it does not guess."""
        row = controls.for_state({"bed-level": "/x"}, "idle")[0]
        assert row["group"] == "more"


# --------------------------------------------------------------------------
# Asked once, then remembered
# --------------------------------------------------------------------------


class TestEnsureControls:
    async def test_what_the_build_offers_is_found_and_kept(self, db):
        await credentials.save(
            db, PROVIDER_BAMBUDDY, {"base_url": "http://b.local", "api_key": "k"}
        )
        await db.commit()
        client = FarmClient(
            spec_paths={"/api/printers": {"get": {}},
                        **spec("/api/printers/{printer_id}/pause")},
            listing=[],
        )

        assert await ensure_controls(db, client) == {
            "pause": "/api/printers/{printer_id}/pause"
        }
        payload = await credentials.load(db, PROVIDER_BAMBUDDY)
        assert payload["discovered_paths"]["control_pause"] == (
            "/api/printers/{printer_id}/pause"
        )

    async def test_a_build_with_none_is_asked_exactly_once(self, db):
        """The farm screen redraws every fifteen seconds; this cannot be a fetch."""
        await credentials.save(
            db, PROVIDER_BAMBUDDY, {"base_url": "http://b.local", "api_key": "k"}
        )
        await db.commit()
        client = FarmClient(spec_paths={"/api/printers": {"get": {}}}, listing=[])

        assert await ensure_controls(db, client) == {}
        assert client.specs_read == 1

        again = FarmClient(
            spec_paths={"/api/printers": {"get": {}}}, listing=[]
        )
        assert await ensure_controls(db, again) == {}
        assert again.specs_read == 0

    async def test_a_known_answer_costs_nothing(self, db):
        await credentials.save(
            db,
            PROVIDER_BAMBUDDY,
            {
                "base_url": "http://b.local",
                "discovered_paths": {"control_stop": "/api/printers/{printer_id}/stop"},
            },
        )
        await db.commit()
        client = await bambuddy_api.client_for(db)

        assert await ensure_controls(db, client) == {
            "stop": "/api/printers/{printer_id}/stop"
        }

    async def test_a_path_typed_by_hand_counts(self, db):
        """A build whose control is named something PrintFlow cannot guess."""
        await credentials.save(
            db,
            PROVIDER_BAMBUDDY,
            {
                "base_url": "http://b.local",
                "paths": {"control_pause": "/weird/{printer_id}/hold"},
            },
        )
        await db.commit()
        client = await bambuddy_api.client_for(db)

        assert await ensure_controls(db, client) == {"pause": "/weird/{printer_id}/hold"}

    async def test_nothing_is_ever_guessed(self, db):
        """No default path for a control, deliberately.

        A guessed listing path that 404s costs one failed read. A guessed
        control path is a POST at a machine mid-print, and a build serving
        something else at that address would be sent it.
        """
        await credentials.save(db, PROVIDER_BAMBUDDY, {"base_url": "http://b.local"})
        await db.commit()
        client = await bambuddy_api.client_for(db)
        assert client.printer_controls() == {}


# --------------------------------------------------------------------------
# The page and the endpoint
# --------------------------------------------------------------------------


@pytest.fixture
def bambu(monkeypatch):
    fake = FarmBambuddy([])
    fake.controls = dict(OFFERED)

    async def client_for(_session):
        return fake

    monkeypatch.setattr("app.services.farm.bambuddy_api.client_for", client_for)
    monkeypatch.setattr("app.routers.printers_router.bambuddy_api.client_for", client_for)

    async def read(_session, client, **_kwargs):
        return {"printers": list(client.printers), "detailed": True, "detail_error": None}

    monkeypatch.setattr("app.services.farm.bambuddy_api.read_farm", read)
    return fake


class TestOnThePage:
    async def test_each_card_carries_its_own_buttons(self, db, bambu):
        bambu.printers = [printer(1, "H2D", status="RUNNING"), printer(2, "H2D")]

        cards = (await farm.overview(db))["printers"]

        first = {row["action"]: row["enabled"] for row in cards[0]["controls"]}
        second = {row["action"]: row["enabled"] for row in cards[1]["controls"]}
        assert first["pause"] is True and first["home"] is False
        assert second["pause"] is False and second["home"] is True

    async def test_the_machine_is_named_in_what_it_asks(self, db, bambu):
        bambu.printers = [printer(1, "H2D", status="RUNNING")]
        card = (await farm.overview(db))["printers"][0]
        stop = next(row for row in card["controls"] if row["action"] == "stop")
        assert "P1" in stop["confirm"]

    async def test_a_build_with_no_controls_puts_none_on_the_cards(self, db, bambu):
        bambu.controls = {}
        bambu.printers = [printer(1, "H2D")]
        assert (await farm.overview(db))["printers"][0]["controls"] == []


class TestTheEndpoint:
    async def test_it_reaches_the_machine(self, signed_in, bambu):
        bambu.printers = [printer(1, "H2D", status="RUNNING")]

        response = await signed_in.post("/api/printers/1/control/pause")

        assert response.status_code == 200
        assert bambu.sent == [("1", "pause", {})]

    async def test_a_build_that_cannot_do_it_says_so(self, signed_in, bambu):
        bambu.controls = {"pause": "/api/printers/{printer_id}/pause"}
        bambu.printers = [printer(1, "H2D", status="RUNNING")]

        response = await signed_in.post("/api/printers/1/control/stop")

        assert response.status_code == 409
        assert "does not offer" in response.json()["detail"]
        assert bambu.sent == []

    async def test_a_stale_page_does_not_pause_the_next_plate(self, signed_in, bambu):
        """The card is up to fifteen seconds old and the print has finished.

        Sending it anyway would at best do nothing and at worst pause whatever
        started next — a print nobody is watching, quietly stopping overnight.
        """
        bambu.printers = [printer(1, "H2D", status="idle")]

        response = await signed_in.post("/api/printers/1/control/pause")

        assert response.status_code == 409
        assert "it is idle" in response.json()["detail"]
        assert bambu.sent == []

    async def test_a_machine_the_farm_will_not_describe_is_still_commanded(
        self, signed_in, bambu
    ):
        """PrintFlow could not read a status. The operator can see the machine."""
        bambu.printers = []

        assert (await signed_in.post("/api/printers/9/control/pause")).status_code == 200
        assert bambu.sent == [("9", "pause", {})]

    async def test_a_bare_listing_makes_it_ask_the_machine_itself(
        self, signed_in, bambu, monkeypatch
    ):
        """Some builds list names and models and keep the live state elsewhere.

        Taking the listing's silence for "nothing is happening" would refuse
        every Pause on those builds; taking it for "who knows" would let a stale
        card through unchecked. So the one machine is asked directly, and only
        when the cheap answer was no answer.
        """
        bambu.printers = [{"id": 1, "name": "P1", "model": "H2D", "online": True}]
        asked: list[int] = []

        async def read_printer(printer_id):
            asked.append(printer_id)
            return {"state": "RUNNING"}

        monkeypatch.setattr(bambu, "read_printer", read_printer, raising=False)

        assert (await signed_in.post("/api/printers/1/control/pause")).status_code == 200
        assert asked == [1]
        assert bambu.sent == [("1", "pause", {})]

    async def test_and_that_answer_is_believed_when_it_refuses(
        self, signed_in, bambu, monkeypatch
    ):
        bambu.printers = [{"id": 1, "name": "P1", "model": "H2D", "online": True}]

        async def read_printer(_printer_id):
            return {"state": "FINISH"}

        monkeypatch.setattr(bambu, "read_printer", read_printer, raising=False)

        response = await signed_in.post("/api/printers/1/control/pause")
        assert response.status_code == 409
        assert bambu.sent == []

    async def test_it_is_written_down(self, signed_in, db, bambu):
        bambu.printers = [printer(1, "H2D", status="RUNNING")]
        await signed_in.post("/api/printers/1/control/stop")

        rows = (
            await db.execute(
                AuditLog.__table__.select().where(AuditLog.action == "printer_control")
            )
        ).all()
        assert len(rows) == 1
        assert rows[0].detail == {
            "printer_id": 1, "control": "stop", "state": "printing", "values": None,
        }

    async def test_signing_in_is_required(self, client):
        assert (await client.post("/api/printers/1/control/stop")).status_code == 401


LIGHT = {"name": "on", "in": "query", "type": "boolean", "required": True,
         "default": None, "minimum": None, "maximum": None, "choices": None,
         "label": "On", "help": None}
SPEED = {"name": "mode", "in": "query", "type": "integer", "required": True,
         "default": None, "minimum": 1, "maximum": 4, "choices": None,
         "label": "Mode", "help": None}


class TestAControlThatNeedsTelling:
    """The Light button that could only ever fail.

    `/printers/{id}/chamber-light` requires `on`. PrintFlow discovered it,
    drew a button, and POSTed nothing — so every press was a 422 with a
    message about a missing query parameter. The fix is not to hide the
    button: it is to ask.
    """

    @pytest.fixture
    def asking(self, bambu):
        bambu.controls = {
            "light": "/api/printers/{printer_id}/chamber-light",
            "speed": "/api/printers/{printer_id}/print-speed",
        }
        bambu.control_fields = {"light": [LIGHT], "speed": [SPEED]}
        bambu.printers = [printer(1, "H2D", status="RUNNING")]
        return bambu

    async def test_the_card_says_what_the_button_will_ask_for(self, db, asking):
        card = (await farm.overview(db))["printers"][0]
        light = next(row for row in card["controls"] if row["action"] == "light")
        assert [field["name"] for field in light["inputs"]] == ["on"]
        assert light["inputs"][0]["type"] == "boolean"

    async def test_a_control_that_asks_does_not_also_confirm(self, db, asking):
        """The form is the confirmation. Two in a row is one to click through."""
        asking.controls["wiggle"] = "/api/printers/{printer_id}/wiggle"
        asking.control_fields["wiggle"] = [SPEED]
        card = (await farm.overview(db))["printers"][0]
        wiggle = next(row for row in card["controls"] if row["action"] == "wiggle")
        assert wiggle["confirm"] is None

    async def test_the_value_reaches_the_machine(self, signed_in, asking):
        response = await signed_in.post(
            "/api/printers/1/control/light", json={"values": {"on": True}}
        )
        assert response.status_code == 200
        assert asking.sent == [("1", "light", {"on": True})]

    async def test_sending_it_without_one_is_refused_before_the_post(
        self, signed_in, asking
    ):
        response = await signed_in.post("/api/printers/1/control/light")

        assert response.status_code == 400
        assert "needs on" in response.json()["detail"]
        assert asking.sent == []

    async def test_what_was_sent_is_written_down(self, signed_in, db, asking):
        await signed_in.post(
            "/api/printers/1/control/speed", json={"values": {"mode": 4}}
        )
        rows = (
            await db.execute(
                AuditLog.__table__.select().where(AuditLog.action == "printer_control")
            )
        ).all()
        # "speed" and "speed 4" are different events, and the second is the one
        # worth having when somebody asks why a plate took twice as long.
        assert rows[0].detail["values"] == {"mode": 4}


class TestSeeingTheFaults:
    @pytest.fixture
    def faulty(self, bambu):
        bambu.faults = {
            "hms_clear": "/api/printers/{printer_id}/hms/clear",
            "hms_action": "/api/printers/{printer_id}/hms/execute-action",
        }
        bambu.printers = [
            printer(1, "H2D", status="PAUSE")
            | {
                "faults": [
                    {
                        "code": "0300_0100",
                        "full_code": "0300010000020003",
                        "level": "error",
                        "severity": 1,
                        "description": "The filament has run out.",
                        "actions": [{"key": "CHECK_FILAMENT", "label": "Check filament"}],
                        "job_id": None,
                    }
                ]
            }
        ]
        return bambu

    async def test_the_card_carries_what_the_machine_said(self, db, faulty):
        card = (await farm.overview(db))["printers"][0]
        assert card["faults"][0]["description"] == "The filament has run out."
        assert card["faults"][0]["actions"][0]["label"] == "Check filament"

    async def test_the_strip_counts_the_machines_in_trouble(self, db, faulty):
        faulty.printers.append(printer(2, "H2D"))
        assert (await farm.overview(db))["summary"]["faulted"] == 1

    async def test_a_build_that_cannot_act_on_them_says_so(self, db, faulty):
        faulty.faults = {}
        assert (await farm.overview(db))["fault_controls"] == {
            "clear": False, "act": False
        }

    async def test_a_fault_can_be_cleared(self, signed_in, faulty):
        response = await signed_in.post("/api/printers/1/faults/clear")
        assert response.status_code == 200
        assert faulty.cleared == ["1"]

    async def test_the_long_code_is_what_goes_back(self, signed_in, faulty):
        """The short code is a truncation and the firmware ignores it."""
        response = await signed_in.post(
            "/api/printers/1/faults/action",
            json={"full_code": "0300010000020003", "action": "CHECK_FILAMENT"},
        )
        assert response.status_code == 200
        assert faulty.fault_actions == [
            ("1", "0300010000020003", "CHECK_FILAMENT", None)
        ]

    async def test_acting_on_one_is_written_down(self, signed_in, db, faulty):
        await signed_in.post(
            "/api/printers/1/faults/action",
            json={"full_code": "0300010000020003", "action": "RESUME"},
        )
        rows = (
            await db.execute(
                AuditLog.__table__.select().where(
                    AuditLog.action == "printer_fault_action"
                )
            )
        ).all()
        assert rows[0].detail["fault_action"] == "RESUME"

    async def test_signing_in_is_required(self, client):
        assert (await client.post("/api/printers/1/faults/clear")).status_code == 401

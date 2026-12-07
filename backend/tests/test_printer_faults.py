"""What the machine says is wrong with it, which PrintFlow used to throw away.

Bambuddy serves a list per printer: the firmware's code for each fault, how bad
it is, Bambu's own sentence describing it, and the actions the firmware suggests
taking. PrintFlow kept a single scalar `error` and discarded the rest — so a
shop whose print halted overnight got a red dot on a card, when the machine had
said "the filament has run out" and offered to be told to carry on.

The cases worth pinning are the ones a shop actually meets: a fault with no
description (Bambu publishes none for some codes), a severity nobody
recognises, a build that reports a bare list of codes, and the difference
between the long code the firmware matches commands against and the short one a
person reads out.
"""

from __future__ import annotations

from app.integrations.bambuddy import parse_faults, parse_printer
from app.services import farm


def fault(**extra) -> dict:
    base = {
        "code": "0300_0100",
        "attr": 50397184,
        "module": 3,
        "severity": 1,
        "actions": [],
        "job_id": None,
        "full_code": "0300010000020003",
        "description": "The filament has run out.",
    }
    return {**base, **extra}


class TestReadingThem:
    def test_the_whole_fault_survives(self):
        [found] = parse_faults({"hms_errors": [fault()]})
        assert found["code"] == "0300_0100"
        assert found["full_code"] == "0300010000020003"
        assert found["description"] == "The filament has run out."
        assert found["level"] == "error"

    def test_the_severity_scale(self):
        """Bambu's own: 1 stops the print, 2 pauses it, 3 is for information."""
        levels = [
            parse_faults({"hms_errors": [fault(severity=n)]})[0]["level"]
            for n in (1, 2, 3)
        ]
        assert levels == ["error", "warning", "notice"]

    def test_a_severity_nobody_recognises_is_not_filed_under_minor(self):
        """A fault the machine raised and PrintFlow could not rank is still a
        fault. Reading it as a notice would hide it at the bottom of a list."""
        assert parse_faults({"hms_errors": [fault(severity=97)]})[0]["level"] == "error"
        assert parse_faults({"hms_errors": [fault(severity=None)]})[0]["level"] == "error"

    def test_the_suggested_actions_come_through_with_their_keys(self):
        """The key goes back to the firmware; the wording is only for reading.

        No table of known actions, deliberately: a shop's firmware knows keys
        this one has never seen, and a list here would silently drop them.
        """
        [found] = parse_faults({"hms_errors": [fault(actions=["CHECK_FILAMENT", "RESUME"])]})
        assert found["actions"] == [
            {"key": "CHECK_FILAMENT", "label": "Check filament"},
            {"key": "RESUME", "label": "Resume"},
        ]

    def test_a_fault_bambu_publishes_no_text_for(self):
        """Null means "no sentence available", never "no fault"."""
        [found] = parse_faults({"hms_errors": [fault(description=None)]})
        assert found["description"] is None
        assert found["code"] == "0300_0100"

    def test_a_build_that_sends_bare_codes(self):
        [found] = parse_faults({"errors": ["0300_0100"]})
        assert (found["code"], found["level"]) == ("0300_0100", "error")

    def test_a_fault_with_only_a_long_code_is_still_readable(self):
        [found] = parse_faults({"hms_errors": [{"full_code": "ABCD1234"}]})
        assert (found["code"], found["full_code"]) == ("ABCD1234", "ABCD1234")

    def test_a_row_with_no_code_at_all_is_dropped(self):
        """There is nothing to show and nothing to send back about it."""
        assert parse_faults({"hms_errors": [{"severity": 1}]}) == []

    def test_a_healthy_machine_has_none(self):
        assert parse_faults({"hms_errors": []}) == []
        assert parse_faults({}) == []

    def test_something_that_is_not_a_list_is_not_a_fault(self):
        assert parse_faults({"hms_errors": "none"}) == []


class TestOnTheMachine:
    def test_the_printer_row_keeps_them(self):
        row = parse_printer({"id": 1, "name": "P1", "hms_errors": [fault()]})
        assert row["faults"][0]["full_code"] == "0300010000020003"

    def test_the_old_scalar_still_works(self):
        """Some builds report one number and nothing else. They still get a
        fault display, built out of what they do send."""
        found = farm.faults(parse_printer({"id": 1, "print_error": 117473286}))
        assert len(found) == 1
        assert found[0]["level"] == "error"

    def test_zero_is_not_a_fault(self):
        """Bambu reports "all well" as a 0, so absence arrives as a value."""
        assert farm.faults(parse_printer({"id": 1, "print_error": 0})) == []

    def test_the_list_wins_over_the_scalar(self):
        """A build sending both is sending the detailed one and a summary."""
        row = parse_printer({"id": 1, "print_error": 117473286, "hms_errors": [fault()]})
        found = farm.faults(row)
        assert len(found) == 1
        assert found[0]["description"] == "The filament has run out."

    def test_the_worst_one_is_the_one_the_card_shows(self):
        rows = [{"level": "notice"}, {"level": "error"}, {"level": "warning"}]
        assert farm.worst(rows) == "error"
        assert farm.worst([{"level": "warning"}, {"level": "notice"}]) == "warning"
        assert farm.worst([]) is None

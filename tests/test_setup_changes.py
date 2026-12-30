"""Changing the clock and the schedule: each key once, checked by reading back, never a false "saved"."""

import asyncio
import importlib
import sys
from datetime import datetime, timedelta, timezone

import pytest

import custom_components.jablotron80.programming.session as session
from custom_components.jablotron80.errors import JablotronException
from custom_components.jablotron80.programming.session import SetupError
from custom_components.jablotron80.programming.snapshot import ScheduleSlot
from setup_panel_sim import ARMED, DISARMED, SimulatedPanel, rec
from test_setup_session import ENTER, ESC, GET, _fails, _run, _until, short_waits  # noqa: F401

ZONE = timezone(timedelta(hours=2))


def _now():
    return datetime.now(ZONE)


def _keys(text):
    return [0x80 + int(digit) for digit in text]


async def _set(setup, slots, read_at=None):
    return await setup.set_schedule(slots, read_at or setup.snapshot.read_at.isoformat())


def test_clock_is_set_and_checked():
    panel = SimulatedPanel()

    async def scenario(unit, setup, stuck):
        applied = await setup.set_clock(_now)
        assert applied.results == {"clock": "saved"} and applied.problem is None
        (keys,) = panel.programmed
        assert panel.writes == ENTER + _keys(keys) + [GET, ESC] and panel.state == DISARMED
        assert abs(setup.snapshot.clock - _now().replace(tzinfo=None)) < timedelta(minutes=2)
        assert stuck == [] and not unit.setup_active and unit.setup_record_listener is None

    _run(panel, scenario)


def test_clock_uses_the_nearest_minute():
    panel = SimulatedPanel()

    async def scenario(unit, setup, stuck):
        await setup.set_clock(lambda: datetime(2026, 12, 31, 23, 59, 45, tzinfo=ZONE))
        assert panel.programmed == ["40000010127"]

    _run(panel, scenario)


def test_schedule_is_compared_changed_and_checked():
    panel = SimulatedPanel()

    async def scenario(unit, setup, stuck):
        await setup.read()
        panel.writes.clear()
        applied = await _set(setup, {2: ScheduleSlot(0, 0, 0), 4: ScheduleSlot(2, 6, 5)})
        assert applied.results == {"2": "saved", "4": "saved"} and applied.problem is None
        assert panel.writes == ENTER + [GET] + _keys("6420") + _keys("64420605") + [GET, ESC]
        assert setup.snapshot.schedule[4] == ScheduleSlot(2, 6, 5) and setup.snapshot.schedule[2].action == 0

    _run(panel, scenario)


def test_change_at_the_keypad_meanwhile_stops_before_writing():
    panel = SimulatedPanel()

    async def scenario(unit, setup, stuck):
        await setup.read()
        panel._program("64210700")
        panel.programmed.clear()
        await _fails(_set(setup, {2: ScheduleSlot(0, 0, 0)}), "changed_meanwhile")
        assert panel.programmed == [] and panel.state == DISARMED
        assert setup.snapshot.schedule[2] == ScheduleSlot(1, 7, 0), "the page can show the new value"

    _run(panel, scenario)


def test_changes_need_the_latest_reading():
    panel = SimulatedPanel()

    async def scenario(unit, setup, stuck):
        with pytest.raises(SetupError):
            await setup.set_schedule({2: ScheduleSlot(0, 0, 0)}, "2026-01-01T00:00:00+00:00")
        await setup.read()
        old = setup.snapshot.read_at.isoformat()
        await setup.read()
        panel.writes.clear()
        await _fails(_set(setup, {2: ScheduleSlot(0, 0, 0)}, old), "outdated")
        del setup.snapshot.schedule[2]
        await _fails(_set(setup, {2: ScheduleSlot(0, 0, 0)}), "outdated")
        assert panel.writes == []

    _run(panel, scenario)


def test_refused_sequence_stops_the_rest_and_is_read_back():
    panel = SimulatedPanel()

    async def scenario(unit, setup, stuck):
        await setup.read()
        panel.refuse_writes = True
        applied = await _set(setup, {4: ScheduleSlot(1, 6, 0), 5: ScheduleSlot(2, 7, 0)})
        assert applied.results == {"4": "not_saved", "5": "not_sent"} and applied.problem is None
        assert panel.programmed == ["64410600"] and panel.state == DISARMED

    _run(panel, scenario)


def test_unanswered_key_is_never_sent_again():
    # 6 keys enter the mode; the answer to the third key of the sequence gets lost
    panel = SimulatedPanel(lost_answers=[9])

    async def scenario(unit, setup, stuck):
        applied = await setup.set_clock(_now)
        assert applied.results == {"clock": "not_saved"}
        assert panel.programmed == [], "the unfinished sequence was cancelled"
        # the first # cancels the keys, the second one leaves; then a new session reads the outcome
        assert panel.writes[9:11] == [ESC, ESC] and panel.writes[11:] == ENTER + [GET, ESC]
        assert panel.state == DISARMED and stuck == []

    _run(panel, scenario)


def test_saved_although_the_confirmation_got_lost():
    panel = SimulatedPanel(lost_answers=[17])

    async def scenario(unit, setup, stuck):
        assert (await setup.set_clock(_now)).results == {"clock": "saved"}
        assert len(panel.programmed) == 1

    _run(panel, scenario)


def test_unknown_when_it_cannot_be_read_back():
    panel = SimulatedPanel()

    async def scenario(unit, setup, stuck):
        await setup.read()
        original = panel._program

        def program(keys):
            answer = original(keys)
            if answer == [b"\xa1\xff"]:
                panel.dump = panel.dump[:-1]  # the end gets lost from now on
            return answer

        panel._program = program
        session.DUMP_TIMEOUT = 0.5
        applied = await _set(setup, {4: ScheduleSlot(1, 6, 0)})
        assert applied.results == {"4": "unknown"} and applied.problem.code == "read_incomplete"
        assert panel.state == DISARMED

    _run(panel, scenario)


def test_saved_but_still_in_the_mode_reports_both():
    panel = SimulatedPanel(ignore_esc=99)

    async def scenario(unit, setup, stuck):
        applied = await setup.set_clock(_now)
        assert applied.results == {"clock": "saved"} and applied.problem.code == "still_in_mode"
        assert stuck == [True]

    _run(panel, scenario)


def test_nothing_is_typed_outside_the_mode():
    # The digits would be taken for wrong access codes.
    panel = SimulatedPanel()

    async def scenario(unit, setup, stuck):
        original = setup._enter

        async def enter(code):
            await original(code)
            panel.state = DISARMED  # somebody pressed # at the keypad
            await _until(lambda: unit.fresh_panel_state == DISARMED)

        setup._enter = enter
        await setup.set_clock(_now)
        assert panel.programmed == [] and panel.writes[:7] == ENTER + [ESC]
        digits = [key for key in panel.writes if 0x80 <= key <= 0x89]
        assert digits == (ENTER[1:]) * 2, "only the code, once per session"

    _run(panel, scenario)


def test_armed_or_refused_sends_no_change():
    for options, code in (({}, "not_disarmed"), ({"refuse": True}, "mode_refused")):
        panel = SimulatedPanel(**options)
        if not options:
            panel.state = ARMED

        async def scenario(unit, setup, stuck):
            await _fails(setup.set_clock(_now), code)
            assert panel.programmed == [] and panel.writes in ([], ENTER + [ESC])

        _run(panel, scenario)


def test_only_one_thing_at_a_time():
    panel = SimulatedPanel()

    async def scenario(unit, setup, stuck):
        first = asyncio.create_task(setup.set_clock(_now))
        await _until(lambda: setup.busy)
        await _fails(setup.set_clock(_now), "busy")
        await _fails(setup.read(), "busy")
        assert (await first).results == {"clock": "saved"}
        reading = asyncio.create_task(setup.read())
        await _until(lambda: setup.busy)
        await _fails(setup.set_clock(_now), "busy")
        await reading

    _run(panel, scenario)


def test_closing_while_typing_leaves_the_mode():
    panel = SimulatedPanel()

    async def scenario(unit, setup, stuck):
        caller = asyncio.create_task(setup.set_clock(_now))
        await _until(lambda: len(panel.writes) > 8)
        await asyncio.wait_for(setup.close(), 5)
        assert (await caller).results == {"clock": "unknown"}
        assert panel.state == DISARMED and stuck == [] and panel.writes.count(ENTER[0]) == 1

    _run(panel, scenario)


def test_rest_of_a_second_dump_is_not_taken_for_the_next_reading():
    panel = SimulatedPanel()

    async def scenario(unit, setup, stuck):
        await setup.read()
        original = panel._answer

        def twice(key):
            answer = original(key)
            return answer + answer[1:] if key == GET else answer

        panel._answer = twice
        assert (await _set(setup, {4: ScheduleSlot(1, 6, 0)})).results == {"4": "saved"}
        assert setup.snapshot.schedule[4] == ScheduleSlot(1, 6, 0)

    _run(panel, scenario)


@pytest.fixture
def clock_button(monkeypatch):
    monkeypatch.setattr(
        sys.modules["homeassistant.components.button"],
        "ButtonEntity",
        type("ButtonEntity", (), {}),
        raising=False,
    )
    monkeypatch.delitem(sys.modules, "custom_components.jablotron80.button", raising=False)
    return importlib.import_module("custom_components.jablotron80.button").JablotronSetClockButtonEntity


def test_clock_button_belongs_to_the_panel_and_is_disabled_by_default(clock_button):
    async def scenario(unit, setup, stuck):
        button = clock_button(unit, setup)
        assert button._attr_entity_registry_enabled_default is False
        assert button.device_info["identifiers"] == {("jablotron80", 0)} and button.name == "Set panel clock"
        assert button.unique_id != unit.central_device._id and "set_clock" in button.unique_id
        await button.async_press()

    panel = SimulatedPanel()
    _run(panel, scenario)
    assert len(panel.programmed) == 1


@pytest.mark.parametrize("options", [{"refuse": True}, {"refuse_writes": True}, {"ignore_esc": 99}])
def test_clock_button_reports_every_failure(clock_button, options):
    async def scenario(unit, setup, stuck):
        with pytest.raises(JablotronException):
            await clock_button(unit, setup).async_press()

    _run(SimulatedPanel(**options), scenario)

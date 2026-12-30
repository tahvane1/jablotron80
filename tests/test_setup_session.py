"""Reading the settings: enter maintenance mode once, read, and always leave it again."""

import asyncio
import logging
import time

import pytest

import custom_components.jablotron80.programming.session as session
from custom_components.jablotron80.programming.session import PanelSetup, SetupError
from setup_panel_sim import ARMED, DEFAULT_DUMP, DISARMED, MAINTENANCE, SimulatedPanel, running_unit

ENTER, GET, ESC = [0x8F, 0x80, 0x81, 0x82, 0x83, 0x84], 0x8A, 0x8E


@pytest.fixture(autouse=True)
def short_waits(monkeypatch):
    for name, value in {
        "IDLE_TIMEOUT": 0.5,
        "MODE_TIMEOUT": 0.3,
        "DUMP_TIMEOUT": 2.0,
        "LEAVE_TIMEOUT": 0.3,
        "POLL_INTERVAL": 0.005,
        "SEQUENCE_TIMEOUT": 5.0,
        "QUIET_TIME": 0.05,
        "CODE_PAUSE": 0.05,
    }.items():
        monkeypatch.setattr(session, name, value)


def _run(panel, scenario):
    async def main():
        async with running_unit(panel) as unit:
            stuck = []
            setup = PanelSetup(unit, lambda: stuck.append(True))
            await scenario(unit, setup, stuck)

    asyncio.run(asyncio.wait_for(main(), 20))


async def _fails(awaitable, code):
    with pytest.raises(SetupError) as error:
        await awaitable
    assert error.value.code == code
    assert "1234" not in str(error.value)


async def _until(condition):
    async def poll():
        while not condition():
            await asyncio.sleep(0.002)

    await asyncio.wait_for(poll(), 5)


def test_read_enters_reads_and_leaves():
    panel = SimulatedPanel()

    async def scenario(unit, setup, stuck):
        assert setup.snapshot is None and not setup.busy
        snapshot = await setup.read()
        assert panel.writes == ENTER + [GET, ESC] and panel.state == DISARMED
        assert snapshot is setup.snapshot and snapshot.settings["20"] == 3 and len(snapshot.settings) == 37
        assert snapshot.devices[5].serial == "04743821" and snapshot.read_at.tzinfo is not None
        assert snapshot.wired_inputs == 4 and stuck == [] and not setup.busy

    _run(panel, scenario)


def test_refused_code_is_sent_once():
    panel = SimulatedPanel(refuse=True)

    async def scenario(unit, setup, stuck):
        await _fails(setup.read(), "mode_refused")
        assert panel.writes == ENTER + [ESC] and stuck == [] and setup.snapshot is None

    _run(panel, scenario)


def test_fourth_read_after_three_refusals_sends_nothing():
    panel = SimulatedPanel(refuse=True)

    async def scenario(unit, setup, stuck):
        for _ in range(3):
            await _fails(setup.read(), "mode_refused")
        sent = len(panel.writes)
        await _fails(setup.read(), "too_many_refusals")
        assert len(panel.writes) == sent

    _run(panel, scenario)


def test_success_resets_the_refusal_count():
    panel = SimulatedPanel()

    async def scenario(unit, setup, stuck):
        for _ in range(2):
            for refuse in (True, True, False):
                panel.refuse = refuse
                if refuse:
                    await _fails(setup.read(), "mode_refused")
                else:
                    await setup.read()

    _run(panel, scenario)


def test_armed_panel_is_left_alone():
    panel = SimulatedPanel()
    panel.state = ARMED

    async def scenario(unit, setup, stuck):
        await _fails(setup.read(), "not_disarmed")
        assert panel.writes == [] and not unit.setup_active

    _run(panel, scenario)


def test_panel_in_a_mode_already_is_left_alone():
    # An installer may be working at the keypad.
    panel = SimulatedPanel()
    panel.state = MAINTENANCE

    async def scenario(unit, setup, stuck):
        await _fails(setup.read(), "not_disarmed")
        assert panel.writes == [] and panel.state == MAINTENANCE

    _run(panel, scenario)


def test_keypad_in_use_sends_nothing():
    panel = SimulatedPanel()

    async def scenario(unit, setup, stuck):
        panel.queue.append(b"\x81\xff")
        await _until(unit._connection.keypad_in_use)
        await _fails(setup.read(), "keypad_in_use")
        assert panel.writes == []

    _run(panel, scenario)


def test_disconnected_panel():
    panel = SimulatedPanel()

    async def scenario(unit, setup, stuck):
        unit._connection.is_connected = lambda: False
        await _fails(setup.read(), "panel_unavailable")
        assert panel.writes == []

    _run(panel, scenario)


def test_waiting_command_that_never_ends_is_reported_as_busy():
    panel = SimulatedPanel()

    async def scenario(unit, setup, stuck):
        unit._connection._send_cmd = object()
        original = type(unit).command_idle
        try:
            type(unit).command_idle = property(lambda self: False)
            await _fails(setup.read(), "busy")
        finally:
            type(unit).command_idle = original
        assert panel.writes == [] and not unit.setup_active

    _run(panel, scenario)


def test_lost_end_of_dump_still_leaves_the_mode():
    panel = SimulatedPanel()

    async def scenario(unit, setup, stuck):
        first = await setup.read()
        panel.dump = DEFAULT_DUMP[:-1]
        await _fails(setup.read(), "read_incomplete")
        assert panel.state == DISARMED and setup.snapshot is first and stuck == []

    _run(panel, scenario)


def test_esc_is_repeated_only_while_in_the_mode():
    panel = SimulatedPanel(ignore_esc=1)

    async def scenario(unit, setup, stuck):
        await setup.read()
        assert panel.writes == ENTER + [GET, ESC, ESC] and stuck == []

    _run(panel, scenario)


def test_stuck_panel_calls_on_stuck():
    panel = SimulatedPanel(ignore_esc=99)

    async def scenario(unit, setup, stuck):
        await _fails(setup.read(), "still_in_mode")
        assert panel.writes.count(ESC) == 3 and stuck == [True] and not unit.setup_active
        assert setup.snapshot.settings["20"] == 3, "what was read is complete and worth keeping"

    _run(panel, scenario)


def test_silent_panel_never_gets_the_code_later():
    panel = SimulatedPanel()

    async def scenario(unit, setup, stuck):
        panel.mute_after = 1
        with pytest.raises(SetupError):
            await setup.read()
        digits = [key for key in panel.writes if 0x80 <= key <= 0x89]
        panel.mute_after = None
        await asyncio.sleep(0.3)
        assert [key for key in panel.writes if 0x80 <= key <= 0x89] == digits == []

    _run(panel, scenario)


def test_two_readers_share_one_read():
    panel = SimulatedPanel()

    async def scenario(unit, setup, stuck):
        first, second = await asyncio.gather(setup.read(), setup.read())
        assert first is second and panel.writes == ENTER + [GET, ESC]

    _run(panel, scenario)


def test_cancelled_caller_does_not_leave_the_panel_in_the_mode():
    panel = SimulatedPanel()

    async def scenario(unit, setup, stuck):
        caller = asyncio.create_task(setup.read())
        await _until(lambda: panel.state == MAINTENANCE)
        caller.cancel()
        await asyncio.gather(caller, return_exceptions=True)
        assert setup.busy
        await _until(lambda: not setup.busy)
        assert panel.state == DISARMED and setup.snapshot is not None

    _run(panel, scenario)


def test_close_leaves_the_mode_at_once():
    panel = SimulatedPanel(dump=[])

    async def scenario(unit, setup, stuck):
        session.DUMP_TIMEOUT = 60.0
        caller = asyncio.create_task(setup.read())
        await _until(lambda: GET in panel.writes)
        await asyncio.wait_for(setup.close(), 5)
        await _fails(caller, "read_incomplete")
        assert panel.state == DISARMED and not setup.busy

    _run(panel, scenario)


def test_lost_answer_is_not_a_refused_code():
    # The packet loop stops at the first key without an answer, so the panel never saw a complete code.
    panel = SimulatedPanel(lost_answers=[4, 9, 14, 19])

    async def scenario(unit, setup, stuck):
        session.MODE_TIMEOUT = 60.0
        for _ in range(4):
            await _fails(setup.read(), "no_answer")
        assert panel.writes == (ENTER[:4] + [ESC]) * 4 and stuck == []
        assert (await setup.read()).settings

    _run(panel, scenario)


def test_lost_last_answer_does_not_matter():
    panel = SimulatedPanel(lost_answers=[6])

    async def scenario(unit, setup, stuck):
        assert (await setup.read()).settings and panel.writes == ENTER + [GET, ESC]

    _run(panel, scenario)


def test_panel_that_was_armed_meanwhile_gets_one_esc_and_no_warning():
    panel = SimulatedPanel(refuse=True)

    async def scenario(unit, setup, stuck):
        caller = asyncio.create_task(setup.read())
        await _until(lambda: len(panel.writes) == 6)
        panel.state = ARMED
        with pytest.raises(SetupError) as error:
            await caller
        assert error.value.code != "still_in_mode"
        assert panel.writes == ENTER + [ESC] and stuck == []

    _run(panel, scenario)


def test_stopping_home_assistant_leaves_the_mode_first():
    panel = SimulatedPanel(dump=[])

    async def scenario(unit, setup, stuck):
        session.DUMP_TIMEOUT = 60.0
        unit.before_stop = setup.close
        caller = asyncio.create_task(setup.read())
        await _until(lambda: GET in panel.writes)
        await asyncio.wait_for(unit._stop_with_home_assistant(None), 5)
        await _fails(caller, "read_incomplete")
        assert panel.state == DISARMED and unit._stop.is_set()

    _run(panel, scenario)


def test_slow_bus_after_a_lost_end_of_dump_still_gets_the_esc():
    # The packet loop looks for the end of the dump in up to 300 records. It must let go when we give up,
    # or no '#' is sent before the presses are used up.
    panel = SimulatedPanel(dump=[])

    async def scenario(unit, setup, stuck):
        original = panel.read_until
        panel.read_until = lambda terminator=b"\xff": (time.sleep(0.03), original(terminator))[1]
        session.DUMP_TIMEOUT, session.MODE_TIMEOUT = 0.3, 5.0
        await _fails(setup.read(), "read_incomplete")
        assert panel.writes == ENTER + [GET, ESC] and panel.state == DISARMED and stuck == []

    _run(panel, scenario)


def test_stale_disarmed_state_is_not_trusted():
    # The status in the central unit is processed later than it is received.
    panel = SimulatedPanel()

    async def scenario(unit, setup, stuck):
        async def ignore(*_):
            pass

        unit._process_state = ignore
        panel.state = ARMED
        await _until(lambda: unit.fresh_panel_state == ARMED)
        assert unit._last_state == DISARMED
        await _fails(setup.read(), "not_disarmed")
        assert panel.writes == []

    _run(panel, scenario)


def test_no_fresh_status_sends_nothing():
    panel = SimulatedPanel()

    async def scenario(unit, setup, stuck):
        panel.mute_after = 0
        await asyncio.sleep(0.05)
        unit._connection._panel_state = None
        await _fails(setup.read(), "panel_unavailable")
        assert panel.writes == []

    _run(panel, scenario)


def test_close_while_entering_counts_no_refusal():
    panel = SimulatedPanel(refuse=True)

    async def scenario(unit, setup, stuck):
        session.MODE_TIMEOUT = 60.0
        caller = asyncio.create_task(setup.read())
        await _until(lambda: len(panel.writes) >= 3)
        await asyncio.wait_for(setup.close(), 5)
        await _fails(caller, "read_incomplete")
        assert panel.writes[-1] == ESC and setup._refusals == 0

    _run(panel, scenario)


def test_warning_even_when_the_session_is_cancelled_while_leaving():
    panel = SimulatedPanel(ignore_esc=99)

    async def scenario(unit, setup, stuck):
        caller = asyncio.create_task(setup.read())
        await _until(lambda: ESC in panel.writes)
        setup._task.cancel()
        await asyncio.gather(caller, setup._task, return_exceptions=True)
        assert stuck == [True] and not unit.setup_active

    _run(panel, scenario)


@pytest.mark.parametrize("options", [{}, {"refuse": True}, {"ignore_esc": 99}])
def test_commands_are_accepted_again_after_success_and_after_failure(options):
    panel = SimulatedPanel(**options)

    async def scenario(unit, setup, stuck):
        await asyncio.gather(setup.read(), return_exceptions=True)
        assert unit.setup_active is False and unit.setup_record_listener is None

    _run(panel, scenario)


def test_no_pin_in_logs_or_errors(caplog):
    caplog.set_level(logging.DEBUG)

    async def scenario(unit, setup, stuck):
        await setup.read()

    _run(SimulatedPanel(), scenario)
    assert not [text for text in ("1234", "4321", "8080") if text in caplog.text]

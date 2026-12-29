"""What the setup page needs from the central unit: records, states, and that nothing else talks meanwhile."""

import asyncio

import pytest

import custom_components.jablotron80.jablotron as jablotron
from custom_components.jablotron80.errors import JablotronException
from setup_panel_sim import DISARMED, MAINTENANCE, SimulatedPanel, build_unit, rec, running_unit


async def _until(condition, timeout=3):
    async def poll():
        while not condition():
            await asyncio.sleep(0.005)

    await asyncio.wait_for(poll(), timeout)


def test_records_reach_the_listener_before_parsing(event_loop_for_setters):
    unit, seen = build_unit(), []
    record = rec(0xE6, 3, 0, 1)

    def listener(data):
        seen.append((data, unit.is_code_required_for_arm()))

    unit._process_settings(bytearray(record), "")  # no listener: as before
    assert unit.is_code_required_for_arm() is False
    unit.setup_record_listener = listener
    unit._process_settings(bytearray(rec(0xE6, 3, 0, 0)), "")
    assert seen == [(rec(0xE6, 3, 0, 0), False)] and unit.is_code_required_for_arm() is True
    unit._process_settings(bytearray(rec(0xE5, 0x0E, 1, 2, 3)), "")
    assert len(seen) == 1


def test_state_listener_gets_every_status():
    async def scenario():
        async with running_unit(SimulatedPanel()) as unit:
            seen = []
            unit.panel_state_listener = seen.append
            await unit._process_message(rec(0xED, 0x20, 0, 0, 1, 0, 0, 0))
            await unit._process_message(rec(0xED, 0x40, 0, 0, 1, 0, 0, 0))
            assert seen[:2] == [0x20, 0x40]

    asyncio.run(scenario())


def test_other_commands_are_refused_while_setup_is_active():
    async def scenario():
        jablotron._loop = asyncio.get_running_loop()
        unit = build_unit()
        unit.setup_active = True
        for attempt in (
            lambda: unit.arm("1234"),
            lambda: unit.arm("1234", "A"),
            lambda: unit.disarm("1234"),
            lambda: unit.send_keypress_sequence("*71234", b"\xa1"),
        ):
            with pytest.raises(JablotronException) as error:
                await attempt()
            assert "1234" not in str(error.value)
        assert unit.command_idle
        command = await unit.send_keypress_sequence("*01234", b"\xa1", from_setup=True)
        assert isinstance(command, jablotron.JablotronCommand) and not unit.command_idle

    asyncio.run(scenario())


def test_detector_query_waits_for_setup():
    async def scenario():
        jablotron._loop = asyncio.get_running_loop()
        unit = build_unit()
        unit.setup_active = True
        await unit._send_device_query(manual=True)
        await unit._send_device_query()
        assert unit.command_idle
        unit.setup_active = False
        await unit._send_device_query(manual=True)
        assert unit._connection._cmd_q.qsize() == 1

    asyncio.run(scenario())


def test_cancelled_command_is_never_written():
    async def scenario():
        panel = SimulatedPanel()
        async with running_unit(panel) as unit:
            cancelled = jablotron.JablotronCommand(name="a", code=b"\x81", accepted_prefix=b"\xa0\xff")
            cancelled.cancelled = True
            await unit._connection.add_command(cancelled)
            following = jablotron.JablotronCommand(name="b", code=b"\x82", accepted_prefix=b"\xa0\xff")
            await unit._connection.add_command(following)
            assert await asyncio.wait_for(cancelled.wait_for_confirmation(), 3) is False
            assert await asyncio.wait_for(following.wait_for_confirmation(), 3) is True
            assert panel.writes == [0x82]
            await _until(lambda: unit.command_idle)
            assert unit._connection._cmd_list == []

    asyncio.run(scenario())


def test_cancelling_stops_the_remaining_keys_of_a_command():
    async def scenario():
        panel = SimulatedPanel(mute_after=1)
        async with running_unit(panel) as unit:
            command = await unit.send_keypress_sequence("*01234", b"\xa1", max_retries=5)
            await _until(lambda: panel.writes)
            command.cancelled = True
            panel.mute_after = None
            await asyncio.wait_for(command.wait_for_confirmation(), 3)
            assert panel.writes == [0x8F]

    asyncio.run(scenario())


def test_fresh_state_is_unknown_after_a_key():
    async def scenario():
        panel = SimulatedPanel()
        async with running_unit(panel) as unit:
            assert unit.fresh_panel_state == DISARMED
            seen, original = [], panel.write

            def write(data):
                seen.append(unit.fresh_panel_state)
                original(data)

            panel.write = write
            await unit.send_keypress_sequence("*01234", b"\xa1", b"\xb8\xff")
            await _until(lambda: unit.fresh_panel_state == MAINTENANCE)
            assert seen == [None] * 6

    asyncio.run(scenario())

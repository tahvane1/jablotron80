"""One frame that cannot be processed must not take the frames read together with it down as well."""

import asyncio

import pytest

import custom_components.jablotron80.jablotron as jablotron
from custom_components.jablotron80.const import (
    CABLE_MODEL,
    CABLE_MODEL_JA80T,
    CONFIGURATION_PASSWORD,
    CONFIGURATION_SERIAL_PORT,
)


def _build_unit(hass=None):
    config = {
        CABLE_MODEL: CABLE_MODEL_JA80T,
        CONFIGURATION_SERIAL_PORT: "/dev/null",
        CONFIGURATION_PASSWORD: "1234",
    }
    return jablotron.JA80CentralUnit(hass=hass, config=config, options={})


def _frame(*body):
    """body + CRC + terminator"""
    return bytearray(body) + bytearray([jablotron.JablotronMessage.crc7(bytes(body) + b"\x00"), 0xFF])


IDLE = _frame(0xED, 0x40, 0, 0, 0x01, 0, 0, 0)
UNKNOWN_BEEP = bytearray(b"\xa6\xff")
CUT_OFF = bytearray(b"\xed\x40\x00\x00")  # reported in #132
# E6 06 01 d1 d0 reaction zone
UNKNOWN_REACTION = _frame(0xE6, 0x06, 0x01, 0, 5, 0x0A, 1)


def _setting(source=0x41, day=0x27, month=0x12):
    return _frame(0xE3, day, month, 0x18, 0x30, 0x08, source)


def _process(unit, *records):
    async def scenario():
        await unit._connection._forward_records(list(records))
        task = asyncio.create_task(unit.processing_loop())
        for _ in range(20):
            await asyncio.sleep(0)
        task.cancel()

    asyncio.get_event_loop().run_until_complete(scenario())


@pytest.mark.parametrize(
    "bad", [UNKNOWN_BEEP, CUT_OFF, UNKNOWN_REACTION], ids=["beep", "cut off", "reaction"]
)
def test_frames_after_a_bad_one_are_processed(event_loop_for_setters, bad):
    unit = _build_unit()
    _process(unit, bad, IDLE)
    assert unit._last_state == 0x40


def test_an_unexpected_error_costs_only_its_own_frame(event_loop_for_setters, monkeypatch, caplog):
    unit = _build_unit()

    def fail(data, packet_data):
        raise RuntimeError("1234")

    monkeypatch.setattr(unit, "_process_event", fail)
    _process(unit, _setting(), IDLE)
    assert unit._last_state == 0x40
    assert "RuntimeError" in caplog.text
    assert "1234" not in caplog.text  # exception texts may contain bus data


def test_unknown_beep_is_not_an_error(event_loop_for_setters):
    unit = _build_unit()
    event_loop_for_setters.run_until_complete(unit._process_message(UNKNOWN_BEEP))


def test_cut_off_frame_fails_the_crc_check():
    assert jablotron.JablotronMessage.check_crc(CUT_OFF) is False


def test_device_with_an_unknown_reaction_is_kept(event_loop_for_setters):
    unit = _build_unit()
    event_loop_for_setters.run_until_complete(unit._process_message(UNKNOWN_REACTION))
    assert unit.get_device(5).reaction == "Unknown (10)"


@pytest.mark.parametrize("day,month", [(0x00, 0x00), (0x31, 0x02), (0x1F, 0x12)])
def test_event_with_an_invalid_panel_clock_is_processed(event_loop_for_setters, day, month):
    unit = _build_unit()
    unit.get_code(1).name = "code 1"
    event_loop_for_setters.run_until_complete(unit._process_message(_setting(day=day, month=month)))
    assert unit._zones[3].status == "Arming"
    assert unit.central_device.last_event == "Setting, 65:code 1, unknown time"
    assert unit._panel_time.value is None

"""Event codes, status activities and the C5 frame that used to be logged as unknown (ERROR / WARN)."""

import asyncio
import logging

import pytest

import custom_components.jablotron80.jablotron as jablotron
from custom_components.jablotron80.const import (
    CABLE_MODEL,
    CABLE_MODEL_JA82T,
    CONFIGURATION_PASSWORD,
    CONFIGURATION_SERIAL_PORT,
)

Unit = jablotron.JA80CentralUnit

# codes with their own branch in _process_event; the name table must not shadow any of them
HANDLED = {
    0x01,
    0x02,
    0x03,
    0x04,
    0x05,
    0x06,
    0x07,
    0x08,
    0x09,
    0x0C,
    0x0D,
    0x0E,
    0x0F,
    0x10,
    0x11,
    0x14,
    0x17,
}
HANDLED |= {0x1A, 0x1B, 0x21, 0x40, 0x41, 0x42, 0x44, 0x4E, 0x50, 0x51, 0x52, 0x5A, 0x5C, 0x5D, 0x5E, 0x5F}


def _build_unit():
    config = {
        CABLE_MODEL: CABLE_MODEL_JA82T,
        CONFIGURATION_SERIAL_PORT: "/dev/null",
        CONFIGURATION_PASSWORD: "1234",
    }
    return Unit(hass=None, config=config, options=None)


def _event(code, source=0x33):
    # E3 DD MM hh mm code source crc FF (the crc is not checked by _process_event)
    return bytearray([0xE3, 0x27, 0x12, 0x18, 0x30, code, source, 0x00, 0xFF])


def _state(activity, source=0x00, leds=0x01):
    return bytearray([0xED, 0x40, activity, source, leds, 0x08, 0x00, 0x00, 0x00, 0xFF])


def test_name_table_does_not_shadow_handled_codes():
    assert not HANDLED & set(Unit.OTHER_EVENT_NAMES)
    assert Unit.OTHER_EVENTS_WARN <= set(Unit.OTHER_EVENT_NAMES)


@pytest.mark.parametrize("code", sorted(Unit.OTHER_EVENT_NAMES))
def test_known_event_is_named_and_not_an_error(event_loop_for_setters, caplog, code):
    unit = _build_unit()
    with caplog.at_level(logging.DEBUG, logger=jablotron.LOGGER.name):
        unit._process_event(_event(code), "event")
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert unit.central_device.last_event.startswith(Unit.OTHER_EVENT_NAMES[code])
    warned = any(r.levelno == logging.WARNING for r in caplog.records)
    assert warned == (code in Unit.OTHER_EVENTS_WARN)


def test_unused_event_code_is_still_an_error(event_loop_for_setters, caplog):
    unit = _build_unit()
    with caplog.at_level(logging.DEBUG, logger=jablotron.LOGGER.name):
        unit._process_event(_event(0x30), "event")
    assert any(
        "Unknown timestamp event" in r.getMessage() for r in caplog.records if r.levelno == logging.ERROR
    )


@pytest.mark.parametrize(
    "activity, name",
    [
        (0x05, "Signal quality"),
        (0x0F, "Test error"),
        (0x11, "Annual check"),
        (0x15, "Engineer reset required"),
    ],
)
def test_activities_are_named(event_loop_for_setters, caplog, activity, name):
    unit = _build_unit()
    with caplog.at_level(logging.DEBUG, logger=jablotron.LOGGER.name):
        asyncio.get_event_loop().run_until_complete(unit._process_state(_state(activity), "state"))
    assert not any("Unknown Activity" in r.getMessage() for r in caplog.records)
    assert name in unit.statustext.message


def test_c5_frame_is_a_known_short_message(caplog):
    with caplog.at_level(logging.DEBUG, logger=jablotron.LOGGER.name):
        kind = jablotron.JablotronMessage.get_message_type_from_record(bytearray(b"\xc5\xff"), "c5 ff")
    assert kind == jablotron.JablotronMessage.TYPE_KEYPAD_CONTACT
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]

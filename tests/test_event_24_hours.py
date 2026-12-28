"""Event 0x17 ("24 hours", e.g. a panic or 24-hour zone alarm) used to raise TypeError.

The handler converted the source byte into a device object and passed that object to
``_activate_source()``, which expects the byte and compares it with 0x40.
"""

import pytest

import custom_components.jablotron80.jablotron as jablotron
from custom_components.jablotron80.const import (
    CABLE_MODEL,
    CABLE_MODEL_JA82T,
    CONFIGURATION_PASSWORD,
    CONFIGURATION_SERIAL_PORT,
)


def _build_unit():
    config = {
        CABLE_MODEL: CABLE_MODEL_JA82T,
        CONFIGURATION_SERIAL_PORT: "/dev/null",
        CONFIGURATION_PASSWORD: "1234",
    }
    return jablotron.JA80CentralUnit(hass=None, config=config, options=None)


def _event(code, source):
    # E3 DD MM hh mm code source crc FF (the crc is not checked by _process_event)
    return bytearray([0xE3, 0x27, 0x12, 0x18, 0x30, code, source, 0x00, 0xFF])


@pytest.mark.parametrize("source", [1, 5, 50])
def test_24_hour_alarm_from_a_device_activates_it(event_loop_for_setters, source):
    unit = _build_unit()
    unit._process_event(_event(0x17, source), "24h")
    assert unit.get_device(source).active
    assert unit.central_device.last_event.startswith("24 hours")


def test_24_hour_alarm_from_a_code(event_loop_for_setters):
    unit = _build_unit()
    unit._process_event(_event(0x17, 0x41), "24h")
    assert unit.get_code(1).active


def test_activate_source_with_a_code_byte(event_loop_for_setters):
    # _activate_source() passed the code object on to _activate_code(), which expects the byte.
    unit = _build_unit()
    unit._activate_source(0x41)
    assert unit.get_code(1).active

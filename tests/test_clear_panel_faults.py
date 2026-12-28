"""The "all clear" events must also clear what was reported for the control panel itself.

They only went through the registered devices, which the control panel (source 0x33) is not one of. Its tamper
and low-battery flags stayed on, and after a fault its entity stayed unavailable until a restart.
"""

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


PANEL = 0x33


def _event(unit, code, source=0x00):
    unit._process_event(_frame(0xE3, 0x27, 0x12, 0x18, 0x30, code, source), "")


@pytest.mark.parametrize("source", [PANEL, 5], ids=["panel", "unregistered device"])
@pytest.mark.parametrize(
    "fault,clear,attribute,normal",
    [
        (0x05, 0x50, "tampered", False),
        (0x07, 0x51, "available", True),
        (0x0E, 0x51, "available", True),
        (0x11, 0x52, "battery_low", False),
    ],
)
def test_all_clear_event(event_loop_for_setters, source, fault, clear, attribute, normal):
    unit = _build_unit()
    _event(unit, fault, source)
    assert getattr(unit.get_device(source), attribute) is not normal
    _event(unit, clear)
    assert getattr(unit.get_device(source), attribute) is normal


def test_backup_battery_ok_clears_the_backup_battery_fault(event_loop_for_setters):
    unit = _build_unit()
    _event(unit, 0x14, PANEL)
    assert unit.central_device.battery_low and unit.central_device.active
    _event(unit, 0x15, PANEL)
    assert not unit.central_device.battery_low and not unit.central_device.active
    assert unit.central_device.last_event.startswith("Backup battery O.K.")


def test_backup_battery_ok_leaves_detectors_alone(event_loop_for_setters):
    unit = _build_unit()
    _event(unit, 0x11, 5)
    _event(unit, 0x15, PANEL)
    assert unit.get_device(5).battery_low

"""Source bytes 0x34-0x3F, 0x7E and 0x7F are not devices or user codes (keypad, PGX/PGY, "no code", ...).

Before: every byte < 0x40 was turned into a device and every byte >= 0x40 into a code, so for example the
keypad's "Active output PGX" (source 0x3C) created and activated a non-existent device 60, and a codeless
set (source 0x3F) created device 63.
"""

import asyncio

import pytest

import custom_components.jablotron80.jablotron as jablotron
from custom_components.jablotron80.const import (
    CABLE_MODEL,
    CABLE_MODEL_JA82T,
    CONFIGURATION_PASSWORD,
    CONFIGURATION_SERIAL_PORT,
)

Unit = jablotron.JA80CentralUnit


def _build_unit():
    config = {
        CABLE_MODEL: CABLE_MODEL_JA82T,
        CONFIGURATION_SERIAL_PORT: "/dev/null",
        CONFIGURATION_PASSWORD: "1234",
    }
    return Unit(hass=None, config=config, options=None)


def _event(code, source):
    # E3 DD MM hh mm code source crc FF (the crc is not checked by _process_event)
    return bytearray([0xE3, 0x01, 0x01, 0x01, 0x06, code, source, 0x00, 0xFF])


def _state(status, activity, source, leds=0x30):
    return bytearray([0xED, status, activity, source, leds, 0x08, 0x00, 0x00, 0x00, 0xFF])


@pytest.mark.parametrize("source", sorted(Unit.NON_DEVICE_SOURCES))
def test_non_device_sources_resolve_to_nothing(event_loop_for_setters, source):
    unit = _build_unit()
    devices, codes = set(unit._devices), set(unit._codes)
    assert unit._get_source(source) is None
    assert unit._get_source_name(source) == Unit.NON_DEVICE_SOURCES[source]
    assert set(unit._devices) == devices and set(unit._codes) == codes


@pytest.mark.parametrize(
    "source, expected",
    [(0x3C, "PGX"), (0x3D, "PGY"), (0x3F, "No code"), (0x34, "Keypad"), (0x7F, "Service code")],
)
def test_names(source, expected, event_loop_for_setters):
    assert _build_unit()._get_source_name(source) == expected


def test_devices_codes_and_control_panel_still_resolve(event_loop_for_setters):
    unit = _build_unit()
    assert unit._get_source(0) is unit.central_device
    assert unit._get_source(0x33) is unit.central_device
    assert isinstance(unit._get_source(5), jablotron.JablotronDevice)
    assert isinstance(unit._get_source(0x32), jablotron.JablotronDevice)
    assert isinstance(unit._get_source(0x40), jablotron.JablotronCode)  # master code
    assert isinstance(unit._get_source(0x44), jablotron.JablotronCode)  # code 4


def test_active_output_pgx_does_not_create_a_device(event_loop_for_setters):
    unit = _build_unit()
    devices = set(unit._devices)
    asyncio.get_event_loop().run_until_complete(unit._process_state(_state(0x40, 0x12, 0x3C, leds=0x00), "pgx"))
    assert set(unit._devices) == devices
    assert unit._active_devices == {}


@pytest.mark.parametrize("code", [0x0C, 0x0D, 0x21])  # completely set without code, partial set A, A+B
def test_codeless_set_does_not_create_a_device_or_code(event_loop_for_setters, code):
    unit = _build_unit()
    devices, codes = set(unit._devices), set(unit._codes)
    unit._process_event(_event(code, 0x3F), "codeless")
    assert set(unit._devices) == devices and set(unit._codes) == codes
    assert "No code" in unit.central_device.last_event


@pytest.mark.parametrize(
    "code, source",
    [
        (0x07, 0x35),  # fault, communicator
        (0x51, 0x35),  # no fault in system, communicator
        (0x10, 0x34),  # control panel power O.K., keypad
        (0x5A, 0x3F),  # unconfirmed alarm without a device
        (0x05, 0x34),  # tamper, keypad
        (0x11, 0x34),  # low battery, keypad
    ],
)
def test_events_with_non_device_sources_are_handled(event_loop_for_setters, code, source):
    unit = _build_unit()
    devices = set(unit._devices)
    unit._process_event(_event(code, source), "event")
    assert set(unit._devices) == devices


def test_unconfirmed_alarm_state_with_non_device_source(event_loop_for_setters):
    unit = _build_unit()
    asyncio.get_event_loop().run_until_complete(unit._process_state(_state(0x40, 0x14, 0x3F), "unconfirmed"))
    assert unit._active_devices == {}


# --- who armed / disarmed: a non-device source must not leave the previous actor on the zone ---


@pytest.mark.parametrize(
    "event_code, source, expected",
    [
        (0x09, 0x7F, "Service code"),  # unsetting by the service code
        (0x09, 0x7E, "ARC code"),  # unsetting by the ARC code
        (0x4E, 0x7F, "Service code"),  # alarm cancelled by the service code
        (0x0C, 0x3F, "No code"),  # completely set without code
    ],
)
def test_zone_shows_the_actual_actor_not_the_previous_one(event_loop_for_setters, event_code, source, expected):
    unit = _build_unit()
    unit._process_event(_event(0x08, 0x44), "set by code 4")
    zones = [z for z in unit._zones.values() if z is not None and z.enabled]  # disabled zones ignore calls
    assert zones and all("Code 4" in z.formatted_by for z in zones)
    unit._process_event(_event(event_code, source), "next action")
    assert all(z.formatted_by == expected for z in zones), [z.formatted_by for z in zones]


def test_zone_actor_for_devices_and_codes_is_unchanged(event_loop_for_setters):
    unit = _build_unit()
    assert unit._get_zone_actor(5) is unit._get_source(5)
    assert unit._get_zone_actor(0x44) is unit._get_source(0x44)
    assert unit._get_zone_actor(None) is None

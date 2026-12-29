"""Unloading a config entry must remove its entities and stop everything the central unit started.

The platforms were never unloaded, so Home Assistant refused to set them up again on a reload ("has already
been setup"): the entry was shown as loaded, but its entities stayed with the central unit that was shut down.
"""

import asyncio
import sys
from types import ModuleType, SimpleNamespace

import pytest

import custom_components.jablotron80 as integration
import custom_components.jablotron80.jablotron as jablotron
from custom_components.jablotron80.const import (
    CABLE_MODEL,
    CABLE_MODEL_JA80T,
    CONFIGURATION_PASSWORD,
    CONFIGURATION_SERIAL_PORT,
    DATA_JABLOTRON,
    DATA_MODE_WARNING,
    DATA_OPTIONS_UPDATE_UNSUBSCRIBER,
    DATA_PANEL_SETUP,
    DOMAIN,
)
from custom_components.jablotron80.programming.session import PanelSetup


@pytest.fixture(autouse=True)
def frontend(monkeypatch):
    module = ModuleType("custom_components.jablotron80.frontend")
    module.async_remove_panel = lambda hass: None
    monkeypatch.setitem(sys.modules, module.__name__, module)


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


class FakeHass:
    def __init__(self, unload_ok=True):
        self.data, self.unloaded = {}, []
        self.stop_listeners = []
        self.bus = self.config_entries = self
        self.unload_ok = unload_ok

    async def async_unload_platforms(self, entry, platforms):
        self.unloaded.append(list(platforms))
        return self.unload_ok

    def async_listen(self, event, callback):
        self.stop_listeners.append(callback)
        return lambda: self.stop_listeners.remove(callback)


class FakePort:
    def __init__(self):
        self.closed = False

    def read_until(self, terminator=b"\xff"):
        jablotron.time.sleep(0.001)
        return bytes(IDLE)

    def flush(self):
        pass

    def close(self):
        self.closed = True


class Entry:
    entry_id = "entry"


def _unload(unload_ok):
    async def scenario():
        hass = FakeHass(unload_ok)
        unit = _build_unit(hass)
        port = FakePort()

        async def connect():
            unit._connection._connection = port

        unit._connection.connect = connect
        before = asyncio.all_tasks()
        await unit.initialize()
        unsubscribed = []
        hass.data[DOMAIN] = {
            Entry.entry_id: {
                DATA_JABLOTRON: unit,
                DATA_PANEL_SETUP: PanelSetup(unit, lambda: None),
                DATA_MODE_WARNING: SimpleNamespace(close=lambda: None),
                DATA_OPTIONS_UPDATE_UNSUBSCRIBER: lambda: unsubscribed.append(True),
            }
        }
        result = await integration.async_unload_entry(hass, Entry())
        left = asyncio.all_tasks() - before
        port_closed = port.closed
        if not unload_ok:
            await unit.shutdown()
        return result, hass, port_closed, bool(unsubscribed), left

    return asyncio.run(scenario())


def test_unload_removes_platforms_and_stops_everything():
    result, hass, port_closed, unsubscribed, tasks_left = _unload(True)
    assert result is True
    assert hass.unloaded == [integration.PLATFORMS]
    assert port_closed and unsubscribed
    assert Entry.entry_id not in hass.data[DOMAIN]
    assert not tasks_left
    assert not hass.stop_listeners


def test_central_unit_keeps_running_when_a_platform_does_not_unload():
    result, hass, port_closed, unsubscribed, tasks_left = _unload(False)
    assert result is False
    assert Entry.entry_id in hass.data[DOMAIN]
    assert not port_closed and not unsubscribed and tasks_left


def test_shutdown_without_initialize_and_twice():
    async def scenario():
        unit = _build_unit()
        await unit.shutdown()
        await unit.shutdown()

    asyncio.run(scenario())

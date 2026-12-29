"""The contact wired to the IN input of a JA-80E keypad.

Recorded on a JA-80K: every opening puts one C5 FF on the bus, closing puts nothing. The panel gives no address, so
all keypads share one entity. It has to be an event: nothing tells when the door is closed again.
"""

import asyncio
import importlib
import sys
from types import SimpleNamespace

import pytest

import custom_components.jablotron80 as integration
import custom_components.jablotron80.jablotron as jablotron
from custom_components.jablotron80.const import (
    CABLE_MODEL,
    CABLE_MODEL_JA80T,
    CONFIGURATION_PASSWORD,
    CONFIGURATION_SERIAL_PORT,
    DATA_JABLOTRON,
    DOMAIN,
)

OPENED = b"\xc5\xff"
IDLE = bytes.fromhex("ed4000003000000060ff")


@pytest.fixture
def platform(monkeypatch):
    class EventEntity:
        def _trigger_event(self, event_type, event_attributes=None):
            assert event_type in self._attr_event_types
            self.events.append(event_type)

    monkeypatch.setattr(sys.modules["homeassistant.components.event"], "EventEntity", EventEntity, raising=False)
    monkeypatch.delitem(sys.modules, "custom_components.jablotron80.event", raising=False)
    return importlib.import_module("custom_components.jablotron80.event")


def _run(platform, scenario):
    async def main():
        jablotron._loop = asyncio.get_running_loop()
        config = {
            CABLE_MODEL: CABLE_MODEL_JA80T,
            CONFIGURATION_SERIAL_PORT: "/dev/null",
            CONFIGURATION_PASSWORD: "1234",
        }
        unit = jablotron.JA80CentralUnit(hass=None, config=config, options=None)
        added = []
        hass = SimpleNamespace(data={DOMAIN: {"entry": {DATA_JABLOTRON: unit}}})
        await platform.async_setup_entry(
            hass, SimpleNamespace(entry_id="entry"), lambda entities, *_: added.extend(entities)
        )
        (entity,) = added
        entity.events, entity.writes = [], 0

        def write():
            entity.writes += 1

        entity.async_write_ha_state = write
        entity.registry_entry = SimpleNamespace(name=None)
        await entity.async_added_to_hass()
        await scenario(unit, entity)

    asyncio.run(main())


def test_each_opening_fires_one_event(platform):
    async def scenario(unit, entity):
        for record in (IDLE, OPENED, IDLE, OPENED, IDLE):
            await unit._process_message(record)
        assert entity.events == ["opened", "opened"] and entity.writes == 2

    _run(platform, scenario)


def test_other_short_messages_fire_nothing(platform):
    async def scenario(unit, entity):
        for record in (b"\xc6\xff", b"\xb3\xff", b"\xba\xff"):
            await unit._process_message(record)
        assert entity.events == []

    _run(platform, scenario)


def test_connection_refresh_updates_the_entity_without_an_event(platform):
    async def scenario(unit, entity):
        await unit._refresh_all_entities()
        assert entity.events == [] and entity.writes == 1

    _run(platform, scenario)


def test_removed_entity_gets_no_more_events(platform):
    async def scenario(unit, entity):
        await entity.async_will_remove_from_hass()
        await unit._process_message(OPENED)
        assert entity.events == [] and entity.writes == 0

    _run(platform, scenario)


def test_entity_is_off_until_the_user_wants_it(platform):
    async def scenario(unit, entity):
        assert entity._attr_entity_registry_enabled_default is False
        assert entity.name == "JA-80K Keypad door contact"
        assert entity.unique_id == "jablotron80./dev/null.JablotronKeypadContact.1"

    _run(platform, scenario)


def test_platform_is_loaded():
    assert "event" in integration.PLATFORMS

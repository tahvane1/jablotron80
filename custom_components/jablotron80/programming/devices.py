"""Which of the panel's devices exist in Home Assistant, and how they are stored in the config entry."""

from typing import Any, Dict, List

from ..const import (
    CONFIGURATION_DEVICES,
    CONFIGURATION_NUMBER_OF_WIRED_DEVICES,
    DEVICE_CONTROL_PANEL,
    DEVICE_DOOR_OPENING_DETECTOR,
    DEVICE_EMPTY,
    DEVICE_KEY_FOB,
    DEVICE_KEYPAD,
    DEVICE_MOTION_DETECTOR,
    DEVICE_OTHER,
    DEVICE_SIREN_INDOOR,
    DEVICE_SIREN_OUTDOOR,
    DEVICE_SMOKE_DETECTOR,
    DEVICES,
    DOMAIN,
    MANUFACTURER,
)
from ..jablotron import JA80CentralUnit, JablotronConstants, JablotronDevice, wireless_model
from .snapshot import PanelSnapshot

# "Empty" means that a device is not added at all.
DEVICE_TYPES = {value: text for value, text in DEVICES.items() if value != DEVICE_EMPTY}


def default_type(device: JablotronDevice) -> str:
    """The most likely type, or DEVICE_EMPTY for an address that is switched off in the panel."""
    if device.is_keypad:
        return DEVICE_KEYPAD
    if device.reaction == JablotronConstants.REACTION_FIRE_ALARM:
        return DEVICE_SMOKE_DETECTOR
    if device.is_motion:
        return DEVICE_MOTION_DETECTOR
    if device.is_keyfob:
        return DEVICE_KEY_FOB
    if device.is_central_unit:
        return DEVICE_CONTROL_PANEL
    if device.is_outdoor_siren:
        return DEVICE_SIREN_OUTDOOR
    if device.is_indoor_siren:
        return DEVICE_SIREN_INDOOR
    if device.is_door:
        return DEVICE_DOOR_OPENING_DETECTOR
    if device.reaction == JablotronConstants.REACTION_OFF:
        return DEVICE_EMPTY
    return DEVICE_OTHER


def device_config(device: JablotronDevice) -> Dict[str, Any]:
    """What the config entry stores, apart from the name and the type, which the user chooses."""
    return {
        "serial_number": device.serial_number,
        "reaction": device.reaction,
        "zone": device.zone.id if device.zone is not None else "None",
        "model": device.model,
        "manufacturer": device.manufacturer,
    }


def number_of_wired_inputs(cu: JA80CentralUnit, snapshot: PanelSnapshot) -> int:
    return snapshot.wired_inputs if snapshot.wired_inputs is not None else cu._max_number_of_wired_devices


def panel_devices(cu: JA80CentralUnit, snapshot: PanelSnapshot) -> List[JablotronDevice]:
    """Wired inputs and enrolled wireless devices. An address that got lost on the way is left out."""
    devices = []
    for position, item in sorted(snapshot.devices.items()):
        if item.serial is None or (not item.serial and position > number_of_wired_inputs(cu, snapshot)):
            continue
        device = JablotronDevice(position)
        if item.serial:
            device.serial_number = item.serial
            device.model = wireless_model(item.serial)
            device.manufacturer = MANUFACTURER
        else:
            device.model = "wired"
        if item.reaction is not None:
            device.reaction = item.reaction
        if item.section is not None:
            device.zone = cu.get_zone(item.section)
        devices.append(device)
    return devices


def configured_devices(config: Dict[str, Any]) -> Dict[int, Dict[str, Any]]:
    # The keys become strings when Home Assistant stores the entry.
    return {int(key): value for key, value in config.get(CONFIGURATION_DEVICES, {}).items()}


def changed_config(cu: JA80CentralUnit, snapshot: PanelSnapshot, config, chosen: Dict[int, Dict[str, str]]):
    """New data of the config entry with exactly the chosen devices ({address: {"name", "type"}})."""
    old = configured_devices(config)
    known = {device.id: device_config(device) for device in panel_devices(cu, snapshot)}
    return {
        **config,
        CONFIGURATION_NUMBER_OF_WIRED_DEVICES: number_of_wired_inputs(cu, snapshot),
        CONFIGURATION_DEVICES: {
            # What the panel reports is up to date; otherwise keep what is stored.
            str(position): {**old.get(position, {}), **known.get(position, {}), **choice}
            for position, choice in sorted(chosen.items())
        },
    }


def forget_devices(hass, entry_id: str, positions) -> None:
    """Remove devices that the user took out, together with their entities."""
    from homeassistant.helpers import device_registry as dr, entity_registry as er

    devices, entities = dr.async_get(hass), er.async_get(hass)
    identifiers = {(DOMAIN, position) for position in positions}
    for device in list(dr.async_entries_for_config_entry(devices, entry_id)):
        if not identifiers & device.identifiers:
            continue
        for entity in er.async_entries_for_device(entities, device.id, include_disabled_entities=True):
            if entity.config_entry_id == entry_id:
                entities.async_remove(entity.entity_id)
        # Two installations use the same identifiers. Before Home Assistant 2026.10 they can share a device.
        owner = getattr(device, "config_entry_id", None)
        if owner == entry_id or owner is None and set(device.config_entries) == {entry_id}:
            devices.async_remove_device(device.id)

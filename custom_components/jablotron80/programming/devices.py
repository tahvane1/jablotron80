"""Which of the panel's devices and codes exist in Home Assistant, and how they are stored in the config entry."""

from typing import Any, Dict, List, Optional

from ..const import (
    CONFIGURATION_CENTRAL_SETTINGS,
    CONFIGURATION_CODES,
    CONFIGURATION_DEVICES,
    CONFIGURATION_NUMBER_OF_WIRED_DEVICES,
    DEVICE_CONFIGURATION_REQUIRE_CODE_TO_ARM,
    DEVICE_CONFIGURATION_SYSTEM_MODE,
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
from ..credentials import decoded_config, prepare_config
from ..jablotron import JA80CentralUnit, JablotronCode, JablotronConstants, JablotronDevice, wireless_model
from .snapshot import MAX_POSITION, PanelSnapshot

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


def _reported(device: JablotronDevice) -> Dict[str, Any]:
    """Only what was received. The rest must not replace what is stored."""
    config = device_config(device)
    if device.reaction is None:
        del config["reaction"]
    if device.zone is None:
        del config["zone"]
    return config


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
        if item.section in (1, 2, 3):
            device.zone = cu.get_zone(item.section)
        devices.append(device)
    return devices


def _positions(config: Dict[str, Any], key: str) -> Dict[int, Dict[str, Any]]:
    # The keys become strings when Home Assistant stores the entry.
    return {int(position): value for position, value in config.get(key, {}).items()}


def configured_devices(config: Dict[str, Any]) -> Dict[int, Dict[str, Any]]:
    return _positions(config, CONFIGURATION_DEVICES)


def configured_codes(config: Dict[str, Any]) -> Dict[int, Dict[str, Any]]:
    return _positions(config, CONFIGURATION_CODES)


def default_code_name(position: int) -> str:
    return f"code {position} user"


def refreshed_config(cu: JA80CentralUnit, snapshot: PanelSnapshot, config: Dict[str, Any]) -> Dict[str, Any]:
    """The entry's data with what the panel reports now. Otherwise it would be forgotten by a restart.

    Names and types are the user's, and nothing is added or removed. The codes come from the central unit,
    because a snapshot has none.
    """
    result = {**config, CONFIGURATION_NUMBER_OF_WIRED_DEVICES: number_of_wired_inputs(cu, snapshot)}
    if "30" in snapshot.settings and "66" in snapshot.settings:
        result[CONFIGURATION_CENTRAL_SETTINGS] = {
            DEVICE_CONFIGURATION_REQUIRE_CODE_TO_ARM: snapshot.settings["30"] != 1,
            DEVICE_CONFIGURATION_SYSTEM_MODE: cu.mode,
        }
    known = {device.id: _reported(device) for device in panel_devices(cu, snapshot)}
    if CONFIGURATION_DEVICES in config:
        result[CONFIGURATION_DEVICES] = {
            str(position): {**stored, **known.get(position, {})}
            for position, stored in configured_devices(config).items()
        }
    if CONFIGURATION_CODES in config:
        result[CONFIGURATION_CODES] = {
            str(position): {**stored, **_code_config(cu, snapshot, position)}
            for position, stored in configured_codes(config).items()
        }
    return result


def _code_config(cu: JA80CentralUnit, snapshot: PanelSnapshot, position: int) -> Dict[str, Any]:
    entry, code = snapshot.codes.get(position), cu._codes.get(position)
    if entry is None or entry.has_code is None or code is None:
        return {}  # got lost on the way, or it is the master and service code
    return {"reaction": code.reaction, "code1": code.code1, "code2": code.code2}


def changed_config(
    cu: JA80CentralUnit,
    snapshot: PanelSnapshot,
    config: Dict[str, Any],
    devices: Optional[Dict[int, Dict[str, str]]] = None,
    codes: Optional[Dict[int, Dict[str, str]]] = None,
) -> Dict[str, Any]:
    """New data of the entry with exactly the chosen devices ({address: {"name", "type"}}) and codes
    ({position: {"name"}}). None leaves them as they are. The master and service code always stay."""
    result = refreshed_config(cu, snapshot, config)
    if devices is not None:
        old = configured_devices(result)
        known = {device.id: device_config(device) for device in panel_devices(cu, snapshot)}
        result[CONFIGURATION_DEVICES] = {
            # What was stored is up to date already.
            str(position): {**known.get(position, {}), **old.get(position, {}), **choice}
            for position, choice in sorted(devices.items())
        }
    if codes is not None:
        old = configured_codes(result)
        result[CONFIGURATION_CODES] = {
            **{str(n): stored for n, stored in old.items() if not 1 <= n <= MAX_POSITION},
            **{
                str(position): {
                    **{"reaction": None, "code1": None, "code2": None},
                    **old.get(position, {}),
                    **_code_config(cu, snapshot, position),
                    **choice,
                }
                for position, choice in sorted(codes.items())
            },
        }
    return result


async def store_config(hass, entry, change) -> Dict[str, Any]:
    """Update the entry with change(data). The codes in it stay encrypted if the user wants that."""
    data = await hass.async_add_executor_job(decoded_config, entry.data, entry.entry_id)
    changed = change(data)
    if _with_text_keys(changed) != _with_text_keys(data):
        prepared = await hass.async_add_executor_job(prepare_config, changed, entry.entry_id, entry.options)
        hass.config_entries.async_update_entry(entry, data=prepared)
    return changed


def _with_text_keys(config: Dict[str, Any]) -> Dict[str, Any]:
    return {
        key: {str(position): item for position, item in value.items()} if isinstance(value, dict) else value
        for key, value in config.items()
    }


def given_names(hass, entry_id: str, cu: JA80CentralUnit) -> Dict[str, Dict[int, str]]:
    """Names that the user gave to devices and codes in Home Assistant, by position. The name of a device comes
    first; a code is no device, so there it is the name of its entity."""
    from homeassistant.helpers import device_registry as dr, entity_registry as er

    entities = er.async_get(hass)

    def name_of_entity(kind: str, position: int) -> Optional[str]:
        entity_id = entities.async_get_entity_id("binary_sensor", DOMAIN, _unique_id(cu, kind, position))
        entity = entities.async_get(entity_id) if entity_id is not None else None
        return entity.name if entity is not None else None

    devices = {n: name_of_entity(JablotronDevice.__name__, n) for n in configured_devices(cu._config)}
    for device in dr.async_entries_for_config_entry(dr.async_get(hass), entry_id):
        for domain, position in (item for item in device.identifiers if len(item) == 2):
            if domain == DOMAIN and position in devices and device.name_by_user:
                devices[position] = device.name_by_user
    codes = {n: name_of_entity(JablotronCode.__name__, n) for n in configured_codes(cu._config)}
    return {
        "devices": {n: name for n, name in devices.items() if name},
        "codes": {n: name for n, name in codes.items() if name},
    }


def _unique_id(cu: JA80CentralUnit, kind: str, position: int) -> str:
    return f"{DOMAIN}.{cu.serial_port}.{kind}.{position}"


def forget_codes(hass, cu: JA80CentralUnit, positions) -> None:
    """Remove the entities of codes that the user took out."""
    from homeassistant.helpers import entity_registry as er

    entities = er.async_get(hass)
    for position in positions:
        entity_id = entities.async_get_entity_id(
            "binary_sensor", DOMAIN, _unique_id(cu, JablotronCode.__name__, position)
        )
        if entity_id is not None:
            entities.async_remove(entity_id)


def forget_sections(hass, cu: JA80CentralUnit) -> None:
    """Remove the entities of sections that the system split does not have any more."""
    from homeassistant.helpers import entity_registry as er

    entities = er.async_get(hass)
    gone = []
    if cu.mode != JA80CentralUnit.SYSTEM_MODE_SPLIT:
        gone.append(("alarm_control_panel", "1"))  # the second alarm
    present = {zone._id for zone in cu.zones}
    gone.extend(("sensor", f"zone.{section}") for section in (1, 2, 3) if section not in present)
    for platform, name in gone:
        entity_id = entities.async_get_entity_id(platform, DOMAIN, f"{DOMAIN}.{cu.serial_port}.{name}")
        if entity_id is not None:
            entities.async_remove(entity_id)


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

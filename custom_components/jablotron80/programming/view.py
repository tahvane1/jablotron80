"""Turn a snapshot into plain values for the setup page."""

from typing import Any, Dict, List, Optional

from ..const import (
    CONFIGURATION_REQUIRE_CODE_TO_ARM,
    DEVICE_KEY_FOB,
    DEVICE_KEYPAD,
    DEVICE_SIREN_INDOOR,
    DEVICE_SIREN_OUTDOOR,
)
from ..jablotron import JA80CentralUnit
from .devices import (
    DEVICE_TYPES,
    configured_codes,
    configured_devices,
    default_code_name,
    default_type,
    panel_devices,
)
from .explain import has_sections, reaction_help, section_line, value_explanation
from .registry import (
    PG_CONTROL,
    REACTIONS,
    SETTINGS,
    SPLIT,
    schedule_action_text,
    schedule_choices,
    section_choices,
    section_text,
    setting_choices,
    setting_warning,
    value_text,
)
from .snapshot import MAX_POSITION, SCHEDULE_SLOTS, CodeSetup, DeviceSetup, PanelSnapshot


def _known(text: Optional[str], value: Optional[int]) -> Optional[str]:
    if value is None:
        return None
    return text if text is not None else f"Unknown ({value})"


def _reaction_and_section(item) -> Dict[str, Optional[str]]:
    return {
        "reaction_value": item.reaction,
        "section_value": item.section,
        "reaction": _known(REACTIONS.get(item.reaction), item.reaction),
        "section": _known(section_text(item.reaction, item.section), item.section),
    }


def _note(cu: JA80CentralUnit, record: str, value: Optional[int]) -> Optional[str]:
    """What a setting means for the options of the integration."""
    if record != "30" or value not in (0, 1):
        return None
    asks = (cu._options or {}).get(CONFIGURATION_REQUIRE_CODE_TO_ARM, True)
    if value == 1:
        return (
            "Home Assistant therefore does not ask for a code either, "
            'although "Require code to arm" is ticked in the integration\'s options.'
            if asks
            else None
        )
    if asks:
        return "Home Assistant asks for a code too."
    return (
        "This is the rule for the keypads. Home Assistant does not ask for a code: it enters the stored master code, "
        'because "Require code to arm" is not ticked in the integration\'s options.'
    )


# What a section (A, B, C) means, by system split
_DETECTORS = {
    0: ["armed together with everything"] * 3,
    1: ["armed with A, B and ABC", "armed with B and ABC", "armed only with ABC"],
    2: ["armed with section A", "armed with section B", "armed only while A and B are both armed"],
}
_KEY_FOBS = {
    0: ["arms and disarms everything"] * 3,
    1: ["arms A, or A and B; does not disarm"] * 2 + ["arms and disarms everything"],
    2: ["controls only section A", "controls only section B", "controls everything"],
}
_CODES = {
    0: ["controls everything"] * 3,
    1: ["controls everything"] * 3,
    2: ["controls only section A", "controls only section B", "controls everything"],
}
_ALARMS = {
    0: "one alarm, armed as a whole",
    1: "one alarm: arm home is A, arm night is A and B, arm away is everything",
    2: "two alarms, A with C and B with C",
}
_USES_SECTION = {"devices": (1, 5, 6, 7, 9), "codes": (1, 7, 9)}
_NO_SECTION = (DEVICE_KEYPAD, DEVICE_SIREN_INDOOR, DEVICE_SIREN_OUTDOOR)
_NAMES_IN_A_LINE = 10


def split_effects(data: Dict[str, Any], snapshot: PanelSnapshot) -> Dict[int, List[str]]:
    """What another system split would change, for every value but the present one. ``data`` comes from describe()."""
    now = snapshot.settings.get(SPLIT)
    if now not in _ALARMS:
        return {}

    def action(value: int, split: int) -> Optional[str]:
        return "not possible" if split == 0 and value in (3, 4) else schedule_action_text(value, split)

    def lines(new: int) -> List[str]:
        groups: Dict[tuple, List[str]] = {}
        for kind, what in (("devices", "Addresses"), ("codes", "Users")):
            for item in data[kind]:
                section = item["section_value"]
                if not item["in_panel"] or item["reaction_value"] not in _USES_SECTION[kind]:
                    continue
                if section not in (1, 2, 3) or item.get("type") in _NO_SECTION:
                    continue
                table = (
                    _CODES if kind == "codes" else _KEY_FOBS if item["type"] == DEVICE_KEY_FOB else _DETECTORS
                )
                change = what, table[now][section - 1], table[new][section - 1]
                groups.setdefault(change, []).append(f"{item['id']} ({item['name']})")
        found = []
        for (what, old_text, new_text), names in groups.items():
            if old_text != new_text:
                more = len(names) - _NAMES_IN_A_LINE
                listed = ", ".join(names[:_NAMES_IN_A_LINE]) + (f" and {more} more" if more > 0 else "")
                found.append(f"{what} {listed}: {old_text} → {new_text}")
        for slot, item in sorted(snapshot.schedule.items()):
            old_text, new_text = action(item.action, now), action(item.action, new)
            if item.action and old_text != new_text:
                found.append(f"Schedule at {item.hour:02d}:{item.minute:02d}: {old_text} → {new_text}")
        for record in ("23", "24"):
            value = snapshot.settings.get(record)
            if value is not None:
                old_text, new_text = (
                    value_text(record, value, {**snapshot.settings, SPLIT: split}) for split in (now, new)
                )
                if old_text != new_text:
                    found.append(f"{SETTINGS[record].name}: {old_text} → {new_text}")
        return [*found, f"Home Assistant: {_ALARMS[now]} → {_ALARMS[new]}"]

    return {value: lines(value) for value in _ALARMS if value != now}


def describe(cu: JA80CentralUnit, snapshot: PanelSnapshot) -> Dict[str, Any]:
    settings = []
    for record, definition in SETTINGS.items():
        value = snapshot.settings.get(record)
        settings.append(
            {
                "record": record,
                "group": definition.group,
                "name": definition.name,
                "about": definition.about,
                "value": value,
                "text": None if value is None else value_text(record, value, snapshot.settings),
                "note": _note(cu, record, value),
                "value_about": None if value is None else value_explanation(record, value, snapshot.settings),
                "choices": [
                    {
                        "value": choice,
                        "text": text,
                        "about": value_explanation(record, choice, snapshot.settings),
                        "warning": setting_warning(record, choice),
                    }
                    for choice, text in setting_choices(record, snapshot.settings).items()
                ],
            }
        )

    configured = configured_devices(cu._config)
    devices = []
    for device in panel_devices(cu, snapshot):
        stored = configured.pop(device.id, None)
        devices.append(
            {
                "id": device.id,
                "name": device.name if stored is None else cu.get_device(device.id).name,
                "type": default_type(device) if stored is None else stored["type"],
                "in_ha": stored is not None,
                "in_panel": True,
                "model": device.model or "",
                "serial": device.serial_number,
                **_reaction_and_section(snapshot.devices[device.id]),
            }
        )
    for position, stored in configured.items():
        # Removed from the panel, or its address got lost on the way: "missing" tells which.
        devices.append(
            {
                "id": position,
                "name": cu.get_device(position).name,
                "type": stored["type"],
                "in_ha": True,
                "in_panel": False,
                "model": stored["model"] or "",
                "serial": stored["serial_number"],
                "reaction_value": None,
                "section_value": None,
                "reaction": None,
                "section": None,
            }
        )
    devices.sort(key=lambda item: item["id"])

    configured = configured_codes(cu._config)
    codes = []
    for position in sorted({*snapshot.codes, *(n for n in configured if 1 <= n <= MAX_POSITION)}):
        item = snapshot.codes.get(position, CodeSetup())
        in_panel = bool(item.has_code or item.has_card)
        if not in_panel and position not in configured:
            continue
        known = cu._codes.get(position)
        codes.append(
            {
                "id": position,
                "name": (known and known.name) or default_code_name(position),
                "in_ha": position in configured,
                "in_panel": in_panel,
                "has_code": item.has_code,
                "has_card": item.has_card,
                **_reaction_and_section(item),
            }
        )

    positions = range(1, MAX_POSITION + 1)
    missing = {
        "schedule": [slot for slot in range(SCHEDULE_SLOTS) if slot not in snapshot.schedule],
        "devices": [n for n in positions if snapshot.devices.get(n, DeviceSetup()).serial is None],
        "codes": [n for n in positions if snapshot.codes.get(n, CodeSetup()).has_code is None],
    }

    split = snapshot.settings.get("66")
    return {
        "clock": snapshot.clock.isoformat(timespec="minutes") if snapshot.clock else None,
        "schedule_choices": [
            {"value": value, "text": text} for value, text in schedule_choices(split).items()
        ],
        "read_at": snapshot.read_at.isoformat() if snapshot.read_at else None,
        "wired_inputs": snapshot.wired_inputs,
        "settings": settings,
        "schedule": [
            {
                "slot": slot,
                "value": item.action,
                "action": _known(schedule_action_text(item.action, split), item.action),
                "time": f"{item.hour:02d}:{item.minute:02d}",
            }
            for slot, item in sorted(snapshot.schedule.items())
        ],
        "devices": devices,
        "reactions": [{"value": value, "text": text} for value, text in REACTIONS.items()],
        # for PG control the same digit selects the outputs
        "sections": [{"value": value, "text": text} for value, text in section_choices(1).items()],
        "outputs": [{"value": value, "text": text} for value, text in section_choices(PG_CONTROL).items()],
        "pg_control": PG_CONTROL,
        "has_sections": {kind: has_sections(kind, split) for kind in ("device", "code")},
        "section_lines": {kind: section_line(kind, split) for kind in ("device", "code")},
        "help": {kind: reaction_help(kind, split) for kind in ("device", "code")},
        "device_types": [{"value": value, "text": text} for value, text in DEVICE_TYPES.items()],
        "codes": codes,
        "missing": missing,
        "unrecognised": list(snapshot.unrecognised),
    }

"""Turn a snapshot into plain values for the setup page."""

from typing import Any, Dict, Optional

from ..const import CONFIGURATION_REQUIRE_CODE_TO_ARM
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

"""Turn a snapshot into plain values for the setup page."""

from typing import Any, Dict, Optional

from ..const import CONFIGURATION_REQUIRE_CODE_TO_ARM
from ..jablotron import JA80CentralUnit
from .registry import REACTIONS, SETTINGS, schedule_action_text, schedule_choices, section_text, value_text
from .snapshot import MAX_POSITION, SCHEDULE_SLOTS, CodeSetup, DeviceSetup, PanelSnapshot


def _known(text: Optional[str], value: Optional[int]) -> Optional[str]:
    if value is None:
        return None
    return text if text is not None else f"Unknown ({value})"


def _reaction_and_section(item) -> Dict[str, Optional[str]]:
    return {
        "reaction": _known(REACTIONS.get(item.reaction), item.reaction),
        "section": _known(section_text(item.reaction, item.section), item.section),
    }


def _note(cu: JA80CentralUnit, record: str, value: Optional[int]) -> Optional[str]:
    """What a setting means for the options of the integration."""
    if record == "30" and value == 1 and (cu._options or {}).get(CONFIGURATION_REQUIRE_CODE_TO_ARM, True):
        return (
            "Home Assistant therefore does not ask for a code either, "
            'although "Require code to arm" is ticked in the integration\'s options.'
        )
    return None


def describe(cu: JA80CentralUnit, snapshot: PanelSnapshot) -> Dict[str, Any]:
    settings = []
    for record, definition in SETTINGS.items():
        value = snapshot.settings.get(record)
        settings.append(
            {
                "record": record,
                "group": definition.group,
                "name": definition.name,
                "value": value,
                "text": None if value is None else value_text(record, value, snapshot.settings),
                "note": _note(cu, record, value),
            }
        )

    devices = []
    for position, item in sorted(snapshot.devices.items()):
        if item.serial is None or (not item.serial and position > cu._max_number_of_wired_devices):
            continue
        known = cu._devices.get(position)
        model = "wired" if not item.serial else (known and known.model) or ""
        if item.serial and model == "wired":
            model = ""  # the integration assumes that every low address is wired
        devices.append(
            {
                "id": position,
                "name": (known and known.name) or "",
                "model": model,
                "serial": item.serial or None,
                **_reaction_and_section(item),
            }
        )

    codes = []
    for position, item in sorted(snapshot.codes.items()):
        if not (item.has_code or item.has_card):
            continue
        known = cu._codes.get(position)
        codes.append(
            {
                "id": position,
                "name": (known and known.name) or "",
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
        "codes": codes,
        "missing": missing,
        "unrecognised": list(snapshot.unrecognised),
    }

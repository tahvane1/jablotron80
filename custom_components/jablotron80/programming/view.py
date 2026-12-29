"""Turn a snapshot into plain values for the setup page."""

from typing import Any, Dict, Optional

from ..jablotron import JA80CentralUnit
from .registry import REACTIONS, SCHEDULE_ACTIONS, SETTINGS, section_text, value_text
from .snapshot import PanelSnapshot


def _known(text: Optional[str], value: Optional[int]) -> Optional[str]:
    if value is None:
        return None
    return text if text is not None else f"Unknown ({value})"


def _reaction_and_section(item) -> Dict[str, Optional[str]]:
    return {
        "reaction": _known(REACTIONS.get(item.reaction), item.reaction),
        "section": _known(section_text(item.reaction, item.section), item.section),
    }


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
            }
        )

    devices = []
    for position, item in sorted(snapshot.devices.items()):
        if item.serial is None and position > cu._max_number_of_wired_devices:
            continue
        known = cu._devices.get(position)
        model = "wired" if item.serial is None else (known and known.model) or ""
        if item.serial is not None and model == "wired":
            model = ""  # the integration assumes that every low address is wired
        devices.append(
            {
                "id": position,
                "name": (known and known.name) or "",
                "model": model,
                "serial": item.serial,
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

    return {
        "read_at": snapshot.read_at.isoformat() if snapshot.read_at else None,
        "wired_inputs": snapshot.wired_inputs,
        "settings": settings,
        "schedule": [
            {
                "slot": slot,
                "action": _known(SCHEDULE_ACTIONS.get(item.action), item.action),
                "time": f"{item.hour:02d}:{item.minute:02d}",
            }
            for slot, item in sorted(snapshot.schedule.items())
            if item.action != 0
        ],
        "devices": devices,
        "codes": codes,
        "unrecognised": list(snapshot.unrecognised),
    }

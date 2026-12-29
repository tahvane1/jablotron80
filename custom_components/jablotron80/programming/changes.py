"""The key sequences of the installation manual, and how to see in a new reading whether they worked."""

from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple

from .registry import REACTIONS, SETTINGS, section_choices, setting_choices
from .snapshot import MAX_POSITION, DeviceSetup, PanelSnapshot, ScheduleSlot

NO_DEVICE = "00000000"


class ChangeNotPossible(Exception):
    """The value does not exist, or must not be set from here."""


@dataclass
class Change:
    keys: Callable[[], str]
    saved: Callable[[PanelSnapshot], Optional[bool]]  # None = cannot be seen in this reading
    # The value now. It is compared before writing, in case somebody changed it at a keypad.
    stored: Callable[[PanelSnapshot], Any] = lambda snapshot: None
    # Asked again with the reading right before writing.
    allowed: Callable[[PanelSnapshot], bool] = lambda snapshot: True


def _value_change(keys: str, stored: Callable[[PanelSnapshot], Any], value: Any) -> Change:
    def saved(snapshot: PanelSnapshot) -> Optional[bool]:
        found = stored(snapshot)
        return None if found is None else found == value

    return Change(lambda: keys, saved, stored)


def slot_change(number: int, slot: ScheduleSlot) -> Change:
    # "64 n 0" empties a slot and is complete without a time.
    keys = f"64{number}{slot.action}" + (f"{slot.hour:02d}{slot.minute:02d}" if slot.action else "")

    def saved(snapshot: PanelSnapshot) -> Optional[bool]:
        found = snapshot.schedule.get(number)
        return None if found is None else found == slot or found.action == 0 == slot.action

    return Change(lambda: keys, saved, lambda snapshot: snapshot.schedule.get(number))


def setting_change(base: PanelSnapshot, record: str, value: int) -> Change:
    if value not in setting_choices(record, base.settings):
        raise ChangeNotPossible
    return _value_change(f"{record}{value}", lambda snapshot: snapshot.settings.get(record), value)


def reaction_change(kind: str, position: int, reaction: int, section: int) -> Change:
    """``kind`` is "device" or "code"."""
    if (
        not 1 <= position <= MAX_POSITION
        or reaction not in REACTIONS
        or section not in section_choices(reaction)
    ):
        raise ChangeNotPossible

    def stored(snapshot: PanelSnapshot):
        item = (snapshot.devices if kind == "device" else snapshot.codes).get(position)
        return (
            None if item is None or None in (item.reaction, item.section) else (item.reaction, item.section)
        )

    prefix = "61" if kind == "device" else "62"
    return _value_change(f"{prefix}{position:02d}{reaction}{section}", stored, (reaction, section))


def enrol_change(base: PanelSnapshot, position: int, production_code: str) -> Change:
    """Enrol a wireless device at an empty address, or remove it (NO_DEVICE)."""

    def stored(snapshot: PanelSnapshot) -> Optional[str]:
        item = snapshot.devices.get(position)
        return None if item is None else item.serial

    if not 1 <= position <= MAX_POSITION or len(production_code) != 8 or not production_code.isdecimal():
        raise ChangeNotPossible
    if production_code == NO_DEVICE:
        if not stored(base):
            raise ChangeNotPossible
        return _value_change(f"60{position:02d}{NO_DEVICE}", stored, "")

    def allowed(snapshot: PanelSnapshot) -> bool:
        # The panel would move a device that it already has, and replace the one that is at this address. So it
        # must be known what is at every address.
        serials = [snapshot.devices.get(n, DeviceSetup()).serial for n in range(1, MAX_POSITION + 1)]
        return serials[position - 1] == "" and None not in serials and production_code not in serials

    if not allowed(base):
        raise ChangeNotPossible
    change = _value_change(f"60{position:02d}{production_code}", stored, production_code)
    change.allowed = allowed
    return change


def changed_by_accident(before: PanelSnapshot, after: PanelSnapshot, requested) -> List[str]:
    """Names of values that differ although nobody asked for it. ``requested`` holds names like "device:5"."""

    def values(snapshot: PanelSnapshot) -> Dict[str, Tuple[str, Any]]:
        found = {f"setting:{r}": (SETTINGS[r].name, value) for r, value in snapshot.settings.items()}
        found.update({str(n): (f"Schedule slot {n}", slot) for n, slot in snapshot.schedule.items()})
        found.update({f"device:{n}": (f"Address {n}", item) for n, item in snapshot.devices.items()})
        found.update({f"code:{n}": (f"Position {n}", item) for n, item in snapshot.codes.items()})
        return found

    # A new device brings its own reaction along.
    requested = {name.replace("enrol:", "device:") for name in requested}
    old, new = values(before), values(after)
    return [
        name
        for key, (name, value) in new.items()
        if key not in requested and key in old and _differs(old[key][1], value)
    ]


def _differs(old: Any, new: Any) -> bool:
    if not hasattr(old, "__dict__"):
        return old != new
    if isinstance(old, ScheduleSlot) and old.action == 0 == new.action:
        return False
    # None = got lost in one of the readings
    return any(
        None not in (vars(old)[name], value) and vars(old)[name] != value for name, value in vars(new).items()
    )

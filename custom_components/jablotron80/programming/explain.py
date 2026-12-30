"""Explanations of the values that can be chosen, in short from the JA-80K installation manual (MKE51801)."""

from typing import Any, Dict, List, Mapping, Optional

from .registry import OUTPUTS, REACTIONS, SECTIONS

_SWITCHED = {
    "23": "Home Assistant, *80 and *81 at the keypad, and codes, keyfobs or detectors with the reaction "
    '"PG control" switch it.',
    "24": "Home Assistant, *90 and *91 at the keypad, and codes, keyfobs or detectors with the reaction "
    '"PG control" switch it.',
}
_PULSE = {
    "23": 'It is on for 2 s after *8, or after a code, keyfob or detector with the reaction "PG control". '
    "E.g. for a door opener.",
    "24": 'It is on for 2 s after *9, or after a code, keyfob or detector with the reaction "PG control". '
    "E.g. for a door opener.",
}
_OUTPUT_UNSPLIT = {
    0: "On while A, B and C are all armed.",
    1: "On while at least one section is armed.",
    2: "On while A and B are armed but C is not, e.g. at night.",
    3: "On during a fire alarm.",
    4: "On during a panic alarm.",
    5: "On during an alarm of any kind.",
    6: "On while the mains power is missing.",
}
_OUTPUT_SPLIT = {
    0: "On during an alarm in section A.",
    1: "On during an alarm in section B.",
    2: "On during the entrance delay in section A.",
    3: "On during the entrance delay in section B.",
}
_OUTPUT_SPLIT_OWN = {
    "23": {
        4: "On while section A is armed.",
        5: "On during a panic alarm in section A.",
        6: "On during a fire alarm.",
    },
    "24": {
        4: "On while section B is armed.",
        5: "On during a panic alarm in section B.",
        6: "On while the mains power is missing.",
    },
}
# Only for settings whose own explanation does not say it already.
_VALUES = {
    "30": {
        0: "After A, B, ABC or *1 to *4, a code or card is needed.",
        1: "Everybody at a keypad can arm. Disarming still needs a code or card.",
    },
    "66": {
        0: "All intruder detectors are armed and disarmed together. Sections do nothing.",
        1: "For staying at home: arm only A, or A and B. Disarming always disarms everything.",
        2: "Two systems in one building, e.g. for two families. C is for shared rooms.",
    },
    "65": {
        0: "The normal exit and entrance delays apply.",
        1: "Every detector at the addresses 1 to 5, wired or wireless, is one. Use it only for doors.",
        2: "Every detector at the addresses 46 to 50 is one. Use it only for doors.",
    },
    "681": {
        0: "Every triggered tamper contact causes a tamper alarm, also one that stays triggered.",
        1: "A contact that stays triggered causes no alarm. One more that is triggered does.",
    },
}


def value_explanation(record: str, value: int, settings: Mapping[str, int]) -> Optional[str]:
    """What a value of a setting does, or None if its name says enough."""
    if record not in _SWITCHED:
        return _VALUES.get(record, {}).get(value)
    if value in (7, 8):
        return (_SWITCHED if value == 7 else _PULSE)[record]
    split = settings.get("66")
    if split in (0, 1):
        return _OUTPUT_UNSPLIT.get(value)
    return {**_OUTPUT_SPLIT, **_OUTPUT_SPLIT_OWN[record]}.get(value) if split == 2 else None


_PG_NEEDS = 'The output needs the function "Switched on and off" or "2-second pulse".'
_REACTIONS = {
    0: "It is ignored completely, including its tamper contact. For switching it off for some time.",
    1: "What the device is made for. A detector follows its own switches: instant, delayed or fire. A wired input is "
    "delayed. A keyfob arms with one button, disarms with the other, and both together cause a panic alarm.",
    2: "Causes a panic alarm, whether the system is armed or not.",
    3: "Causes a fire alarm, whether the system is armed or not.",
    4: "Causes an intruder alarm, whether the system is armed or not.",
    5: "For rooms behind the entrance. It is delayed if a delayed detector was triggered shortly before, otherwise "
    "it causes an alarm at once. During the exit delay it causes none.",
    6: "Causes an intruder alarm at once if its section is armed.",
    7: "Arms its section. It cannot disarm.",
    8: "Controls the output chosen next to it. A detector keeps its natural reaction too, but a keyfob cannot arm "
    "or disarm any more. " + _PG_NEEDS,
    9: "Arms and disarms its section in turn.",
}
_CODE_REACTIONS = {
    0: "The code and the card do not work. For blocking somebody for some time.",
    1: 'The normal choice. Arms and disarms in turn, like "Arm/disarm".',
    2: "Using it causes a panic alarm.",
    3: "Using it causes a fire alarm.",
    4: "Using it causes an intruder alarm, whether the system is armed or not.",
    5: "Meant for detectors. Using it can cause an intruder alarm.",
    6: "Meant for detectors. Using it can cause an intruder alarm.",
    7: "Arms its section. It cannot disarm.",
    8: "Switches the output chosen next to it. It cannot arm or disarm any more. " + _PG_NEEDS,
    9: "Arms and disarms its section in turn.",
}
_SECTIONS = {
    ("device", 1): {
        1: "Armed with the keys A, B and ABC.",
        2: "Armed with the keys B and ABC.",
        3: "Armed only with the key ABC, when everybody leaves.",
    },
    ("device", 2): {
        1: "Armed and disarmed together with section A.",
        2: "Armed and disarmed together with section B.",
        3: "For shared rooms. Armed only while A and B are both armed.",
    },
    ("code", 2): {
        1: "Arms and disarms only section A.",
        2: "Arms and disarms only section B.",
        3: "Arms and disarms the whole building.",
    },
}
_ALWAYS_ACTIVE = "This is only for intruder detectors. Fire, panic, tamper and 24-hour alarms work always."
_SECTION_NOTES = {
    ("device", 1): "This system uses partial arming. "
    + _ALWAYS_ACTIVE
    + " A keyfob in A or B arms A with one button, "
    "and A and B with the other. In C it arms everything with one button and disarms with the other.",
    ("device", 2): "This system is split. " + _ALWAYS_ACTIVE,
    ("code", 2): "This system is split.",
}
_UNKNOWN_SPLIT = "The meaning depends on the system split, which was not received. Read again."


def has_sections(kind: str, split: Optional[int]) -> bool:
    """Whether the section of a "device" or "code" does anything. Also true while the split is unknown."""
    return split not in ((0,) if kind == "device" else (0, 1))


_SECTION_LINES = {
    ("device", 0): "This system is not split, so devices have no section. Everything is armed together.",
    (
        "device",
        1,
    ): "Sections: A: armed with the keys A, B and ABC. B: armed with B and ABC. C: armed only with ABC.",
    ("device", 2): "Sections: A and B: armed separately. C: armed only while A and B are both armed.",
    ("code", 0): "This system is not split, so codes have no section. Every code controls all of it.",
    (
        "code",
        1,
    ): "This system uses partial arming, so codes have no section. Every code disarms everything, and arms everything "
    "if nothing was armed.",
    (
        "code",
        2,
    ): "Sections: A: controls only section A. B: controls only section B. C: controls the whole building.",
}


def section_line(kind: str, split: Optional[int]) -> str:
    """What the sections of a "device" or "code" mean in this system, in one line."""
    return _SECTION_LINES.get(
        (kind, split),
        "Sections: their meaning depends on the system split, which was not received. Read again.",
    )


def reaction_help(kind: str, split: Optional[int]) -> List[Dict[str, Any]]:
    """The lists for "device" or "code": what the reactions and the sections mean in this system."""

    def items(names: Mapping[int, str], explained: Mapping[int, str]) -> List[Dict[str, str]]:
        return [{"text": names[value], "about": about} for value, about in explained.items()]

    outputs = {
        1: "Controls the output PGX.",
        2: "Controls the output PGY.",
        3: "Controls both outputs.",
    }
    reactions = _REACTIONS if kind == "device" else _CODE_REACTIONS
    parts = [{"title": "Reaction", "note": None, "items": items(REACTIONS, reactions)}]
    if has_sections(kind, split):
        parts.append(
            {
                "title": "Section",
                "note": _SECTION_NOTES.get((kind, split), _UNKNOWN_SPLIT),
                "items": items(SECTIONS, _SECTIONS.get((kind, split), {})),
            }
        )
    else:
        for item in parts[0]["items"]:
            item["about"] = (
                item["about"]
                .replace("if its section is", "if the system is")
                .replace("its section", "everything")
            )
    parts.append(
        {"title": "Output, with the reaction PG control", "note": None, "items": items(OUTPUTS, outputs)}
    )
    return parts

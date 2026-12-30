"""Settings of the control panel: names and what their values mean (JA-80K installation manual, MKE51801).

A setting is identified by its programming sequence without the value: exit delay is programmed with ``20x``, so its
record is "20". The panel reports the settings under the same numbers.
"""

from dataclasses import dataclass, field
from typing import Dict, Mapping, Optional

ON_OFF = {0: "Off", 1: "On"}
_BOTH_MODES = {7: "Switched on and off", 8: "2-second pulse"}
_OUTPUT_UNSPLIT = {
    0: "Whole system armed",
    1: "Any section armed",
    2: "A and B armed, C not",
    3: "Fire alarm",
    4: "Panic alarm",
    5: "Any alarm",
    6: "Mains failure",
}
_OUTPUT_SPLIT = {
    0: "Alarm in A",
    1: "Alarm in B",
    2: "Entrance delay in A",
    3: "Entrance delay in B",
}
_OUTPUT_SPLIT_OWN = {
    "23": {4: "A armed", 5: "Panic in A", 6: "Fire alarm"},
    "24": {4: "B armed", 5: "Panic in B", 6: "Mains failure"},
}
# seconds per step
_DELAYS = {"20": 10, "21": 5}
_FINAL_DOOR_STEP = 30

REACTIONS = {
    0: "Off",
    1: "Natural",
    2: "Panic",
    3: "Fire",
    4: "24 hours",
    5: "Next delay",
    6: "Instant",
    7: "Arm",
    8: "PG control",
    9: "Arm/disarm",
}
PG_CONTROL = 8
SCHEDULE_ACTIONS = {
    0: "Nothing",
    1: "Arm all",
    2: "Disarm all",
    3: "Arm A",
    4: "Arm B",
    5: "Disarm A",
    6: "Disarm B",
}
# Partial arming: B includes A, and sections cannot be disarmed one by one.
_SCHEDULE_ACTIONS_PARTIAL = {**SCHEDULE_ACTIONS, 4: "Arm A and B", 5: "Disarm all", 6: "Disarm all"}
# actions to choose from, by system split
_SCHEDULE_CHOICES = {0: (0, 1, 2), 1: (0, 1, 2, 3, 4), 2: tuple(SCHEDULE_ACTIONS)}
SECTIONS = {1: "A", 2: "B", 3: "C"}
OUTPUTS = {1: "PGX", 2: "PGY", 3: "PGX and PGY"}


@dataclass(frozen=True)
class SettingDef:
    record: str
    group: str
    name: str
    about: str  # what the manual says, in short
    # empty when the meaning depends on other settings, see value_text()
    options: Mapping[int, str] = field(default_factory=lambda: ON_OFF)


def _definitions():
    group = "Delays and alarm"
    yield SettingDef(
        "20",
        group,
        "Exit delay",
        "Time to leave after arming, before delayed detectors can cause an alarm.",
        {},
    )
    yield SettingDef(
        "21",
        group,
        "Entrance delay",
        "Time to disarm after a delayed detector was triggered, before the alarm starts.",
        {},
    )
    yield SettingDef(
        "22",
        group,
        "Alarm length",
        "How long an alarm lasts, unless somebody ends it earlier. 10 s is meant for testing.",
        {0: "10 s", **{n: f"{n} min" for n in range(1, 9)}, 9: "15 min"},
    )
    yield SettingDef(
        "65",
        group,
        "Final-door detectors",
        "Detectors at the door used last, e.g. of a garage. The exit delay ends 5 s after this door "
        "closes. It counts in steps of 30 s, and so does the entrance delay that this door starts.",
        {0: "None", 1: "Addresses 1–5", 2: "Addresses 46–50"},
    )
    yield SettingDef(
        "32",
        group,
        "Alarm confirmation by a second detector",
        "Fewer false alarms: an intruder alarm needs a second detector within 40 minutes. The first one "
        "is only recorded. Fire, panic, tamper and 24-hour alarms need no confirmation.",
    )
    yield SettingDef(
        "691",
        group,
        "Indicate one alarm only",
        "While an intruder alarm is in progress, no further intruder alarms are reported. This limits the"
        " number of messages.",
    )

    group = "Arming"
    yield SettingDef(
        "30", group, "Arm without a code", "The keys A, B and ABC, and *1 to *4, work without a code or card."
    )
    yield SettingDef(
        "39",
        group,
        "Bypass must be approved with *",
        "If a detector is triggered while arming, e.g. by an open window, press * within 6 s to ignore "
        "it. If off, it is ignored without asking. A keyfob never asks.",
    )
    yield SettingDef(
        "31",
        group,
        "Show triggered detectors",
        "The keypad shows that detectors are triggered, e.g. by open doors or windows. The ? key lists "
        "them.",
    )
    yield SettingDef(
        "692",
        group,
        "Arm with the service code",
        "The installer can arm and disarm with the service code. Enable this only with the approval of "
        "the owner of the master code.",
    )
    yield SettingDef(
        "695",
        group,
        "Code and card",
        "For users who have both a code and a card: whether one of them is enough, or both are needed, in"
        " any order.",
        {0: "Code or card", 1: "Code and card"},
    )
    yield SettingDef(
        "66",
        group,
        "System split",
        "Unsplit: everything is armed together. Partial arming: A, A and B, or everything. Split: A and B"
        " are independent, and C is armed when both are.",
        {0: "Unsplit", 1: "Partial arming", 2: "Split"},
    )

    group = "Sounds"
    yield SettingDef(
        "33",
        group,
        "Exit delay beeps",
        "The keypad and the internal siren beep during the exit delay, faster in the last 5 s.",
    )
    yield SettingDef(
        "34",
        group,
        "Exit delay beeps, partial arming",
        "The same beeps when only a part is armed, e.g. with the A or B key.",
    )
    yield SettingDef(
        "35",
        group,
        "Entrance delay beeps",
        "The keypad and the internal siren beep during the entrance delay.",
    )
    yield SettingDef(
        "36",
        group,
        "Wired siren chirp when arming",
        "The siren wired to the IW terminal chirps: once for armed, twice for disarmed, three times for "
        "disarmed after an alarm, four times if arming failed.",
    )
    yield SettingDef(
        "37",
        group,
        "Sirens sound in every audible alarm",
        "If off, the sirens sound only when all sections are armed, so not while somebody is at home.",
    )
    yield SettingDef(
        "38",
        group,
        "Wireless sirens",
        "Whether wireless sirens sound in an alarm. The wired outputs are not affected.",
    )
    yield SettingDef(
        "684",
        group,
        "Audible tamper alarm when disarmed",
        "If off, tampering while the system is disarmed is silent, but still recorded and reported.",
    )
    yield SettingDef(
        "693", group, "Audible panic alarm", "If on, the sirens sound in a panic alarm. If off, it is silent."
    )
    yield SettingDef(
        "696",
        group,
        "Audible 24-hour alarm",
        'If on, the sirens sound when a detector with the reaction "24 hours" is triggered, whether the '
        "system is armed or not.",
    )

    group = "Outputs"
    yield SettingDef(
        "23",
        group,
        "PGX function",
        "What switches the output PGX. UC and AC modules receive it by radio too.",
        {},
    )
    yield SettingDef(
        "24",
        group,
        "PGY function",
        "What switches the output PGY. UC and AC modules receive it by radio too.",
        {},
    )
    yield SettingDef(
        "682",
        group,
        "PG control with *8 and *9",
        "*8 controls PGX and *9 controls PGY at the keypad, and so do the arrow keys. This works only if "
        "the output is switched on and off, or has a pulse.",
    )
    yield SettingDef(
        "685",
        group,
        "Record PG changes in memory",
        "Switching PGX and PGY is recorded in the event memory, e.g. when they open a door.",
    )

    group = "Radio"
    yield SettingDef(
        "26",
        group,
        "Radio interference indication",
        "Reports a fault if the radio is jammed for more than 30 s. Leave it off where interference is "
        "common, e.g. near a radar or TV transmitter.",
    )
    yield SettingDef(
        "27",
        group,
        "Radio supervision",
        "Reports a fault if the connection to a wireless device is lost. It is checked every 9 minutes.",
    )
    yield SettingDef(
        "694",
        group,
        "Receiver sensitivity",
        "Can extend the range of wireless devices, but only where there is no radio interference. "
        "Otherwise it reduces the range.",
        {0: "Normal", 1: "Higher"},
    )

    group = "System"
    yield SettingDef(
        "25",
        group,
        "Phone numbers editable in maintenance mode",
        "The owner of the master code can change the phone numbers for alarm messages. This needs a "
        "communicator in the panel.",
    )
    yield SettingDef(
        "28",
        group,
        "Reset jumper",
        "The jumper on the main board can reset the panel to factory settings. Without it, a forgotten "
        "service code means sending the panel to the manufacturer.",
    )
    yield SettingDef(
        "680",
        group,
        "Automatic summer time",
        "The panel moves its clock one hour forward on 31 March and back on 31 October.",
    )
    yield SettingDef(
        "681",
        group,
        "Permanently triggered tamper contacts",
        "If ignored, only another triggered tamper contact causes an alarm. Useful during installation, "
        "e.g. for a keypad that is not mounted yet.",
        {0: "Cause a tamper alarm", 1: "Ignored"},
    )
    yield SettingDef(
        "683",
        group,
        "Permanent status display",
        "The keypad shows the status all the time. If off, it stops at most 3 minutes after arming. A "
        "wireless keypad needs an external power supply for this.",
    )
    yield SettingDef(
        "686",
        group,
        "Engineer reset",
        "After a confirmed alarm the panel is blocked until the monitoring centre unlocks it. Only for "
        "systems that are connected to one.",
    )
    yield SettingDef(
        "687",
        group,
        "Social alarm",
        "Detects that nobody moves. The JA-80K manual does not describe it; the name comes from the OLink"
        " software.",
    )
    yield SettingDef(
        "690",
        group,
        "Yearly inspection reminder",
        "The keypad shows a reminder of the yearly inspection, 12 months after service mode was left.",
    )
    yield SettingDef(
        "697",
        group,
        "Service mode needs service and master code",
        "The installer cannot enter service mode alone: the master code or a user code is needed too.",
    )


SETTINGS = {item.record: item for item in _definitions()}


def value_text(record: str, value: int, settings: Mapping[str, int]) -> Optional[str]:
    """What a value means, or None if that is unknown. ``settings`` holds the other values that were received."""
    if record in _DELAYS:
        if not 1 <= value <= 9:
            return None
        text = f"{value * _DELAYS[record]} s"
        if settings.get("65"):
            text += f" ({value * _FINAL_DOOR_STEP} s with a final door)"
        return text
    if record in _OUTPUT_SPLIT_OWN:
        if value in _BOTH_MODES:
            return _BOTH_MODES[value]
        split = settings.get("66")
        if split in (0, 1):
            return _OUTPUT_UNSPLIT.get(value)
        if split == 2:
            return {**_OUTPUT_SPLIT, **_OUTPUT_SPLIT_OWN[record]}.get(value)
        return None
    return SETTINGS[record].options.get(value)


def schedule_action_text(action: int, split: Optional[int]) -> Optional[str]:
    return (_SCHEDULE_ACTIONS_PARTIAL if split in (0, 1) else SCHEDULE_ACTIONS).get(action)


def schedule_choices(split: Optional[int]) -> Dict[int, str]:
    """Actions that make sense with this system split. None are offered while the split is unknown."""
    return {action: schedule_action_text(action, split) for action in _SCHEDULE_CHOICES.get(split, ())}


# Shown, but not to be changed here: a wrong value can lock the panel.
_READ_ONLY = {"686", "687", "697"}
SPLIT = "66"  # is changed alone, because other values mean something else afterwards
_NO_VALUE_BELOW = {"28": 1}  # the reset jumper can only be switched on: it is the way back after a lost code

WARNINGS = {
    ("30", 0): "Home Assistant will need a code to arm.",
    (
        "695",
        1,
    ): "Home Assistant has no card, so it cannot arm or disarm for a user who has both a code and a card.",
    ("38", 0): "The wireless sirens stay silent in an alarm.",
    ("28", 1): "This cannot be switched off again here.",
}
_OUTPUT_WARNING = "This output may not follow the commands of Home Assistant any more."


def setting_choices(record: str, settings: Mapping[str, int]) -> Dict[int, str]:
    """Values that a setting can be changed to. Empty if it cannot be changed, or while that is unknown."""
    if record in _READ_ONLY:
        return {}
    texts = {
        value: value_text(record, value, settings) for value in range(_NO_VALUE_BELOW.get(record, 0), 10)
    }
    return {value: text for value, text in texts.items() if text is not None}


def setting_warning(record: str, value: int) -> Optional[str]:
    if record in _OUTPUT_SPLIT_OWN and value not in _BOTH_MODES:
        return _OUTPUT_WARNING
    return WARNINGS.get((record, value))


def section_choices(reaction: int) -> Dict[int, str]:
    return OUTPUTS if reaction == PG_CONTROL else SECTIONS


def section_text(reaction: int, section: int) -> Optional[str]:
    """The section of a device or code. For PG control the same digit selects the outputs."""
    return section_choices(reaction).get(section)

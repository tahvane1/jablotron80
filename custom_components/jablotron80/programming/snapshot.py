"""One reading of the control panel's settings, built from the E6 records it sends.

Codes are reduced to "is there one" here. Nothing in a snapshot may reveal a PIN or a card number.
"""

import asyncio
from dataclasses import dataclass
from datetime import datetime
from typing import Dict, List, Optional, Tuple

from .registry import SETTINGS

HEADER = 0xE6
CODE_TABLE = b"\xe6\x06\x03"
MAX_POSITION = 50
SCHEDULE_SLOTS = 10
EMPTY_DIGIT = 0x0F


@dataclass
class ScheduleSlot:
    action: int
    hour: int
    minute: int


@dataclass
class DeviceSetup:
    serial: Optional[str] = None  # "" = no wireless device at this address, None = not received
    reaction: Optional[int] = None
    section: Optional[int] = None


@dataclass
class CodeSetup:
    has_code: Optional[bool] = None
    has_card: Optional[bool] = None
    reaction: Optional[int] = None
    section: Optional[int] = None


def _number(digits: bytes) -> int:
    """Value of decimal digits sent one per byte. Raises ValueError if they are not digits."""
    value = 0
    for digit in digits:
        if digit > 9:
            raise ValueError("not a decimal digit")
        value = value * 10 + digit
    return value


def _position(digits: bytes) -> int:
    position = _number(digits)
    if not 1 <= position <= MAX_POSITION:
        raise ValueError("no such position")
    return position


def _serial(digits: bytes) -> str:
    if any(digit > 0x0F for digit in digits):
        raise ValueError("not a hexadecimal digit")
    if digits[:2] == bytes([EMPTY_DIGIT, EMPTY_DIGIT]):
        return ""
    return f"{int(''.join(f'{digit:x}' for digit in digits), 16):08d}"


class PanelSnapshot:

    def __init__(self, expected_code: Optional[Tuple[int, str]] = None) -> None:
        # (position, code) that was just programmed. Only whether it matches is kept, see code_matches.
        self._expected_code = expected_code
        self.code_matches: Optional[bool] = None
        self.settings: Dict[str, int] = {}
        self.schedule: Dict[int, ScheduleSlot] = {}
        self.devices: Dict[int, DeviceSetup] = {}
        self.codes: Dict[int, CodeSetup] = {}
        self.wired_inputs: Optional[int] = None
        self.clock: Optional[datetime] = None  # the panel's local time, without a time zone
        self.unrecognised: List[str] = []
        self.complete = asyncio.Event()
        self.read_at: Optional[datetime] = None

    def feed(self, record: bytes) -> None:
        """Take over one record whose CRC and length were already checked. Never raises."""
        body = bytes(record[:-2])
        if len(body) < 2 or body[0] != HEADER:
            return
        if bytes(record[:3]) == CODE_TABLE:
            try:
                self._code(body)
            except (ValueError, IndexError):
                pass  # Contains codes: neither keep nor show it.
            return
        try:
            known = self._parse(body)
        except (ValueError, IndexError):
            known = False
        if not known:
            self.unrecognised.append(body.hex(" "))
        if body[1] == 0x04:
            self.complete.set()

    def _setting(self, record: str, value: int) -> bool:
        if record not in SETTINGS:
            return False
        self.settings[record] = value
        return True

    def _parse(self, body: bytes) -> bool:
        kind = body[1]
        if kind == 0x04:
            # hh mm DD MM YY, the same digits that set the clock. It is the last record of the dump.
            if len(body) != 12:
                return False
            hour, minute, day, month, year = (_number(body[index : index + 2]) for index in range(2, 12, 2))
            self.clock = datetime(2000 + year, month, day, hour, minute)
            return True
        if kind == 0x02 and body[2] == 0x09:
            self.wired_inputs = _number(body[3:5])
            return True
        if kind in (0x02, 0x03):
            return self._setting(f"{kind}{body[2]}", body[3])
        if kind != 0x06:
            return False
        kind = body[2]
        if kind in (0x05, 0x06):
            return self._setting(f"6{kind}", body[3])
        if kind in (0x08, 0x09):
            return self._setting(f"6{kind}{body[3]}", body[4])
        if kind == 0x00:
            position, serial = _position(body[3:5]), _serial(body[5:11])
            self.devices.setdefault(position, DeviceSetup()).serial = serial
            return True
        if kind in (0x01, 0x02):
            position, reaction, section = _position(body[3:5]), body[5], body[6]
            entry = (
                self.devices.setdefault(position, DeviceSetup())
                if kind == 0x01
                else self.codes.setdefault(position, CodeSetup())
            )
            entry.reaction, entry.section = reaction, section
            return True
        if kind == 0x04:
            slot = _number(body[3:4])
            self.schedule[slot] = ScheduleSlot(body[4], _number(body[5:7]), _number(body[7:9]))
            return True
        return False

    def _code(self, body: bytes) -> None:
        if len(body) != 13:
            return
        position = _position(body[3:5])  # position 0 holds the master and the service code
        entry = self.codes.setdefault(position, CodeSetup())
        if self._expected_code is not None and self._expected_code[0] == position:
            self.code_matches = body[5:9] == bytes(int(digit) for digit in self._expected_code[1])
        entry.has_code = any(digit != EMPTY_DIGIT for digit in body[5:9])
        entry.has_card = any(digit != EMPTY_DIGIT for digit in body[9:13])

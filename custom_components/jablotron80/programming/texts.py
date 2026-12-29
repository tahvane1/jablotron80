"""Texts that the keypads show, stored in the control panel.

The frames come from disassembling OLink. On a real JA-80K the panel ignored the requests for its texts, but the
keypad answered E8 0D and took an EC 6g frame. The answers of a panel that stores texts were not seen yet:

    EC 40 0C g crc FF               request group g (0-7)
    EC 2g ii <text> [00] crc FF     one text for each position ii
    EC 00 00 .. crc FF              end of the group
    EC 6g ii <text> 00 crc FF       write one text, in service mode
    EC 00 xx .. crc FF              answer to a write: 0 when it was accepted, otherwise the text was refused

    E8 0D crc FF                    who is there? E5 <kind> <version> .. from the panel or a keypad

Not every panel stores the texts. The JA-80K manual says that they are only in the keypads, and OLink then writes the
same EC 6g frames without reading anything: the keypads take them from the bus, and nobody confirms them.

The number of a text is group x 100 + position: 5 is the name of device 5, 307 that of user 7.
"""

from collections import Counter
from datetime import datetime
import re
from typing import Dict, List, Optional

from ..jablotron import JablotronMessage

GROUPS = range(8)
MAX_LENGTH = 16  # a guess: the width of the keypad's display
_HEADER = 0xEC


# What the names of texts are for, when they cannot be read. Devices and users are added to these.
OTHER_TEXTS = {
    201: "Control panel",
    202: "Service code",
    204: "Communicator",
    205: "Keypad",
    206: "Code of the monitoring centre",
    300: "Master code",
    526: "PGX",
    527: "PGY",
    720: "Display when nothing else is shown",
}
IDENTIFY = bytes.fromhex("E80D22FF")


class TextNotPossible(Exception):
    pass


def frame(*body: int) -> bytes:
    """A complete frame with its checksum."""
    return bytes(body) + bytes([JablotronMessage.crc7(bytes(body) + b"\x00"), 0xFF])


def request(group: int) -> bytes:
    return frame(_HEADER, 0x40, 0x0C, group)


def write_frame(number: int, text: bytes) -> bytes:
    return frame(_HEADER, 0x60 + number // 100, number % 100, *text, 0)


def encode(text: str, old: str) -> bytes:
    """The bytes to write. A text may be as long as the one it replaces, and keep its unknown characters."""
    # what KeypadTexts shows for a byte that is not ASCII
    encoded = re.sub(rb"\\x([89a-f][0-9a-f])", lambda match: bytes.fromhex(match[1].decode()), _ascii(text))
    longest = max(MAX_LENGTH, len(re.sub(r"\\x[89a-f][0-9a-f]", "?", old)))
    if not encoded.strip() or len(encoded) > longest or b"\xff" in encoded or b"\\" in encoded:
        raise TextNotPossible
    return encoded


def _ascii(text: str) -> bytes:
    if not text.isascii() or not text.isprintable():
        raise TextNotPossible
    return text.rstrip().encode("ascii")


class KeypadTexts:

    def __init__(self) -> None:
        self.texts: Dict[int, str] = {}
        self.unrecognised: List[str] = []
        self.ended = False  # the end of the requested group, or the answer to a write, was received
        self.answer = 0  # its second byte
        self.read_at: Optional[datetime] = None
        self.received = 0
        self.missing: List[int] = []  # groups that did not arrive completely
        self.blind = False  # the panel does not send its texts, so they are only sent to the keypads
        self.others: Counter = (
            Counter()
        )  # kinds of the other records, to find out what a panel does differently
        self.identities: List[str] = []  # kind and version of who answered IDENTIFY

    def feed(self, record: bytes) -> None:
        if (
            record and record[0] != _HEADER and not 0x80 <= record[0] <= 0x8F
        ):  # never keys: they can be a code
            self.others[f"{record[0]:02x}"] += 1
        if len(record) < 4 or not JablotronMessage.check_crc(record):
            return
        if record[0] == 0xE5:
            self.identities.append(record[1:-2].hex(" "))
        if record[0] != _HEADER:
            return
        body = record[1:-2]
        if body[0] == 0x40 or 0x60 <= body[0] <= 0x67:
            return  # the cable repeats what we sent
        self.received += 1
        if body[0] == 0x00:
            self.ended, self.answer = True, body[1] if len(body) > 1 else 0
        elif 0x20 <= body[0] <= 0x27 and len(body) >= 2:
            text = body[2:].split(b"\x00", 1)[0]
            # The character set is not known yet, so other bytes stay visible as \\xNN.
            self.texts[(body[0] & 0x07) * 100 + body[1]] = text.decode("ascii", "backslashreplace").rstrip()
        else:
            self.unrecognised.append(record[:-2].hex(" "))

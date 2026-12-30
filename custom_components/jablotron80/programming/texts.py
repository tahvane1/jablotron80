"""Texts that the keypads show. A GSM or LAN communicator stores them too, and the keypads copy them.

The frames come from disassembling OLink, which reads texts only from a communicator. A real JA-80K without one ignored the
requests, but its keypad answered E8 0D and took an EC 6g frame. The answers of a communicator were not seen yet:

    EC 40 0C g crc FF               request group g (0-7)
    EC 2g ii <text> [00] crc FF     one text for each position ii
    EC 00 00 .. crc FF              end of the group
    EC 6g ii <text> 00 crc FF       write one text, in service mode
    EC 00 xx .. crc FF              answer to a write: 0 when it was accepted, otherwise the text was refused

    E8 0D crc FF                    who is there? E5 <kind> <version> .. from a communicator or a keypad

Without a communicator the texts are only in the keypads, which cannot be read. OLink then writes the same EC 6g frames
without reading anything: the keypads take them from the bus, and nobody confirms them.

Bytes from 0x80 have a meaning on the bus, so a character outside ASCII takes two or three bytes below that:

    U+0080 - U+03FF   0x10 + bits 7-9, then bits 0-6
    from U+0400       0x18 + bits 14-15, then bits 7-13, then bits 0-6

OLink sends the texts of all its languages like this, Cyrillic included. A real keypad showed Cyrillic letters correctly.

The number of a text is group x 100 + position: 5 is the name of device 5, 307 that of user 7.
"""

from collections import Counter
from datetime import datetime
from typing import Dict, List, Optional
import unicodedata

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
# Kinds of devices that OLink reads texts from: GSM (JA-80), LAN, GSM (JA-82). A telephone communicator (0f) and a keypad
# (12) are no such devices.
TEXT_COMMUNICATORS = {"0c", "0d", "11"}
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
    """The bytes to write. A text may be as long as the one it replaces."""
    text = unicodedata.normalize("NFC", text).rstrip()
    # A backslash is how decode shows a byte that it does not know.
    if not text.strip() or not text.isprintable() or "\\" in text or len(text) > max(MAX_LENGTH, len(old)):
        raise TextNotPossible
    return b"".join(_encode_character(ord(character)) for character in text)


def _encode_character(code: int) -> bytes:
    if code < 0x80:
        return bytes([code])
    # The few characters with a zero at the end could be taken for the end of the text.
    if code > 0xFFFF or not code & 0x7F:
        raise TextNotPossible
    if code < 0x400:
        return bytes([0x10 + (code >> 7), code & 0x7F])
    return bytes([0x18 + (code >> 14), (code >> 7) & 0x7F, code & 0x7F])


def decode(data: bytes) -> str:
    """The text up to the zero that ends it. Bytes that make no sense stay visible as \\xNN."""
    text, at = "", 0
    while at < len(data) and data[at]:
        lead, rest = data[at], data[at + 1 : at + (3 if data[at] & 0xFC == 0x18 else 2)]
        if 0x20 <= lead < 0x80:
            text += chr(lead)
            at += 1
            continue
        code = 0
        if 0x10 <= lead < 0x18 and len(rest) == 1:
            code = (lead & 0x07) << 7 | rest[0]
        elif 0x18 <= lead < 0x1C and len(rest) == 2:
            code = (lead & 0x03) << 14 | rest[0] << 7 | rest[1]
        if max(rest, default=0) < 0x80 and code >= 0x80 and chr(code).isprintable():
            text += chr(code)
            at += 1 + len(rest)
        else:
            text += f"\\x{lead:02x}"
            at += 1
    return text.rstrip()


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
        self.identities: List[str] = []  # kind and version of who is on the bus

    @property
    def nobody_has_texts(self) -> bool:
        """Devices told who they are, and none of them stores texts. If nobody did, this is not known."""
        kinds = {identity[:2] for identity in self.identities}
        return bool(kinds) and not kinds & TEXT_COMMUNICATORS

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
            self.texts[(body[0] & 0x07) * 100 + body[1]] = decode(body[2:])
        else:
            self.unrecognised.append(record[:-2].hex(" "))

"""Texts that the keypads show, stored in the control panel. Only reading.

The frames come from disassembling OLink and have not been seen on a real panel yet:

    EC 40 0C g crc FF               request group g (0-7)
    EC 2g ii <text> [00] crc FF     one text for each position ii
    EC 00 00 .. crc FF              end of the group

The number of a text is group x 100 + position: 5 is the name of device 5, 307 that of user 7.
"""

from typing import Dict, List

from ..jablotron import JablotronMessage

GROUPS = range(8)
_HEADER = 0xEC


def frame(*body: int) -> bytes:
    """A complete frame with its checksum."""
    return bytes(body) + bytes([JablotronMessage.crc7(bytes(body) + b"\x00"), 0xFF])


def request(group: int) -> bytes:
    return frame(_HEADER, 0x40, 0x0C, group)


class KeypadTexts:

    def __init__(self) -> None:
        self.texts: Dict[int, str] = {}
        self.unrecognised: List[str] = []
        self.ended = False  # the end of the requested group was received
        self.received = 0
        self.missing: List[int] = []  # groups that did not arrive completely

    def feed(self, record: bytes) -> None:
        if len(record) < 4 or record[0] != _HEADER or not JablotronMessage.check_crc(record):
            return
        self.received += 1
        body = record[1:-2]
        if body[0] == 0x00:
            self.ended = True
        elif 0x20 <= body[0] <= 0x27 and len(body) >= 2:
            text = body[2:].split(b"\x00", 1)[0]
            # The character set is not known yet, so other bytes stay visible as \\xNN.
            self.texts[(body[0] & 0x07) * 100 + body[1]] = text.decode("ascii", "backslashreplace").rstrip()
        else:
            self.unrecognised.append(record[:-2].hex(" "))

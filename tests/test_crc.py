"""Tests for the exact 7-bit frame CRC (JablotronMessage.crc7 / check_crc)."""

import pytest

from custom_components.jablotron80.jablotron import JablotronMessage

# Frames already recorded in this repository (crctest.py and the packet examples in jablotron.py comments).
REPO_FRAMES = """
e6 02 05 00 4c ff
e6 03 00 00 21 ff
e6 04 02 00 01 00 01 04 01 01 02 00 1d ff
e6 04 02 00 01 07 01 04 01 01 02 00 07 ff
e6 04 02 00 02 00 01 04 01 01 02 00 1b ff
e6 06 00 00 01 0f 0f 00 00 00 00 34 ff
e6 06 00 00 05 04 08 06 02 08 0d 02 ff
e6 06 01 00 01 01 01 2b ff
e6 06 01 03 06 01 03 2b ff
e6 06 01 03 07 01 03 67 ff
e6 06 01 03 08 01 03 29 ff
e6 06 01 03 09 01 03 65 ff
e6 06 02 00 01 01 01 39 ff
e6 06 03 00 00 01 02 03 04 08 00 08 00 01 ff
e6 06 04 00 00 00 00 00 00 43 ff
e6 06 05 00 3a ff
e6 06 06 00 44 ff
e6 06 08 00 01 41 ff
e6 06 09 00 00 4b ff
e7 09 04 14 06 42 3f 6c ff
ed 40 00 00 01 00 00 00 16 ff
ed 40 00 00 01 00 00 0a 26 ff
ed 40 00 00 01 00 00 14 76 ff
ed 40 00 00 01 00 00 1e 46 ff
ed 40 00 00 01 00 00 32 7b ff
ed 40 04 00 01 00 00 00 4b ff
ed 51 0c 00 09 00 00 00 05 ff
ed 51 0c 00 09 00 00 1e 55 ff
ef 42 00 00 00 00 00 00 00 1b ff
"""

# Recorded on a JA-80K over RS-485 (no key presses, no codes).
LIVE_FRAMES = """
ed 40 00 00 30 00 00 00 60 ff
ed 40 10 00 30 08 00 00 1d ff
ed 4b 0d 00 3e 0e 00 00 78 ff
ed 47 06 05 1e 3c 00 00 16 ff
ed 40 09 33 30 08 00 00 2c ff
ed 53 0c 00 3e 08 00 00 51 ff
e3 01 01 01 06 0d 3f 66 ff
e3 01 01 01 08 02 05 75 ff
e3 01 01 01 35 4e 40 0a ff
e8 02 0a ff
e8 0e 4b ff
"""


def _frames(text):
    return [bytes.fromhex(line) for line in text.strip().splitlines()]


ALL = _frames(REPO_FRAMES) + _frames(LIVE_FRAMES)


@pytest.mark.parametrize("frame", ALL, ids=lambda f: f.hex())
def test_recorded_frames_are_valid(frame):
    assert JablotronMessage.check_crc(frame)


@pytest.mark.parametrize("frame", ALL, ids=lambda f: f.hex())
def test_crc_byte_is_crc_of_body_plus_zero(frame):
    assert JablotronMessage.crc7(frame[:-2] + b"\x00") == frame[-2]


@pytest.mark.parametrize("frame", ALL, ids=lambda f: f.hex())
def test_exactly_one_crc_value_is_accepted(frame):
    body = frame[:-2]
    accepted = [c for c in range(0x80) if JablotronMessage.check_crc(body + bytes([c, 0xFF]))]
    assert accepted == [frame[-2]]


@pytest.mark.parametrize("frame", ALL, ids=lambda f: f.hex())
def test_every_single_bit_error_is_rejected(frame):
    for i in range(len(frame) - 1):  # every byte but the terminator
        for bit in range(7):  # bytes on the bus are 0x00..0x7F apart from the header
            broken = bytearray(frame)
            broken[i] ^= 1 << bit
            assert not JablotronMessage.check_crc(bytes(broken)), (i, bit)


@pytest.mark.parametrize(
    "frame",
    [
        # Accepted by the previous two-variant check (correct CRC XOR 0x23), wrong by the exact rule.
        "ed 40 00 00 01 00 00 00 35 ff",
        "e3 01 01 01 06 0d 3f 45 ff",
        "e6 06 06 00 67 ff",
    ],
)
def test_wrong_crc_accepted_by_the_old_check_is_rejected(frame):
    assert not JablotronMessage.check_crc(bytes.fromhex(frame))


def test_short_packets_have_no_crc():
    assert JablotronMessage.check_crc(b"\xc6\xff")
    assert JablotronMessage.check_crc(b"\xff")

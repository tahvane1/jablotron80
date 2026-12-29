"""The settings dump (E6 records) of the control panel, and that no code survives parsing it."""

from datetime import datetime

import pytest

from custom_components.jablotron80.jablotron import JablotronMessage
from custom_components.jablotron80.programming.snapshot import (
    CodeSetup,
    DeviceSetup,
    PanelSnapshot,
    ScheduleSlot,
)

F = 0x0F


def rec(*body):
    return bytes(body) + bytes([JablotronMessage.crc7(bytes(body) + b"\x00"), 0xFF])


def fed(*records):
    snapshot = PanelSnapshot()
    for record in records:
        snapshot.feed(record)
    return snapshot


def test_settings_follow_the_programming_sequence_numbers():
    snapshot = fed(
        rec(0xE6, 2, 1, 4),
        rec(0xE6, 3, 6, 1),
        rec(0xE6, 6, 5, 2),
        rec(0xE6, 6, 6, 0),
        rec(0xE6, 6, 8, 3, 1),
        rec(0xE6, 6, 9, 5, 0),
    )
    assert snapshot.settings == {"21": 4, "36": 1, "65": 2, "66": 0, "683": 1, "695": 0}
    assert snapshot.unrecognised == []


def test_missing_records_stay_missing():
    assert "20" not in fed(rec(0xE6, 2, 1, 4)).settings


def test_devices_and_schedule():
    snapshot = fed(
        rec(0xE6, 6, 0, 0, 5, 4, 8, 6, 2, 8, 0xD),
        rec(0xE6, 6, 1, 0, 5, 1, 3),
        rec(0xE6, 6, 0, 0, 6, F, F, 0, 0, 0, 0),
        rec(0xE6, 6, 4, 2, 1, 2, 2, 3, 0),
    )
    assert snapshot.devices[5] == DeviceSetup("04743821", 1, 3)
    assert snapshot.devices[6].serial == "", "an empty address differs from a lost record (None)"
    assert snapshot.schedule == {2: ScheduleSlot(1, 22, 30)}


def test_pins_are_reduced_to_yes_or_no():
    snapshot = fed(
        rec(0xE6, 6, 3, 0, 7, 4, 3, 2, 1, F, F, F, F),
        rec(0xE6, 6, 2, 0, 7, 9, 1),
        rec(0xE6, 6, 3, 0, 0, 1, 2, 3, 4, 8, 0, 8, 0),
    )
    assert snapshot.codes == {7: CodeSetup(True, False, 9, 1)}
    text = repr(vars(snapshot))
    assert "4, 3, 2, 1" not in text and "4321" not in text and "04 03 02 01" not in text
    assert snapshot.unrecognised == []


@pytest.mark.parametrize(
    "record", [rec(0xE6, 6, 3, 9, 9, 1, 2, 3, 4, 5, 6, 7, 8), b"\xe6\x06\x03\xff", b"\xe6", b"", b"\xe6\xff"]
)
def test_odd_records_do_not_raise_and_never_reveal_a_code(record):
    snapshot = fed(record)
    assert snapshot.unrecognised == [] and snapshot.codes == {}


@pytest.mark.parametrize(
    "record",
    [
        rec(0xE6, 6, 1, 9, 9, 1, 3),  # address 99
        rec(0xE6, 6, 0, 0, 5, 0x1F, 0, 0, 0, 0, 0),  # not a hex digit
        rec(0xE6, 6, 4, 2, 1, 2, 0x0A, 3, 0),  # not a decimal digit
        rec(0xE6, 6, 4, 0x0A, 1, 2, 2, 3, 0),  # slot 10
        rec(0xE6, 6, 8, 9, 1),  # there is no setting 689
    ],
)
def test_impossible_values_are_kept_as_unrecognised(record):
    snapshot = fed(record)
    assert snapshot.unrecognised == [record[:-2].hex(" ")]
    assert not (snapshot.settings or snapshot.schedule or snapshot.devices or snapshot.codes)


def test_number_of_wired_inputs():
    assert fed(rec(0xE6, 2, 9, 1, 4)).wired_inputs == 14 and fed().wired_inputs is None


def test_unknown_record_is_kept_for_the_trial_and_e604_ends_the_dump():
    snapshot = fed(rec(0xE6, 6, 7, 1, 4), rec(0xED, 0x40, 0, 0, 0x30, 0, 0, 0))
    assert snapshot.unrecognised == ["e6 06 07 01 04"] and not snapshot.complete.is_set()
    snapshot.feed(rec(0xE6, 4, 2, 0, 1, 0, 1, 4, 1, 1, 2, 0))
    assert snapshot.complete.is_set() and len(snapshot.unrecognised) == 1


def test_last_record_is_the_clock():
    # recorded from real panels, a few minutes apart
    for record, minute in (("e60402000100010401010200", 10), ("e60402000107010401010200", 17)):
        body = bytes.fromhex(record)
        assert fed(rec(*body)).clock == datetime(2020, 11, 14, 20, minute)


def test_impossible_clock_is_unrecognised_but_still_ends_the_dump():
    snapshot = fed(rec(0xE6, 4, 9, 9, 1, 0, 1, 4, 1, 1, 2, 0))
    assert snapshot.clock is None and snapshot.complete.is_set() and len(snapshot.unrecognised) == 1

"""Names and values of the control panel settings, taken from the JA-80K installation manual (MKE51801)."""

import pytest

from custom_components.jablotron80.programming.registry import (
    REACTIONS,
    SCHEDULE_ACTIONS,
    SETTINGS,
    section_text,
    value_text,
)


def test_every_setting_of_the_manual_is_present_once():
    expected = [*range(20, 29), *range(30, 40), 65, 66, *range(680, 688), *range(690, 698)]
    assert set(SETTINGS) == {str(n) for n in expected}
    assert all(key == item.record and item.name and item.group and 20 < len(item.about) < 250 for key, item in SETTINGS.items())


@pytest.mark.parametrize(
    "record,value,settings,text",
    [
        ("20", 3, {}, "30 s"),
        ("20", 3, {"65": 1}, "30 s (90 s with a final door)"),
        ("20", 0, {}, None),
        ("20", 10, {}, None),
        ("21", 4, {"65": 0}, "20 s"),
        ("21", 4, {"65": 2}, "20 s (120 s with a final door)"),
        ("22", 0, {}, "10 s"),
        ("22", 4, {}, "4 min"),
        ("22", 9, {}, "15 min"),
        ("23", 1, {"66": 0}, "Any section armed"),
        ("23", 1, {"66": 1}, "Any section armed"),
        ("23", 1, {"66": 2}, "Alarm in B"),
        ("23", 5, {"66": 2}, "Panic in A"),
        ("24", 5, {"66": 2}, "Panic in B"),
        ("23", 1, {}, None),
        ("23", 7, {}, "Switched on and off"),
        ("30", 1, {}, "On"),
        ("30", 0, {}, "Off"),
        ("30", 7, {}, None),
        ("681", 1, {}, "Ignored"),
        ("694", 1, {}, "Higher"),
        ("66", 2, {}, "Split"),
    ],
)
def test_value_text(record, value, settings, text):
    assert value_text(record, value, settings) == text


def test_reactions_and_schedule_actions():
    assert (REACTIONS[1], REACTIONS[9], len(REACTIONS)) == ("Natural", "Arm/disarm", 10)
    assert (SCHEDULE_ACTIONS[1], SCHEDULE_ACTIONS[6], len(SCHEDULE_ACTIONS)) == ("Arm all", "Disarm B", 7)


def test_section_means_output_for_pg_control():
    assert (section_text(1, 3), section_text(8, 3), section_text(1, 9)) == ("C", "PGX and PGY", None)

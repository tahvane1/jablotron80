"""Explanations of the values that can be chosen on the setup page."""

import pytest

from custom_components.jablotron80.programming.explain import has_sections, reaction_help, section_line, value_explanation
from custom_components.jablotron80.programming.registry import REACTIONS, SETTINGS, setting_choices, value_text


@pytest.mark.parametrize("split", [0, 1, 2])
@pytest.mark.parametrize("record", ["23", "24", "30", "65", "66", "681"])
def test_every_choice_is_explained(record, split):
    settings = {"66": split}
    choices = setting_choices(record, settings)
    assert choices and all(value_explanation(record, value, settings) for value in choices)


def test_no_explanation_for_an_unknown_value():
    for record in SETTINGS:
        for value in range(10):
            for settings in ({}, {"66": 0}, {"66": 2}):
                if value_text(record, value, settings) is None:
                    assert value_explanation(record, value, settings) is None


def test_outputs_have_their_own_keys_and_sections():
    assert "*80" in value_explanation("23", 7, {}) and "*90" in value_explanation("24", 7, {})
    assert "section A" in value_explanation("23", 4, {"66": 2}) and "section B" in value_explanation("24", 4, {"66": 2})


@pytest.mark.parametrize("kind", ["device", "code"])
def test_all_reactions_are_explained(kind):
    reactions, *_sections, outputs = reaction_help(kind, 0)
    assert [item["text"] for item in reactions["items"]] == list(REACTIONS.values())
    assert all(item["about"] for item in reactions["items"]) and len(outputs["items"]) == 3


@pytest.mark.parametrize(
    "kind, split, count, text",
    [
        ("device", 1, 3, "only with the key ABC"),
        ("device", 2, 3, "A and B are both armed"),
        ("code", 2, 3, "whole building"),
        ("device", None, 0, "not received"),
    ],
)
def test_sections_are_explained_for_the_split_of_this_system(kind, split, count, text):
    assert has_sections(kind, split) and section_line(kind, split).startswith("Sections: ")
    sections = reaction_help(kind, split)[1]
    assert sections["title"] == "Section" and len(sections["items"]) == count
    assert text in sections["note"] + " ".join(item["about"] for item in sections["items"])


@pytest.mark.parametrize("kind, split", [("device", 0), ("code", 0), ("code", 1)])
def test_sections_without_effect_are_not_mentioned_as_a_choice(kind, split):
    assert not has_sections(kind, split) and "have no section" in section_line(kind, split)
    parts = reaction_help(kind, split)
    assert len(parts) == 2 and "section" not in str(parts).lower()

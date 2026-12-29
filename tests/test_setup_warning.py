"""The warning that the panel was left in service or maintenance mode, where it does not protect the house."""

import json
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

COMPONENT = Path(__file__).parent.parent / "custom_components" / "jablotron80"
DISARMED, MAINTENANCE, SERVICE = 0x40, 0x20, 0x00


@pytest.fixture
def warning(monkeypatch):
    calls = []
    notification = ModuleType("homeassistant.components.persistent_notification")
    notification.async_create = lambda hass, message, title=None, notification_id=None: calls.append(
        ("notify", notification_id)
    )
    notification.async_dismiss = lambda hass, notification_id: calls.append(("dismiss", notification_id))
    issues = ModuleType("homeassistant.helpers.issue_registry")
    issues.IssueSeverity = SimpleNamespace(WARNING="warning")
    issues.async_create_issue = lambda hass, domain, issue_id, **kwargs: calls.append(("issue", issue_id, kwargs))
    issues.async_delete_issue = lambda hass, domain, issue_id: calls.append(("resolved", issue_id))
    monkeypatch.setitem(sys.modules, notification.__name__, notification)
    monkeypatch.setitem(sys.modules, issues.__name__, issues)
    monkeypatch.setattr(
        sys.modules["homeassistant.components"], "persistent_notification", notification, raising=False
    )
    monkeypatch.setattr(sys.modules["homeassistant.helpers"], "issue_registry", issues, raising=False)
    monkeypatch.delitem(sys.modules, "custom_components.jablotron80.programming.warning", raising=False)
    from custom_components.jablotron80.programming.warning import ModeWarning

    result = ModeWarning(object(), "abc")
    result.calls = calls
    result.names = lambda: [call[0] for call in calls]
    return result


@pytest.mark.parametrize("state", [MAINTENANCE, SERVICE])
def test_elevated_at_start_warns(warning, state):
    warning.panel_state(state)
    warning.panel_state(state)
    assert warning.names() == ["notify", "issue"]
    assert warning.calls[0][1] == "jablotron80_mode_abc" and warning.calls[1][1] == "panel_in_mode_abc"
    options = warning.calls[1][2]
    assert options["translation_key"] == "panel_in_mode" and options["is_fixable"] is False


def test_installer_entering_later_does_not_warn(warning):
    warning.panel_state(DISARMED)
    warning.calls.clear()
    for state in (SERVICE, SERVICE, DISARMED):
        warning.panel_state(state)
    assert warning.calls == []


def test_warning_disappears_when_the_mode_ends(warning):
    warning.panel_state(MAINTENANCE)
    warning.panel_state(DISARMED)
    warning.panel_state(DISARMED)
    assert warning.names() == ["notify", "issue", "dismiss", "resolved"]


def test_show_twice_creates_once_and_works_again_later(warning):
    warning.show()
    warning.show()
    assert warning.names() == ["notify", "issue"]
    warning.panel_state(DISARMED)
    warning.show()
    assert warning.names()[-2:] == ["notify", "issue"]


def test_show_after_a_session_is_removed_by_the_first_normal_state(warning):
    warning.panel_state(DISARMED)
    warning.calls.clear()
    warning.show()
    warning.panel_state(MAINTENANCE)
    assert "dismiss" not in warning.names()
    warning.panel_state(DISARMED)
    assert "dismiss" in warning.names()


def test_first_normal_state_removes_a_warning_from_before_a_reload(warning):
    # The warning outlives unloading, because the panel may still be in the mode.
    warning.panel_state(DISARMED)
    warning.panel_state(DISARMED)
    assert warning.names() == ["dismiss", "resolved"]


def test_armed_panel_ends_the_warning(warning):
    warning.show()
    warning.panel_state(0x43)
    assert warning.names()[-2:] == ["dismiss", "resolved"]


def test_clear_when_the_entry_is_removed(warning):
    warning.clear()
    assert warning.names() == ["dismiss", "resolved"]


def test_issue_text_exists_in_every_language():
    files = [COMPONENT / "strings.json", *sorted((COMPONENT / "translations").glob("*.json"))]
    assert len(files) == 4
    for file in files:
        text = json.loads(file.read_text(encoding="utf-8"))["issues"]["panel_in_mode"]
        assert set(text) == {"title", "description"} and "#" in text["description"], file.name

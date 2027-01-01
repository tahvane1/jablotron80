"""Adding the integration enters the master code once and says why it did not work.

Seen on a JA-80K: a refused code was entered three times per attempt, followed by 11 presses of the "read settings"
key and 11 of '#', and all the user got was "Could not read settings". After 10 wrong codes in a row the panel starts
a tamper alarm.
"""

import asyncio
import json
import time
from pathlib import Path

import pytest

import custom_components.jablotron80.jablotron as jablotron
from custom_components.jablotron80.errors import PanelReadError
from test_silent_panel import CONFIG, USER_INPUT, config_flow  # noqa: F401 (fixture)

DISARMED, ARMED, ALARM, MAINTENANCE, SERVICE = 0x40, 0x43, 0x44, 0x20, 0x00
ENTER, GET, ESC = [0x8F, 0x80, 0x81, 0x82, 0x83, 0x84], 0x8A, 0x8E


def _frame(*body):
    return bytes(body) + bytes([jablotron.JablotronMessage.crc7(bytes(body) + b"\x00"), 0xFF])


class Panel:
    """``mode``: what a correct entry leads to; None = the code is refused."""

    def __init__(self, mode=MAINTENANCE, state=DISARMED, lost_answers=()):
        self.mode, self.state, self.lost_answers = mode, state, set(lost_answers)
        self.writes, self.typed, self.queue = [], 0, []

    def write(self, data):
        self.writes.append(data[0])
        self.queue.append(bytes(data) + b"\xff")
        answer = self._answer(data[0])
        if len(self.writes) not in self.lost_answers:
            self.queue.extend(answer)

    def _answer(self, key):
        if key == ESC:
            self.typed = 0
            in_mode, self.state = self.state in (MAINTENANCE, SERVICE), self._after_esc()
            return [b"\xa1\xff" if in_mode else b"\xa4\xff"]
        if self.state in (MAINTENANCE, SERVICE):
            return [b"\xa1\xff", _frame(0xE6, 3, 0, 1), _frame(0xE6, 4, 2, 0, 1, 0, 1, 4, 1, 1, 2, 0)]
        self.typed += 1
        if self.typed < 6:
            return [b"\xa0\xff"]
        self.typed = 0
        if self.mode is None:
            return [b"\xa4\xff"]
        self.state = self.mode
        return [b"\xa1\xff", b"\xb8\xff"]

    def _after_esc(self):
        return DISARMED if self.state in (MAINTENANCE, SERVICE) else self.state

    def read_until(self, terminator=b"\xff"):
        time.sleep(0.0005)
        return self.queue.pop(0) if self.queue else _frame(0xED, self.state, 0, 0, 0x01, 0, 0, 0)

    def flush(self):
        pass

    def close(self):
        pass


@pytest.fixture(autouse=True)
def short_waits(monkeypatch):
    monkeypatch.setattr(jablotron, "MODE_STATUS_TIMEOUT_SECONDS", 0.3)


def _connect_to(panel, monkeypatch):
    async def connect(self):
        self._connection = panel

    monkeypatch.setattr(jablotron.JablotronConnectionSerial, "connect", connect)


def _read(panel, monkeypatch):
    _connect_to(panel, monkeypatch)

    async def scenario():
        unit = jablotron.JA80CentralUnit(None, CONFIG, None)
        await unit.initialize()
        try:
            return await unit.read_settings(), unit
        finally:
            await unit.shutdown()

    return asyncio.run(asyncio.wait_for(scenario(), 20))


def _fails(panel, monkeypatch, reason):
    with pytest.raises(PanelReadError) as error:
        _read(panel, monkeypatch)
    assert error.value.reason == reason and "1234" not in str(error.value)


def test_accepted_code_reads_and_leaves(monkeypatch):
    panel = Panel()
    result, unit = _read(panel, monkeypatch)
    assert result is True and panel.writes == ENTER + [GET, ESC] and panel.state == DISARMED
    assert unit.is_code_required_for_arm() is False


def test_refused_code_is_entered_once_and_nothing_else_is_tried(monkeypatch):
    panel = Panel(mode=None)
    _fails(panel, monkeypatch, "master_code_refused")
    assert panel.writes == ENTER + [ESC]


def test_lost_last_answer_is_settled_by_the_status(monkeypatch):
    panel = Panel(lost_answers=[6])
    assert _read(panel, monkeypatch)[0] is True and panel.writes == ENTER + [GET, ESC]


def test_lost_answer_in_between_is_not_a_refused_code(monkeypatch):
    panel = Panel(lost_answers=[4])
    _fails(panel, monkeypatch, "keys_not_answered")
    assert panel.writes == ENTER[:4] + [ESC]


def test_service_code_is_recognised_and_the_mode_left(monkeypatch):
    # Reading would work, but this code could never arm or disarm.
    panel = Panel(mode=SERVICE)
    _fails(panel, monkeypatch, "service_code")
    assert panel.writes == ENTER + [ESC] and panel.state == DISARMED


@pytest.mark.parametrize("state", [ARMED, ALARM])
def test_nothing_is_sent_unless_disarmed(monkeypatch, state):
    panel = Panel(state=state)
    _fails(panel, monkeypatch, "not_disarmed")
    assert panel.writes == []


def test_config_flow_shows_the_reason(config_flow, monkeypatch):  # noqa: F811
    _connect_to(Panel(mode=None), monkeypatch)
    result = asyncio.run(config_flow.async_step_user(USER_INPUT))
    assert result == {"type": "abort", "reason": "master_code_refused"}


@pytest.mark.parametrize("code", ["", "123", "12345", "12a4", "１２３４", " 1234"])
def test_malformed_code_never_reaches_the_panel(config_flow, monkeypatch, code):  # noqa: F811
    panel = Panel()
    _connect_to(panel, monkeypatch)
    monkeypatch.setattr(config_flow, "async_show_form", lambda **form: form, raising=False)
    result = asyncio.run(config_flow.async_step_user({**USER_INPUT, "password": code}))
    assert result["errors"] == {"password": "invalid_code"} and panel.writes == []


def test_every_reason_has_a_text_in_every_language():
    folder = Path(__file__).parent.parent / "custom_components" / "jablotron80"
    for file in [folder / "strings.json", *(folder / "translations").glob("*.json")]:
        config = json.loads(file.read_text(encoding="utf-8"))["config"]
        assert set(PanelReadError.REASONS) <= set(config["abort"]), file.name
        assert "invalid_code" in config["error"], file.name

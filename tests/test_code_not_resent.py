"""#181: the access code must not be entered again once the panel has all of it.

The code toggles set/unset, so a second entry sets the alarm again right after it was unset. That happened
because only A2 (two beeps) was taken as the answer to unsetting, while a panel with a fault or an alarm in
memory answers A3 (three beeps), and because a missed answer re-sent the whole code.

A code that was entered only partly is cleared with '#' first: otherwise the retry adds to the digits the
panel already has and becomes a wrong code (10 of those in a row raise a tamper alarm).
"""

import asyncio
import time

import pytest

import custom_components.jablotron80.jablotron as jablotron
from custom_components.jablotron80.const import (
    CABLE_MODEL,
    CABLE_MODEL_JA80T,
    CONFIGURATION_PASSWORD,
    CONFIGURATION_SERIAL_PORT,
)

A0, A1, A2, A3, A4 = (bytes([beep, 0xFF]) for beep in range(0xA0, 0xA5))
CODE = b"\x81\x82\x83\x84"
ESC = 0x8E


def _status(state):
    body = bytes([0xED, state, 0, 0, 0x01, 0, 0, 0])
    return body + bytes([jablotron.JablotronMessage.crc7(body + b"\x00"), 0xFF])


class FakePanel:
    """Unsplit panel whose code toggles set/unset; '#' drops the digits typed so far."""

    def __init__(self, armed, unset_beep=A2, lost_keys=(), lost_answers=()):
        self.armed, self.unset_beep = armed, unset_beep
        self.lost_keys, self.lost_answers = set(lost_keys), set(lost_answers)
        self.writes, self.typed, self.queue = [], b"", []
        self.toggles = self.wrong_codes = 0

    def write(self, data):
        self.writes.append(data[0])
        number = len(self.writes)
        if number in self.lost_keys:
            return
        self.queue.append(bytes(data) + b"\xff")
        answer = self._key(data)
        if number not in self.lost_answers:
            self.queue.append(answer)

    def _key(self, key):
        if key[0] == ESC:
            self.typed = b""
            return A4
        self.typed += key
        if len(self.typed) < 4:
            return A0
        entered, self.typed = self.typed, b""
        if entered != CODE:
            self.wrong_codes += 1
            return A4
        self.toggles += 1
        self.armed = not self.armed
        return A1 if self.armed else self.unset_beep

    def read_until(self, terminator=b"\xff"):
        time.sleep(0.0005)
        return self.queue.pop(0) if self.queue else _status(0x43 if self.armed else 0x40)

    def flush(self):
        pass

    def close(self):
        pass


def _run(panel, action, code="1234", **kwargs):
    async def scenario():
        jablotron._loop = asyncio.get_running_loop()
        config = {
            CABLE_MODEL: CABLE_MODEL_JA80T,
            CONFIGURATION_SERIAL_PORT: "/dev/null",
            CONFIGURATION_PASSWORD: "1234",
        }
        unit = jablotron.JA80CentralUnit(hass=None, config=config, options=None)
        connection = unit._connection
        connection._connection = panel
        panel.connection = connection
        await getattr(unit, action)(code, **kwargs)
        command = connection._cmd_list[0]
        loop_task = asyncio.create_task(connection.read_send_packet_loop())
        confirmed = await asyncio.wait_for(command.wait_for_confirmation(), 10)
        connection._stop.set()
        await asyncio.wait_for(loop_task, 10)
        return confirmed

    return asyncio.run(scenario())


@pytest.mark.parametrize("beep", [A2, A3], ids=["A2", "A3"])
def test_disarm_enters_the_code_once(beep):
    panel = FakePanel(armed=True, unset_beep=beep)
    assert _run(panel, "disarm")
    assert not panel.armed and panel.toggles == 1 and bytes(panel.writes) == CODE


@pytest.mark.parametrize("action,armed", [("disarm", True), ("arm", False)])
def test_lost_final_answer_is_settled_by_the_panel_state(action, armed):
    panel = FakePanel(armed=armed, lost_answers=[4])
    assert _run(panel, action)
    assert panel.armed is not armed and panel.toggles == 1 and bytes(panel.writes) == CODE


@pytest.mark.parametrize("action,armed", [("disarm", True), ("arm", False)])
@pytest.mark.parametrize("number", [1, 2, 3])
@pytest.mark.parametrize("lost", ["lost_keys", "lost_answers"])
def test_partly_entered_code_is_cleared_before_the_retry(action, armed, number, lost):
    panel = FakePanel(armed=armed, **{lost: [number]})
    assert _run(panel, action)
    assert panel.armed is not armed
    assert panel.toggles == 1 and panel.wrong_codes == 0
    assert bytes(panel.writes) == CODE[:number] + bytes([ESC]) + CODE


def test_partly_entered_code_is_cleared_even_without_retries():
    panel = FakePanel(armed=True, lost_answers=[2])
    assert not _run(panel, "disarm", max_retries=0)
    assert panel.armed and panel.typed == b"" and bytes(panel.writes) == CODE[:2] + bytes([ESC])


def test_lost_last_key_does_not_leave_digits_behind():
    panel = FakePanel(armed=True, lost_keys=[4])
    assert not _run(panel, "disarm")
    assert panel.armed and panel.typed == b"" and bytes(panel.writes) == CODE + bytes([ESC])


def test_rejected_code_is_entered_once():
    panel = FakePanel(armed=True)
    assert not _run(panel, "disarm", code="9999")
    assert panel.armed and panel.wrong_codes == 1
    assert bytes(panel.writes) == b"\x89" * 4 + bytes([ESC])


def test_no_retry_when_the_panel_got_unset_meanwhile():
    # e.g. somebody else unset it at a keypad: the code would now set it again
    panel = FakePanel(armed=True, lost_keys=[2])
    original = panel.write

    def write(data):
        original(data)
        if len(panel.writes) == 2:
            panel.armed, panel.typed = False, b""

    panel.write = write
    assert _run(panel, "disarm")
    assert not panel.armed and panel.toggles == 0 and CODE not in bytes(panel.writes)


def test_no_retry_when_the_panel_state_is_unknown(monkeypatch):
    panel = FakePanel(armed=True, lost_answers=[2])
    monkeypatch.setattr(
        panel, "read_until", lambda _=None: panel.queue.pop(0) if panel.queue else b"\xc6\xff"
    )
    assert not _run(panel, "disarm")
    assert panel.toggles == 0 and bytes(panel.writes) == CODE[:2] + bytes([ESC])


def test_setting_a_section_is_still_repeated():
    # "*1" + code can only set. Repeating it may also give the '*' that approves an automatic bypass.
    panel = FakePanel(armed=False)
    panel._key = lambda key: A0  # never confirmed
    assert not _run(panel, "arm", zone="C")
    assert bytes(panel.writes) == (b"\x8f\x81" + CODE) * 3


def test_lost_connection_reports_the_failure():
    panel = FakePanel(armed=True)

    def write(data):
        panel.writes.append(data[0])
        panel.connection._connection = None

    panel.write = write
    assert not _run(panel, "disarm")
    assert bytes(panel.writes) == CODE[:1]


def test_clearing_key_is_not_taken_for_somebody_at_a_keypad():
    panel = FakePanel(armed=True, lost_answers=[2])
    assert _run(panel, "disarm")
    assert ESC in panel.writes and not panel.connection.keypad_in_use()

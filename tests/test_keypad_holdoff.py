"""#167/#168: no automatic detector query ('?' = ESC on the bus) while somebody is using a keypad.

Key presses (0x80-0x8F) and keypad beeps (0xA0-0xAF) that the integration did not cause itself mark the
keypad as in use for KEYPAD_HOLDOFF_SECONDS. During that time the automatic query is neither queued nor
sent. The manual query (Query button) and explicit commands are not affected.
"""

import asyncio
import time

import pytest

import custom_components.jablotron80.jablotron as jablotron
from custom_components.jablotron80.const import (
    CABLE_MODEL,
    CABLE_MODEL_JA82T,
    CONFIGURATION_PASSWORD,
    CONFIGURATION_SERIAL_PORT,
)
from custom_components.jablotron80.jablotron import JablotronConnectionSerial

KEY_5 = bytearray(b"\x85\xff")
KEY_HASH = bytearray(b"\x8e\xff")
BEEP = bytearray(b"\xa0\xff")
A4 = b"\xa4\xff"
IDLE = bytearray.fromhex("ed4000003000000060ff")
TRIGGERED = bytearray.fromhex("ed4010003000000000ff")  # "Triggered detector", no device number


def _build_unit():
    config = {
        CABLE_MODEL: CABLE_MODEL_JA82T,
        CONFIGURATION_SERIAL_PORT: "/dev/null",
        CONFIGURATION_PASSWORD: "1234",
    }
    return jablotron.JA80CentralUnit(hass=None, config=config, options=None)


def _feed(conn, *records):
    asyncio.get_event_loop().run_until_complete(conn._forward_records(list(records)))


# --- telling keypad use apart from our own key presses ---


@pytest.mark.parametrize("record", [KEY_5, KEY_HASH, BEEP], ids=["digit", "hash", "beep"])
def test_key_or_beep_from_somebody_else_marks_the_keypad_in_use(event_loop_for_setters, record):
    conn = JablotronConnectionSerial("/dev/null")
    assert not conn.keypad_in_use()
    _feed(conn, record)
    assert conn.keypad_in_use()


def test_status_frames_do_not_count(event_loop_for_setters):
    conn = JablotronConnectionSerial("/dev/null")
    _feed(conn, IDLE, TRIGGERED, bytearray(b"\xc6\xff"))
    assert not conn.keypad_in_use()


def test_our_own_key_press_and_its_answer_do_not_count(event_loop_for_setters):
    conn = JablotronConnectionSerial("/dev/null")
    conn._note_own_keypress(0x8E)
    _feed(conn, KEY_HASH, BEEP)
    assert not conn.keypad_in_use()


@pytest.mark.parametrize("gap", [0.5, 1.3, 1.9, 5.0])
def test_foreign_key_is_seen_however_often_we_query(event_loop_for_setters, monkeypatch, gap):
    # #214 measured one '?' of ours every ~1.3 s with two detectors open, so there is always a recent
    # write of our own. Another key than the one we sent must still count as somebody typing.
    clock = [1000.0]
    monkeypatch.setattr(jablotron.time, "monotonic", lambda: clock[0])
    conn = JablotronConnectionSerial("/dev/null")
    for _ in range(5):
        conn._note_own_keypress(0x8E)
        _feed(conn, KEY_HASH, BEEP)
        clock[0] += gap
    assert not conn.keypad_in_use()
    conn._note_own_keypress(0x8E)
    _feed(conn, KEY_5, BEEP)
    assert conn.keypad_in_use()


def test_own_code_digits_do_not_count(event_loop_for_setters):
    conn = JablotronConnectionSerial("/dev/null")
    for key in (0x81, 0x85):
        conn._note_own_keypress(key)
    _feed(conn, bytearray(b"\x81\xff"), BEEP, KEY_5, BEEP)  # echoes may arrive late, after the next write
    assert not conn.keypad_in_use()


def test_own_key_counts_as_foreign_once_the_echo_window_is_over(event_loop_for_setters, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(jablotron.time, "monotonic", lambda: clock[0])
    conn = JablotronConnectionSerial("/dev/null")
    conn._note_own_keypress(0x8E)
    clock[0] += jablotron.OWN_KEYPRESS_ECHO_SECONDS + 0.1
    _feed(conn, KEY_HASH)
    assert conn.keypad_in_use()


def test_hold_off_expires(event_loop_for_setters):
    conn = JablotronConnectionSerial("/dev/null")
    conn._last_keypad_activity = time.monotonic() - jablotron.KEYPAD_HOLDOFF_SECONDS - 0.1
    assert not conn.keypad_in_use()


# --- queueing the automatic query ---


def _query(unit, manual=False):
    asyncio.get_event_loop().run_until_complete(unit._send_device_query(manual=manual))
    return list(unit._connection._cmd_list)


def test_automatic_query_is_not_queued_while_a_keypad_is_in_use(event_loop_for_setters):
    unit = _build_unit()
    unit._connection._last_keypad_activity = time.monotonic()
    assert _query(unit) == []


def test_manual_query_is_queued_while_a_keypad_is_in_use(event_loop_for_setters):
    unit = _build_unit()
    unit._connection._last_keypad_activity = time.monotonic()
    (command,) = _query(unit, manual=True)
    assert command.name == "Details" and not command.keypad_holdoff


def test_automatic_query_is_queued_when_the_keypad_is_idle(event_loop_for_setters):
    unit = _build_unit()
    (command,) = _query(unit)
    assert command.name == "Details" and command.keypad_holdoff


def test_triggered_detector_status_does_not_query_while_typing(event_loop_for_setters):
    unit = _build_unit()
    _feed(unit._connection, KEY_5)  # somebody types on the keypad
    asyncio.get_event_loop().run_until_complete(unit._process_state(TRIGGERED, "triggered"))
    assert unit._connection._cmd_list == []


# --- a query queued before somebody started typing is dropped by the send loop ---


class FakePort:
    def __init__(self, replies):
        self.replies, self.pending, self.writes = list(replies), [], []

    def write(self, data):
        self.writes.append(bytes(data))
        if self.replies:
            self.pending.extend(self.replies.pop(0))

    def read_until(self, terminator=b"\xff"):
        time.sleep(0.002)
        return self.pending.pop(0) if self.pending else bytes(IDLE)

    def flush(self):
        pass

    def close(self):
        pass


def _send_through_loop(command, keypad_in_use, replies=((A4, bytes(IDLE)),)):
    conn = JablotronConnectionSerial("/dev/null")
    port = FakePort(replies)
    conn._connection = port
    if keypad_in_use:
        conn._last_keypad_activity = time.monotonic()

    async def scenario():
        jablotron._loop = asyncio.get_running_loop()
        loop_task = asyncio.create_task(conn.read_send_packet_loop())
        await conn.add_command(command)
        confirmed = await asyncio.wait_for(command.wait_for_confirmation(), 10)
        conn._stop.set()
        await asyncio.wait_for(loop_task, 10)
        return confirmed

    return asyncio.run(scenario()), port.writes


def _details(keypad_holdoff):
    return jablotron.JablotronCommand(
        name="Details",
        code=b"\x8e",
        accepted_prefix=b"\xa4\xff",
        max_retries=10,
        keypad_holdoff=keypad_holdoff,
    )


def test_queued_automatic_query_is_dropped_while_a_keypad_is_in_use():
    confirmed, writes = _send_through_loop(_details(keypad_holdoff=True), keypad_in_use=True)
    assert not confirmed and writes == []


def test_queued_automatic_query_is_sent_when_the_keypad_is_idle():
    confirmed, writes = _send_through_loop(_details(keypad_holdoff=True), keypad_in_use=False)
    assert confirmed and writes == [b"\x8e"]


def test_explicit_query_is_sent_even_while_a_keypad_is_in_use():
    confirmed, writes = _send_through_loop(_details(keypad_holdoff=False), keypad_in_use=True)
    assert confirmed and writes == [b"\x8e"]


# --- somebody starts typing while a query is walking a long status list ---

HASH_ECHO = bytes(KEY_HASH)
NEXT_ITEM = (HASH_ECHO, bytes(BEEP))  # A0: the panel shows another item, the query presses '?' again
END_OF_LIST = (HASH_ECHO, A4)
SOMEBODY_TYPES = (HASH_ECHO, bytes(BEEP), bytes(KEY_5), bytes(BEEP))


def test_running_automatic_query_stops_when_somebody_starts_typing(caplog):
    replies = (NEXT_ITEM, SOMEBODY_TYPES, NEXT_ITEM, END_OF_LIST)
    confirmed, writes = _send_through_loop(_details(keypad_holdoff=True), False, replies)
    assert not confirmed and writes == [b"\x8e"] * 2
    assert not [r for r in caplog.records if r.levelname in ("WARNING", "ERROR")]


def test_running_automatic_query_is_not_stopped_by_its_own_echo():
    replies = (NEXT_ITEM, NEXT_ITEM, END_OF_LIST)
    confirmed, writes = _send_through_loop(_details(keypad_holdoff=True), False, replies)
    assert confirmed and writes == [b"\x8e"] * 3


def test_running_explicit_query_is_not_stopped_by_typing():
    replies = (NEXT_ITEM, SOMEBODY_TYPES, END_OF_LIST)
    confirmed, writes = _send_through_loop(_details(keypad_holdoff=False), False, replies)
    assert confirmed and writes == [b"\x8e"] * 3

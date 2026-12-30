"""A simulated control panel with maintenance mode and a settings dump, for the tests of the setup page.

The order of the dump and the answers are assumptions until they were compared with a real panel (trial T1).
"""

import asyncio
import contextlib
import time

import custom_components.jablotron80.jablotron as jablotron
from custom_components.jablotron80.const import (
    CABLE_MODEL,
    CABLE_MODEL_JA80T,
    CONFIGURATION_PASSWORD,
    CONFIGURATION_SERIAL_PORT,
)

DISARMED, ARMED, MAINTENANCE, SERVICE = 0x40, 0x43, 0x20, 0x00
GET_SETTINGS, ESC, STAR = 0x8A, 0x8E, 0x8F
F = 0x0F


def rec(*body):
    return bytes(body) + bytes([jablotron.JablotronMessage.crc7(bytes(body) + b"\x00"), 0xFF])


def _default_dump():
    for index, value in enumerate([3, 4, 4, 7, 1, 0, 0, 0, 1]):
        yield rec(0xE6, 2, index, value)
    yield rec(0xE6, 2, 9, 0, 4)
    for index, value in enumerate([1, 1, 0, 1, 0, 1, 0, 1, 1, 0]):
        yield rec(0xE6, 3, index, value)
    for position in range(1, 51):
        serial = [4, 8, 6, 2, 8, 0xD] if position == 5 else [F, F, 0, 0, 0, 0]
        yield rec(0xE6, 6, 0, position // 10, position % 10, *serial)
        yield rec(0xE6, 6, 1, position // 10, position % 10, 1, 3)
    for position in range(0, 51):
        code = {0: [1, 2, 3, 4, 8, 0, 8, 0], 7: [4, 3, 2, 1, F, F, F, F]}.get(position, [F] * 8)
        yield rec(0xE6, 6, 2, position // 10, position % 10, 1, 3)
        yield rec(0xE6, 6, 3, position // 10, position % 10, *code)
    for slot in range(10):
        yield rec(0xE6, 6, 4, slot, *([1, 2, 2, 3, 0] if slot == 2 else [0] * 5))
    yield rec(0xE6, 6, 5, 0)
    yield rec(0xE6, 6, 6, 0)
    for index, value in enumerate([0, 0, 1, 0, 0, 1, 0, 0]):
        yield rec(0xE6, 6, 8, index, value)
    for index, value in enumerate([0, 0, 0, 0, 0, 0, 1, 0]):
        yield rec(0xE6, 6, 9, index, value)
    yield rec(0xE6, 4, 2, 0, 1, 0, 1, 4, 1, 1, 2, 0)


DEFAULT_DUMP = list(_default_dump())


class SimulatedPanel:

    def __init__(self, master="1234", dump=DEFAULT_DUMP, refuse=False, ignore_esc=0, mute_after=None, lost_answers=(), refuse_writes=False, service="8080"):
        self.enter_keys = bytes([STAR, 0x80, *(0x80 + int(digit) for digit in master)])
        self.service_keys = bytes([STAR, 0x80, *(0x80 + int(digit) for digit in service)])
        self.master = master
        self.dump, self.refuse, self.ignore_esc, self.mute_after = dump, refuse, ignore_esc, mute_after
        self.lost_answers = set(lost_answers)  # numbers of the key presses whose answer gets lost
        self.refuse_writes = refuse_writes
        self.code_done = b"\xa1\xff"  # after the last key of a user code; not known yet
        self.collisions, self.last_read = False, b""
        self.state = DISARMED
        self.programmed = []
        self.texts = [(1, b"KITCHEN"), (2, b"HALL\xc8"), (307, b"ANNA"), (720, b"HOME")]
        self.text_answers = {}  # number of a text -> second byte of the answer to a write, None for no answer
        self.written_texts, self.echo_frames, self.on_text = [], False, lambda number: None
        self.writes, self.typed, self.queue = [], b"", []

    @property
    def muted(self):
        return self.mute_after is not None and len(self.writes) >= self.mute_after

    def write(self, data):
        self.writes.append(data[0])
        if self.muted:
            return
        if self.collisions and len(data) == 1 and data[0] != GET_SETTINGS and (self.queue or self.last_read[:1] != b"\xed"):
            self.queue.append(b"\xed\x40\xff")  # both the key and a status of the panel are destroyed
            return
        if len(data) > 1:  # a frame of a computer
            if self.echo_frames:
                self.queue.append(bytes(data))
            if 0x60 <= data[1] <= 0x67:
                self._write_text(data)
                return
            if self.state in (MAINTENANCE, SERVICE) and data == rec(0xEC, 0x40, 0x0C, data[3]):
                group = data[3]
                self.queue.extend(rec(0xEC, 0x20 + n // 100, n % 100, *text, 0) for n, text in self.texts if n // 100 == group)
                self.queue.append(rec(0xEC, 0, 0))
            return
        self.queue.append(bytes(data) + b"\xff")
        answer = self._answer(data[0])
        if len(self.writes) not in self.lost_answers:
            self.queue.extend(answer)

    def _write_text(self, data):
        number, text = (data[1] - 0x60) * 100 + data[2], data[3:-3]
        assert data == rec(0xEC, data[1], data[2], *text, 0)
        self.written_texts.append(number)
        answer = self.text_answers.get(number, 0)
        if self.state != SERVICE:
            answer = 1
        if answer == 0:
            self.texts = sorted([item for item in self.texts if item[0] != number] + [(number, text)])
        if answer is not None:
            self.queue.append(rec(0xEC, 0, answer))
        self.on_text(number)

    def _answer(self, key):
        if key == ESC:
            typed, self.typed = self.typed, b""
            if typed and self.state in (MAINTENANCE, SERVICE):
                return [b"\xa0\xff"]  # only cancels the unfinished sequence
            if self.state not in (MAINTENANCE, SERVICE):
                return [b"\xa4\xff"]
            if self.ignore_esc > 0:
                self.ignore_esc -= 1
                return [b"\xa0\xff"]
            self.state = DISARMED
            return [b"\xa1\xff"]
        if key == GET_SETTINGS and self.state in (MAINTENANCE, SERVICE):
            return [b"\xa1\xff", *self.dump]
        self.typed += bytes([key])
        if self.state == DISARMED and self.typed[:2] == bytes([STAR, 0x86]):
            return self._user_code("".join(str(key - 0x80) for key in self.typed[2:]))
        if self.state in (MAINTENANCE, SERVICE):
            return self._program("".join(str(key - 0x80) for key in self.typed))
        if len(self.typed) < len(self.enter_keys) or self.state != DISARMED:
            return [b"\xa0\xff"]
        entered, self.typed = self.typed, b""
        if self.refuse or entered not in (self.enter_keys, self.service_keys):
            return [b"\xa4\xff"]
        self.state = MAINTENANCE if entered == self.enter_keys else SERVICE
        return [b"\xa1\xff", b"\xb8\xff"]

    def _replace(self, new, prefix):
        self.dump = [new if record[:prefix] == new[:prefix] else record for record in self.dump]

    def _user_code(self, keys):
        """*6 MC nn NC, outside both modes."""
        if len(keys) == 4 and keys != self.master:
            self.typed = b""
            return [b"\xa4\xff"]
        if len(keys) == 4:
            return [b"\xa5\xff"]  # seen with a JA-80K: the code is right, go on
        if len(keys) < 10:
            return [b"\xa0\xff"]
        self.typed = b""
        self.programmed.append("*6" + keys)
        if self.refuse_writes:
            return [b"\xa4\xff"]
        position, code = [int(key) for key in keys[4:6]], keys[6:]
        old = next(record for record in self.dump if record[:5] == bytes([0xE6, 6, 3, *position]))
        digits, card = ([F] * 4, [F] * 4) if code == "0000" else ([int(key) for key in code], list(old[9:13]))
        self._replace(rec(0xE6, 6, 3, *position, *digits, *card), 5)
        return [self.code_done]

    def _program(self, keys):
        """The sequences of the manual. The clock and the schedule work in both modes, the rest in service mode."""
        clock_or_schedule = keys[0] == "4" or keys[:2] == "64"
        if keys[:2] == "64":
            length = 4 if keys[3:4] == "0" else 8
        elif keys[:2] in ("60", "61", "62"):
            length = 12 if keys[1] == "0" else 6
        else:
            length = 11 if keys[0] == "4" else 4 if keys[:2] in ("68", "69") else 3
        if len(keys) < length:
            return [b"\xa0\xff"]
        self.typed = b""
        self.programmed.append(keys)
        if self.refuse_writes or not clock_or_schedule and self.state != SERVICE:
            return [b"\xa4\xff"]
        digits = [int(key) for key in keys]
        if keys[0] == "4":
            self._replace(rec(0xE6, 4, *digits[1:]), 2)
        elif keys[:2] == "64":
            self._replace(rec(0xE6, 6, 4, *(digits[2:] + [0] * 4)[:6]), 4)
        elif keys[:2] == "60":
            serial = [int(digit, 16) for digit in f"{int(keys[4:]):06x}"] if int(keys[4:]) else [F, F, 0, 0, 0, 0]
            self._replace(rec(0xE6, 6, 0, *digits[2:4], *serial), 5)
        elif keys[:2] in ("61", "62"):
            self._replace(rec(0xE6, 6, *digits[1:]), 5)
        else:
            self._replace(rec(0xE6, *digits), len(keys))
        return [b"\xa1\xff"]

    def read_until(self, terminator=b"\xff"):
        time.sleep(0.0005)
        if self.muted:
            return b"\xc6\xff"
        self.last_read = self.queue.pop(0) if self.queue else rec(0xED, self.state, 0, 0, 0x01, 0, 0, 0)
        return self.last_read

    @property
    def in_waiting(self):
        return sum(map(len, self.queue))

    def flush(self):
        pass

    def close(self):
        pass


def build_unit(master="1234"):
    config = {
        CABLE_MODEL: CABLE_MODEL_JA80T,
        CONFIGURATION_SERIAL_PORT: "/dev/null",
        CONFIGURATION_PASSWORD: master,
    }
    return jablotron.JA80CentralUnit(hass=None, config=config, options=None)


@contextlib.asynccontextmanager
async def running_unit(panel):
    """A central unit connected to the panel, which has already received its first status."""
    jablotron._loop = asyncio.get_running_loop()
    unit = build_unit()
    unit._connection._connection = panel
    tasks = [
        asyncio.create_task(unit.processing_loop()),
        asyncio.create_task(unit._connection.read_send_packet_loop()),
    ]
    try:
        if not panel.muted:
            await asyncio.wait_for(unit._havestate.wait(), 5)
        yield unit
    finally:
        unit._connection._stop.set()
        unit._stop.set()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

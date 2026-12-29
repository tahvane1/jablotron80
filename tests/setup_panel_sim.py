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

DISARMED, ARMED, MAINTENANCE = 0x40, 0x43, 0x20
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

    def __init__(self, master="1234", dump=DEFAULT_DUMP, refuse=False, ignore_esc=0, mute_after=None, lost_answers=(), refuse_writes=False):
        self.enter_keys = bytes([STAR, 0x80, *(0x80 + int(digit) for digit in master)])
        self.dump, self.refuse, self.ignore_esc, self.mute_after = dump, refuse, ignore_esc, mute_after
        self.lost_answers = set(lost_answers)  # numbers of the key presses whose answer gets lost
        self.refuse_writes = refuse_writes
        self.state = DISARMED
        self.programmed = []
        self.writes, self.typed, self.queue = [], b"", []

    @property
    def muted(self):
        return self.mute_after is not None and len(self.writes) >= self.mute_after

    def write(self, data):
        self.writes.append(data[0])
        if self.muted:
            return
        self.queue.append(bytes(data) + b"\xff")
        answer = self._answer(data[0])
        if len(self.writes) not in self.lost_answers:
            self.queue.extend(answer)

    def _answer(self, key):
        if key == ESC:
            typed, self.typed = self.typed, b""
            if typed and self.state == MAINTENANCE:
                return [b"\xa0\xff"]  # only cancels the unfinished sequence
            if self.state != MAINTENANCE:
                return [b"\xa4\xff"]
            if self.ignore_esc > 0:
                self.ignore_esc -= 1
                return [b"\xa0\xff"]
            self.state = DISARMED
            return [b"\xa1\xff"]
        if key == GET_SETTINGS and self.state == MAINTENANCE:
            return [b"\xa1\xff", *self.dump]
        self.typed += bytes([key])
        if self.state == MAINTENANCE:
            return self._program("".join(str(key - 0x80) for key in self.typed))
        if len(self.typed) < len(self.enter_keys) or self.state != DISARMED:
            return [b"\xa0\xff"]
        entered, self.typed = self.typed, b""
        if self.refuse or entered != self.enter_keys:
            return [b"\xa4\xff"]
        self.state = MAINTENANCE
        return [b"\xa1\xff", b"\xb8\xff"]

    def _program(self, keys):
        """The clock and the schedule, as in the manual: 4hhmmDDMMYY, 64nahhmm, and 64n0 to empty a slot."""
        length = 11 if keys[0] == "4" else 4 if keys[:2] == "64" and keys[3:4] == "0" else 8
        if len(keys) < length:
            return [b"\xa0\xff"]
        self.typed = b""
        self.programmed.append(keys)
        if self.refuse_writes:
            return [b"\xa4\xff"]
        digits = [int(key) for key in keys]
        if keys[0] == "4":
            new = rec(0xE6, 4, *digits[1:])
            self.dump = [new if record[:2] == new[:2] else record for record in self.dump]
        else:
            new = rec(0xE6, 6, 4, *(digits[2:] + [0] * 4)[:6])
            self.dump = [new if record[:4] == new[:4] else record for record in self.dump]
        return [b"\xa1\xff"]

    def read_until(self, terminator=b"\xff"):
        time.sleep(0.0005)
        if self.muted:
            return b"\xc6\xff"
        return self.queue.pop(0) if self.queue else rec(0xED, self.state, 0, 0, 0x01, 0, 0, 0)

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

"""A command whose sending raises must be reported as failed and must not block the ones after it.

It used to stay "in flight" for good: everybody waiting for it waited forever, and every later automatic
"Details" query was dropped as a duplicate of it, so detectors were no longer updated.
"""

import asyncio
import time

import custom_components.jablotron80.jablotron as jablotron
from custom_components.jablotron80.const import (
    CABLE_MODEL,
    CABLE_MODEL_JA80T,
    CONFIGURATION_PASSWORD,
    CONFIGURATION_SERIAL_PORT,
)


def _build_unit(hass=None):
    config = {
        CABLE_MODEL: CABLE_MODEL_JA80T,
        CONFIGURATION_SERIAL_PORT: "/dev/null",
        CONFIGURATION_PASSWORD: "1234",
    }
    return jablotron.JA80CentralUnit(hass=hass, config=config, options={})


def _frame(*body):
    """body + CRC + terminator"""
    return bytearray(body) + bytearray([jablotron.JablotronMessage.crc7(bytes(body) + b"\x00"), 0xFF])


IDLE = bytes(_frame(0xED, 0x40, 0, 0, 0x01, 0, 0, 0))


class FlakyPort:
    """The first write fails, everything after that works."""

    def __init__(self):
        self.writes, self.answers = 0, []

    def write(self, data):
        self.writes += 1
        if self.writes == 1:
            raise OSError("I/O error")
        self.answers.append(b"\xa4\xff")

    def read_until(self, terminator=b"\xff"):
        time.sleep(0.001)
        return self.answers.pop(0) if self.answers else IDLE

    def flush(self):
        pass

    def close(self):
        pass


def test_failed_write_fails_the_command_and_the_next_query_is_sent():
    async def scenario():
        jablotron._loop = asyncio.get_running_loop()
        unit = _build_unit()
        connection = unit._connection
        port = connection._connection = FlakyPort()
        loop_task = asyncio.create_task(connection.read_send_packet_loop())
        try:
            results = []
            for _ in range(2):
                await unit.send_detail_command()
                assert connection._cmd_list, "query was dropped as a duplicate"
                command = connection._cmd_list[0]
                results.append(await asyncio.wait_for(command.wait_for_confirmation(), 2))
                await asyncio.sleep(0.05)
            await asyncio.wait_for(connection._cmd_q.join(), 2)
            return results, port.writes, connection._send_cmd
        finally:
            connection._stop.set()
            await asyncio.wait_for(loop_task, 5)

    assert asyncio.run(scenario()) == ([False, True], 2, None)


def test_error_while_no_command_is_in_flight(event_loop_for_setters):
    connection = _build_unit()._connection
    connection._connection = FlakyPort()
    calls = []

    async def read_data():
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("unexpected")
        connection._stop.set()
        return []

    connection._read_data = read_data
    event_loop_for_setters.run_until_complete(asyncio.wait_for(connection.read_send_packet_loop(), 5))
    assert len(calls) == 2

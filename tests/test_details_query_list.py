"""How the panel answers the "Details" ('?' / ESC, 0x8E) query, driven through the real send loop.

Each press shows the next item of the keypad's status list (open detectors, faults, active outputs) and
is answered with ``A0 FF``; the press that reaches the end of the list is answered with ``A4 FF`` (the
Details command's accepted prefix) and the display returns to idle. So a query takes one press per
list item plus one, and a press answered with A0 is the panel working through the list, not a lost ack.

Recorded on a JA-80K with one status item (the battery fault): ``8E`` -> ``A0`` + "Discharged battery",
``8E`` -> ``A4`` + idle.
"""

import asyncio
import time

import custom_components.jablotron80.jablotron as jablotron
from custom_components.jablotron80.jablotron import JablotronCommand, JablotronConnectionSerial

A0 = b"\xa0\xff"
A4 = b"\xa4\xff"
IDLE = bytes.fromhex("ed4000003000000060ff")  # disarmed, "OASIS JA-80"
BATTERY = bytes.fromhex("ed400933300800002cff")  # "Discharged battery", control panel
DETECTOR_5 = bytes.fromhex("ed4010053000000000ff")  # "Triggered detector", device 5 (crc not checked here)


class FakePort:
    """Answers each write with the next scripted reply; otherwise sends the idle status like the panel."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.pending = []
        self.writes = []

    def write(self, data):
        self.writes.append(bytes(data))
        if self.replies:
            self.pending.extend(self.replies.pop(0))

    def read_until(self, terminator=b"\xff"):
        time.sleep(0.002)
        return self.pending.pop(0) if self.pending else IDLE

    def flush(self):
        pass

    def close(self):
        pass


def _details():
    return JablotronCommand(name="Details", code=b"\x8e", accepted_prefix=b"\xa4\xff", max_retries=10)


def _run(replies):
    conn = JablotronConnectionSerial("/dev/null")
    port = FakePort(replies)
    conn._connection = port

    async def scenario():
        jablotron._loop = asyncio.get_running_loop()
        loop_task = asyncio.create_task(conn.read_send_packet_loop())
        command = _details()
        await conn.add_command(command)
        confirmed = await asyncio.wait_for(command.wait_for_confirmation(), 10)
        conn._stop.set()
        await asyncio.wait_for(loop_task, 10)
        return confirmed

    return asyncio.run(scenario()), port.writes


def test_query_walks_the_status_list_until_a4():
    confirmed, writes = _run([[A0, BATTERY], [A0, DETECTOR_5], [A4, IDLE]])
    assert confirmed
    assert writes == [b"\x8e"] * 3  # two items + the press that ends the list


def test_query_with_an_empty_list_takes_one_press():
    confirmed, writes = _run([[A4, IDLE]])
    assert confirmed
    assert writes == [b"\x8e"]


def test_a_list_longer_than_the_budget_is_not_finished():
    # max_retries=10 allows 11 presses; with 11 items the end of the list is never reached.
    confirmed, writes = _run([[A0, DETECTOR_5]] * 11 + [[A4, IDLE]])
    assert not confirmed
    assert len(writes) == 11

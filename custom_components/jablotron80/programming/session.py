"""The only code that puts the control panel into maintenance mode, to read and to change its settings.

The house is not protected in that mode, so a session is short, sends the access code once and always tries to leave.
"""

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import logging
from typing import Awaitable, Callable, Dict, List, Optional

from ..jablotron import JA80CentralUnit, JablotronCommand, JablotronState
from .snapshot import PanelSnapshot, ScheduleSlot

LOGGER = logging.getLogger(__package__)

# seconds
IDLE_TIMEOUT = 30.0
MODE_TIMEOUT = 15.0
DUMP_TIMEOUT = 120.0
LEAVE_TIMEOUT = 10.0
SEQUENCE_TIMEOUT = 30.0
# The settings have all arrived when none came for this long; a repeated request can cause a second dump.
QUIET_TIME = 1.0
# Home Assistant gives its stop listeners 100 s.
CLOSE_TIMEOUT = 60.0
POLL_INTERVAL = 0.1

LEAVE_PRESSES = 3
CLOCK_TOLERANCE = timedelta(minutes=2)
# The panel raises a tamper alarm after 10 wrong codes in a row, whoever entered them.
MAX_REFUSALS = 3

SETUP_ERROR_MESSAGES = {
    "panel_unavailable": "The alarm panel is not connected.",
    "not_disarmed": "Disarm the whole system first, and leave service or maintenance mode.",
    "keypad_in_use": "Somebody is using a keypad. Try again in a moment.",
    "busy": "The panel is busy with another command. Try again in a moment.",
    "no_answer": "The panel did not answer every key, so the code was not entered. Try again.",
    "mode_refused": "The panel did not enter maintenance mode. "
    "Check the master code in the integration's settings.",
    "too_many_refusals": "The panel refused the master code 3 times. More tries could cause a tamper alarm. "
    "Check the code, then reload the integration.",
    "read_incomplete": "The panel did not send all of its settings. Try again.",
    "no_such_device": "The panel does not have one of these devices. Read the panel and try again.",
    "reload_failed": "Your choice was saved, but the integration did not start again. Look at its page under "
    "Devices & services.",
    "not_offered": "This action does not exist with the panel's system split.",
    "outdated": "The values on this page are not the latest ones. Check them and try again.",
    "changed_meanwhile": "Somebody changed the schedule in the panel since it was read. Nothing was changed now. "
    "Check the new values and try again.",
    "still_in_mode": "The panel may still be in maintenance mode and not protect the house. "
    "Check the keypad and press # if needed.",
}


class SetupError(Exception):
    """An expected failure with a stable code. The text is safe to show."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(SETUP_ERROR_MESSAGES[code])


@dataclass
class Change:
    """One key sequence, and how to see in a new reading whether it worked (None = cannot be seen)."""

    keys: Callable[[], str]
    saved: Callable[[PanelSnapshot], Optional[bool]]


@dataclass
class ApplyResult:
    """What became of each change: saved, not_saved, not_sent or unknown."""

    results: Dict[str, str] = field(default_factory=dict)
    problem: Optional[SetupError] = None  # why the outcome is unknown, or that the panel is still in the mode


def _slot_keys(number: int, slot: ScheduleSlot) -> str:
    # "64 n 0" empties a slot and is complete without a time.
    return f"64{number}{slot.action}" + (f"{slot.hour:02d}{slot.minute:02d}" if slot.action else "")


def _slot_saved(number: int, slot: ScheduleSlot, snapshot: PanelSnapshot) -> Optional[bool]:
    stored = snapshot.schedule.get(number)
    if stored is None:
        return None
    return stored == slot or (stored.action == 0 == slot.action)


class PanelSetup:

    def __init__(self, cu: JA80CentralUnit, on_stuck: Callable[[], None]) -> None:
        self._cu = cu
        self._on_stuck = on_stuck
        self._task: Optional[asyncio.Task] = None
        self._closing = asyncio.Event()
        self._refusals = 0
        self._applying = False
        self.snapshot: Optional[PanelSnapshot] = None

    @property
    def busy(self) -> bool:
        return self._task is not None and not self._task.done()

    async def read(self) -> PanelSnapshot:
        """Read all settings. Concurrent callers share one read, and it goes on when a caller goes away."""
        # Another caller's changes end with a reading too, but their result is not a snapshot.
        if self.busy and self._applying:
            raise SetupError("busy")
        if not self.busy:
            self._start(self._session(self._read_settings), applying=False)
        return await asyncio.shield(self._task)

    async def set_clock(self, now: Callable[[], datetime]) -> ApplyResult:
        """Set the panel's clock. ``now`` returns the local time with its time zone."""

        def keys() -> str:
            # The panel takes whole minutes, so choose the nearest one.
            return "4" + (now() + timedelta(seconds=30)).strftime("%H%M%d%m%y")

        def saved(snapshot: PanelSnapshot) -> Optional[bool]:
            if snapshot.clock is None:
                return None
            local = snapshot.read_at.astimezone(now().tzinfo).replace(tzinfo=None)
            return abs(snapshot.clock - local) <= CLOCK_TOLERANCE

        return await self._start_applying({"clock": Change(keys, saved)})

    async def set_schedule(self, slots: Dict[int, ScheduleSlot], read_at: str) -> ApplyResult:
        """Change slots of the schedule. ``read_at`` tells on which reading the changes are based."""
        base = self.snapshot
        if base is None or base.read_at.isoformat() != read_at or not all(n in base.schedule for n in slots):
            raise SetupError("outdated")
        expected = {number: base.schedule[number] for number in slots}
        changes = {
            str(number): Change(
                lambda number=number, slot=slot: _slot_keys(number, slot),
                lambda snapshot, number=number, slot=slot: _slot_saved(number, slot, snapshot),
            )
            for number, slot in slots.items()
        }
        return await self._start_applying(changes, expected)

    async def _start_applying(self, changes, expected=None) -> ApplyResult:
        if self.busy:
            raise SetupError("busy")
        self._start(self._apply(changes, expected), applying=True)
        return await asyncio.shield(self._task)

    def _start(self, work: Awaitable, applying: bool) -> None:
        self._applying = applying
        self._task = asyncio.create_task(work)
        # Mark an exception as retrieved, in case every caller is gone.
        self._task.add_done_callback(lambda task: task.cancelled() or task.exception())

    async def close(self) -> None:
        """End a running read early, but leave the mode properly."""
        self._closing.set()
        if self.busy:
            await asyncio.wait({self._task}, timeout=CLOSE_TIMEOUT)
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)

    def _check_ready(self) -> None:
        connection = self._cu._connection
        if self._closing.is_set() or not connection.is_connected() or not self._cu.connection_alive:
            raise SetupError("panel_unavailable")
        if not JablotronState.is_disarmed_state(self._cu._last_state):
            raise SetupError("not_disarmed")
        if connection.keypad_in_use():
            raise SetupError("keypad_in_use")

    async def _apply(
        self, changes: Dict[str, Change], expected: Optional[Dict[int, ScheduleSlot]]
    ) -> ApplyResult:
        started: List[str] = []
        after: Optional[PanelSnapshot] = None

        async def write() -> None:
            nonlocal after
            if expected is not None:
                now = (await self._read_settings()).schedule
                if not all(number in now for number in expected):
                    raise SetupError("read_incomplete")
                if any(now[number] != slot for number, slot in expected.items()):
                    raise SetupError("changed_meanwhile")
            for name, change in changes.items():
                started.append(name)
                if not await self._type(change.keys()):
                    # Nobody knows what the panel made of it. Leaving the mode clears unfinished keys.
                    return
            after = await self._read_settings()

        problem = None
        try:
            await self._session(write)
        except SetupError as err:
            if not started:
                raise
            problem = err
        if after is None:
            # The central unit notices later than the connection that the mode was left.
            await self._wait(
                lambda: self._closing.is_set()
                or JablotronState.is_disarmed_state(self._cu._last_state)
                and not self._cu._connection.keypad_in_use(),
                IDLE_TIMEOUT,
            )
            try:
                after = await self._session(self._read_settings)
                problem = None
            except SetupError as err:
                # The first problem says more, e.g. that the panel is still in the mode.
                problem = problem or err

        def result(name: str) -> str:
            if name not in started:
                return "not_sent"
            saved = None if after is None else changes[name].saved(after)
            return "unknown" if saved is None else "saved" if saved else "not_saved"

        return ApplyResult({name: result(name) for name in changes}, problem)

    async def _type(self, keys: str) -> bool:
        """Send one programming sequence, each key once. False if the panel did not confirm it."""
        # Outside the mode the digits would be taken for an access code.
        if self._closing.is_set() or not await self._wait(self._in_maintenance, LEAVE_TIMEOUT):
            return False
        command = await self._cu.send_keypress_sequence(keys, b"\xa1", max_retries=0, from_setup=True)
        try:
            return (
                await self._wait(lambda: command._event.is_set() or self._closing.is_set(), SEQUENCE_TIMEOUT)
                and command._event.is_set()
                and command._confirmed
            )
        finally:
            command.cancelled = True

    async def _read_settings(self) -> PanelSnapshot:
        snapshot = PanelSnapshot()
        loop = asyncio.get_running_loop()
        last_record = loop.time()

        def feed(record: bytes) -> None:
            nonlocal last_record
            last_record = loop.time()
            snapshot.feed(record)

        self._cu.setup_record_listener = feed
        try:
            await self._dump(snapshot)
            snapshot.read_at = datetime.now(timezone.utc)
            # Otherwise the rest of a second dump could be taken for the next reading.
            await self._wait(
                lambda: loop.time() - last_record >= QUIET_TIME or self._closing.is_set(), DUMP_TIMEOUT
            )
        finally:
            self._cu.setup_record_listener = None
        self.snapshot = snapshot
        return snapshot

    async def _session(self, work: Callable[[], Awaitable]):
        """Enter maintenance mode, do the work, and always leave the mode again."""
        if self._refusals >= MAX_REFUSALS:
            raise SetupError("too_many_refusals")
        self._check_ready()
        self._cu.setup_active = True
        try:
            if not await self._wait(lambda: self._cu.command_idle, IDLE_TIMEOUT):
                raise SetupError("busy")
            # The central unit processes a status later than it was received, so look at the newest one too.
            if not await self._wait(lambda: self._cu.fresh_panel_state is not None, LEAVE_TIMEOUT):
                raise SetupError("panel_unavailable")
            if not self._disarmed():
                raise SetupError("not_disarmed")
            self._check_ready()
            try:
                await self._enter()
                return await work()
            finally:
                await self._leave()
        finally:
            self._cu.setup_active = False

    async def _enter(self) -> None:
        command = await self._cu.send_keypress_sequence(
            "*0" + self._cu._master_code, b"\xa1", b"\xb8\xff", max_retries=0, from_setup=True
        )

        def stopped_early() -> bool:
            return command._event.is_set() and not command.all_keys_sent

        # The status tells whether it worked; the last beep may get lost.
        await self._wait(
            lambda: self._in_maintenance() or self._closing.is_set() or stopped_early(), MODE_TIMEOUT
        )
        command.cancelled = True
        if self._in_maintenance():
            self._refusals = 0
        elif self._closing.is_set():
            raise SetupError("read_incomplete")
        elif stopped_early():
            raise SetupError("no_answer")
        elif self._cu.fresh_panel_state is None:
            raise SetupError("panel_unavailable")
        elif self._disarmed():
            self._refusals += 1
            LOGGER.warning("The panel did not enter maintenance mode")
            raise SetupError("mode_refused")
        else:
            raise SetupError("not_disarmed")

    async def _dump(self, snapshot: PanelSnapshot) -> None:
        command = await self._cu.queue_settings_command()
        waiting = [
            asyncio.create_task(event.wait()) for event in (snapshot.complete, command._event, self._closing)
        ]
        try:
            await asyncio.wait(waiting, timeout=DUMP_TIMEOUT, return_when=asyncio.FIRST_COMPLETED)
            if command._event.is_set() and command._confirmed:
                # The last record was seen on the bus; it is processed a moment later.
                await self._wait(snapshot.complete.is_set, LEAVE_TIMEOUT)
        finally:
            command.cancelled = True
            for task in waiting:
                task.cancel()
        if not snapshot.complete.is_set():
            raise SetupError("read_incomplete")

    async def _leave(self) -> None:
        """Press '#' until the panel reports a normal state. The first press also clears typed keys."""
        left = False
        try:
            left = await self._press_until_left()
        finally:  # also when this is cancelled: the house may be unprotected
            if not left:
                LOGGER.warning(
                    "The panel did not confirm that it left maintenance mode; press # on the keypad"
                )
                self._on_stuck()
        if not left:
            raise SetupError("still_in_mode")

    async def _press_until_left(self) -> bool:
        now = asyncio.get_running_loop().time
        # A press counts only when it was really sent, so a dead connection needs its own limit.
        deadline = now() + 2 * LEAVE_PRESSES * LEAVE_TIMEOUT
        presses = 0
        while presses < LEAVE_PRESSES and now() < deadline:
            command = JablotronCommand(
                name="Leave setup", code=b"\x8e", accepted_prefix=(b"\xa1\xff", b"\xa4\xff"), max_retries=0
            )
            await self._cu._connection.add_command(command)
            try:
                if not await self._wait(command._event.is_set, deadline - now()):
                    return False
                presses += 1
                if await self._wait(self._left_mode, LEAVE_TIMEOUT):
                    return True
            finally:
                command.cancelled = True
        return False

    def _in_maintenance(self) -> bool:
        state = self._cu.fresh_panel_state
        return state is not None and bool(JablotronState.is_maintenance_state(state))

    def _left_mode(self) -> bool:
        # Not "disarmed": somebody may have armed the system meanwhile.
        state = self._cu.fresh_panel_state
        return state is not None and not JablotronState.is_elevated_state(state)

    def _disarmed(self) -> bool:
        return JablotronState.is_disarmed_state(self._cu.fresh_panel_state)

    @staticmethod
    async def _wait(condition: Callable[[], bool], timeout: float) -> bool:
        deadline = asyncio.get_running_loop().time() + timeout
        while not condition():
            if asyncio.get_running_loop().time() >= deadline:
                return False
            await asyncio.sleep(POLL_INTERVAL)
        return True

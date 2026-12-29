"""The only code that puts the control panel into maintenance mode for the setup page.

The house is not protected in that mode, so a session is short, sends the access code once and always tries to leave.
"""

import asyncio
from datetime import datetime, timezone
import logging
from typing import Callable, Optional

from ..jablotron import JA80CentralUnit, JablotronCommand, JablotronState
from .snapshot import PanelSnapshot

LOGGER = logging.getLogger(__package__)

# seconds
IDLE_TIMEOUT = 30.0
MODE_TIMEOUT = 15.0
DUMP_TIMEOUT = 120.0
LEAVE_TIMEOUT = 10.0
# Home Assistant gives its stop listeners 100 s.
CLOSE_TIMEOUT = 60.0
POLL_INTERVAL = 0.1

LEAVE_PRESSES = 3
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
    "still_in_mode": "The panel may still be in maintenance mode and not protect the house. "
    "Check the keypad and press # if needed.",
}


class SetupError(Exception):
    """An expected failure with a stable code. The text is safe to show."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(SETUP_ERROR_MESSAGES[code])


class PanelSetup:

    def __init__(self, cu: JA80CentralUnit, on_stuck: Callable[[], None]) -> None:
        self._cu = cu
        self._on_stuck = on_stuck
        self._task: Optional[asyncio.Task] = None
        self._closing = asyncio.Event()
        self._refusals = 0
        self.snapshot: Optional[PanelSnapshot] = None

    @property
    def busy(self) -> bool:
        return self._task is not None and not self._task.done()

    async def read(self) -> PanelSnapshot:
        """Read all settings. Concurrent callers share one read, and it goes on when a caller goes away."""
        if not self.busy:
            self._task = asyncio.create_task(self._read())
            # Mark an exception as retrieved, in case every caller is gone.
            self._task.add_done_callback(lambda task: task.cancelled() or task.exception())
        return await asyncio.shield(self._task)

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

    async def _read(self) -> PanelSnapshot:
        if self._refusals >= MAX_REFUSALS:
            raise SetupError("too_many_refusals")
        self._check_ready()
        snapshot = PanelSnapshot()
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
            self._cu.setup_record_listener = snapshot.feed
            try:
                await self._enter()
                await self._dump(snapshot)
                snapshot.read_at = datetime.now(timezone.utc)
                self.snapshot = snapshot
            finally:
                await self._leave()
        finally:
            self._cu.setup_record_listener = None
            self._cu.setup_active = False
        return snapshot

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

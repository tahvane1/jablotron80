"""The only code that puts the control panel into maintenance or service mode, to read and to change its settings.

The house is not protected in that mode, so a session is short, sends the access code once and always tries to leave.
"""

import asyncio
from dataclasses import dataclass, field
from enum import Enum
from datetime import datetime, timedelta, timezone
import logging
import re
from typing import Any, Awaitable, Callable, Dict, Iterable, List, Optional, Tuple

from ..jablotron import JA80CentralUnit, JablotronCommand, JablotronConnectionSerial, JablotronState
from .changes import Change, changed_by_accident, slot_change
from .snapshot import MAX_POSITION, CodeSetup, PanelSnapshot, ScheduleSlot
from .texts import (
    GROUPS,
    IDENTIFY,
    OTHER_TEXTS,
    KeypadTexts,
    TextNotPossible,
    decode,
    encode,
    request,
    write_frame,
)

LOGGER = logging.getLogger(__package__)

# seconds
IDLE_TIMEOUT = 30.0
MODE_TIMEOUT = 15.0
DUMP_TIMEOUT = 120.0
LEAVE_TIMEOUT = 10.0
SEQUENCE_TIMEOUT = 30.0
# The settings have all arrived when none came for this long; a repeated request can cause a second dump.
QUIET_TIME = 1.0
TEXT_TIMEOUT = 3.0  # without any further text of a group
TEXT_ANSWER_TIMEOUT = 3.0  # after writing one text
TEXT_TRIES = 4  # as many as OLink. A frame can get lost on the bus, and repeating these changes nothing.
KEYPAD_QUIET = 3.0  # the panel sends a burst of records after entering a mode, which texts could collide with
KEYPAD_PAUSE = 0.3  # after sending a text to the keypads, which do not answer
# Home Assistant gives its stop listeners 100 s.
CLOSE_TIMEOUT = 60.0
POLL_INTERVAL = 0.1

LEAVE_PRESSES = 3
REMOVE_CODE = "0000"
CLOCK_TOLERANCE = timedelta(minutes=2)
# Before and after typing a user code. After leaving a mode the panel sends a burst of records for some seconds, and a
# JA-80K lost keys that were typed into it.
CODE_PAUSE = 5.0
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
    "service_refused": "The panel did not enter service mode. Perhaps the service code was changed at the keypad. "
    "Read from the panel, then try again.",
    "no_service_code": "The service code is not known. Read from the panel, then try again.",
    "service_needs_both": "This panel wants the service and the master code for service mode. "
    "Home Assistant cannot do that yet, so change this at the keypad.",
    "not_read_back": "The panel could not be read after this change, so it is not known whether it was saved. "
    "The master code is right. Read from the panel to see the result.",
    "too_many_refusals": "The panel refused a code 3 times. More tries could cause a tamper alarm. "
    "Check the codes, then reload the integration.",
    "read_incomplete": "The panel did not send all of its settings. Try again.",
    "no_such_device": "The panel does not have one of these devices. Read the panel and try again.",
    "reload_failed": "Your choice was saved, but the integration did not start again. Look at its page under "
    "Devices & services.",
    "still_in_ha": "The code was removed from the panel, but not from Home Assistant. Untick it here and press "
    "Save to Home Assistant.",
    "not_possible": "This value cannot be set. Read from the panel, then try again.",
    "invalid_code": "A code has 4 digits, and must not be 0000.",
    "split_alone": "Write the system split alone, without other changes, because it changes what they mean.",
    "code_in_use": "This code is already used by somebody else, or it is the master or the service code.",
    "texts_need_serial": "Keypad texts can only be used with a serial cable (JA-80T).",
    "text_not_possible": "These texts cannot be written. A text has up to 16 letters, digits and common signs, "
    "and must not be empty: ",
    "text_refused": "The panel refused a text.",
    "no_text_answer": "The panel did not confirm a text.",
    "no_texts": "No device sent keypad texts. Only a GSM or LAN communicator stores them; the keypads cannot be read. "
    "You can still send new texts to the keypads on the Keypad texts tab.",
    "other_values_changed": "These values changed too, although nobody asked for it. Check them: ",
    "not_offered": "This action does not exist with the panel's system split.",
    "outdated": "The values on this page are not the latest ones. Check them and try again.",
    "changed_meanwhile": "Somebody changed this in the panel since it was read. Nothing was changed now. "
    "Check the new values and try again.",
    "still_in_mode": "The panel may still be in service or maintenance mode and not protect the house. "
    "Check the keypad and press # if needed.",
}


class SetupError(Exception):
    """An expected failure with a stable code. The text is safe to show."""

    def __init__(self, code: str, details: str = "") -> None:
        self.code = code
        super().__init__(SETUP_ERROR_MESSAGES[code] + details)


class Mode(Enum):
    NONE = "none"  # the normal display, for functions that are typed there
    MAINTENANCE = "maintenance"
    SERVICE = "service"


@dataclass
class ApplyResult:
    """What became of each change: saved, not_saved, not_sent or unknown."""

    results: Dict[str, str] = field(default_factory=dict)
    problem: Optional[SetupError] = None  # why the outcome is unknown, or that the panel is still in the mode


class PanelSetup:

    def __init__(self, cu: JA80CentralUnit, on_stuck: Callable[[], None]) -> None:
        self._cu = cu
        self.loaded_mode = cu.mode  # the system split that the entities were made for
        self._on_stuck = on_stuck
        self._task: Optional[asyncio.Task] = None
        self._closing = asyncio.Event()
        self._refusals = 0
        self._applying = False
        self._mode = Mode.MAINTENANCE
        self._interrupted = False  # by somebody at a keypad
        self._unanswered = False  # the last typed sequence ended with a key that got no answer
        self.snapshot: Optional[PanelSnapshot] = None
        self.texts: Optional[KeypadTexts] = None
        # What was sent to the keypads, if no communicator stores their texts. None: one does, or this is not known yet.
        self.sent_texts: Optional[Dict[int, str]] = None

    @property
    def busy(self) -> bool:
        return self._task is not None and not self._task.done()

    async def read(self, with_texts: bool = False) -> PanelSnapshot:
        """Read all settings. Concurrent callers share one read, and it goes on when a caller goes away.

        ``with_texts``: also read the texts of the keypads, if they were not read yet.
        """
        # Another caller's changes end with a reading too, but their result is not a snapshot.
        if self.busy and self._applying:
            raise SetupError("busy")
        if not self.busy:
            self._start(
                self._session(self._read_settings_and_texts if with_texts else self._read_settings),
                applying=False,
            )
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
        return await self.change({str(n): slot_change(n, slot) for n, slot in slots.items()}, read_at)

    async def change(
        self,
        changes: Dict[str, Change],
        read_at: str,
        mode: Mode = Mode.MAINTENANCE,
        expected_code: Optional[Tuple[int, str]] = None,
    ) -> ApplyResult:
        """Make changes that are based on the reading of ``read_at``."""
        base = self.snapshot
        if base is None or base.read_at.isoformat() != read_at:
            raise SetupError("outdated")
        expected = {name: change.stored(base) for name, change in changes.items()}
        if None in expected.values():
            raise SetupError("outdated")
        return await self._start_applying(changes, expected, mode, expected_code)

    async def set_user_code(self, position: int, code: str, read_at: str) -> ApplyResult:
        """Set the code of a user. REMOVE_CODE removes the code and the card."""
        self.check_user_code(position, code)

        def stored(snapshot: PanelSnapshot) -> Any:
            entry = snapshot.codes.get(position)
            if entry is None or None in (entry.has_code, entry.has_card):
                return None
            # The central unit knows the code itself.
            known = self._cu._codes.get(position)
            return entry.has_code, entry.has_card, known and known.code1

        def allowed(_snapshot: PanelSnapshot) -> bool:
            self.check_user_code(position, code)
            return True

        def saved(snapshot: PanelSnapshot) -> Optional[bool]:
            entry = snapshot.codes.get(position)
            if entry is None or entry.has_code is None:
                return None
            return not entry.has_code and not entry.has_card if code == REMOVE_CODE else snapshot.code_matches

        change = Change(lambda: f"*6{self._cu._master_code}{position:02d}{code}", saved)
        change.stored, change.allowed = stored, allowed
        return await self.change({"code": change}, read_at, Mode.NONE, (position, code))

    def check_user_code(self, position: int, code: str) -> None:
        """Raise if the code is used elsewhere, or if that is not known because something got lost."""
        codes = self.snapshot.codes if self.snapshot is not None else {}
        if any(codes.get(n, CodeSetup()).has_code is None for n in range(1, MAX_POSITION + 1)):
            raise SetupError("read_incomplete")
        others = (item for number, item in self._cu._codes.items() if number != position)
        if code == self._cu._master_code or any(code in (item.code1, item.code2) for item in others):
            raise SetupError("code_in_use")

    async def _read_settings_and_texts(self) -> PanelSnapshot:
        devices = KeypadTexts()
        self._cu._connection.record_listener = (
            devices.feed
        )  # in maintenance mode the devices tell who they are
        try:
            snapshot = await self._read_settings()
        finally:
            self._cu._connection.record_listener = None
        if self._closing.is_set() or not isinstance(self._cu._connection, JablotronConnectionSerial):
            return snapshot
        if self.sent_texts is None and self.texts is None:
            if not devices.identities or devices.nobody_has_texts:  # ask before giving up
                await self._exchange("Identify", IDENTIFY, devices, TEXT_TIMEOUT)
            LOGGER.info(f"Devices on the bus: {', '.join(sorted(set(devices.identities))) or 'unknown'}")
            try:
                if devices.nobody_has_texts:
                    raise SetupError("no_texts")
                self.texts = await self._read_texts(GROUPS)
            except SetupError:
                # The settings are fine. If somebody left the mode at a keypad, this tells nothing about the panel.
                if self._in_mode() and not self._closing.is_set():
                    self.sent_texts = {}
        if self.sent_texts is not None:
            self.texts = self._unread_texts()  # there may be new devices
        return snapshot

    async def read_texts(self) -> KeypadTexts:
        self._check_texts_possible()

        self._start(self._read_all_texts(), applying=True)
        return await asyncio.shield(self._task)

    async def _read_all_texts(self) -> KeypadTexts:
        async def read() -> KeypadTexts:
            return await self._read_texts(GROUPS)

        try:
            self.texts = await self._session(read)
        except SetupError as err:
            if err.code != "no_texts" or self._closing.is_set():
                raise
            await self._settle()
            try:
                self.texts = await self._session(read, Mode.SERVICE)
            except SetupError as second:
                if second.code == "still_in_mode":
                    raise
                if self.texts is None or self.texts.blind:
                    self.sent_texts = self.sent_texts or {}
                    self.texts = self._unread_texts()
                raise err from None
        self.sent_texts = None
        return self.texts

    def _unread_texts(self) -> KeypadTexts:
        """Fields for texts that cannot be read, with what was sent to the keypads."""
        texts = KeypadTexts()
        texts.blind = True
        snapshot = self.snapshot
        codes = snapshot.codes.items() if snapshot is not None else ()
        users = [n for n, item in codes if n and (item.has_code or item.has_card)]
        devices = [device.id for device in self._cu.devices if 1 <= device.id <= MAX_POSITION]
        sent = self.sent_texts or {}
        numbers = (*devices, *(300 + n for n in users), *OTHER_TEXTS)
        texts.texts = {number: sent.get(number, "") for number in numbers}
        texts.read_at = datetime.now(timezone.utc)
        return texts

    async def write_texts(self, new: Dict[int, str], read_at: str) -> ApplyResult:
        """Change texts of the keypads. ``read_at`` tells on which reading of the texts this is based."""
        base = self.texts
        if base is None or base.read_at.isoformat() != read_at:
            raise SetupError("outdated")
        encoded, impossible = {}, []
        for number, text in new.items():
            try:
                if number not in base.texts:
                    raise TextNotPossible
                encoded[number] = encode(text, base.texts[number])
            except TextNotPossible:
                impossible.append(str(number))
        if impossible:
            raise SetupError("text_not_possible", ", ".join(impossible))
        self._check_texts_possible()
        write = self._send_to_keypads if base.blind else self._write_texts
        self._start(write(encoded, base), applying=True)
        return await asyncio.shield(self._task)

    def _check_texts_possible(self) -> None:
        if self.busy:
            raise SetupError("busy")
        if not isinstance(self._cu._connection, JablotronConnectionSerial):
            raise SetupError("texts_need_serial")

    async def _read_texts(self, groups: Iterable[int]) -> KeypadTexts:
        texts = KeypadTexts()
        for group in groups:
            before = texts.received
            for _ in range(TEXT_TRIES):
                await self._exchange("Read keypad texts", request(group), texts, TEXT_TIMEOUT)
                if texts.ended or self._closing.is_set():
                    break
            LOGGER.info(f"Keypad texts, group {group}: {texts.received - before} records, end: {texts.ended}")
            if not texts.received and not self._closing.is_set():
                await self._exchange("Identify", IDENTIFY, texts, TEXT_TIMEOUT)
                LOGGER.warning(
                    f"No keypad texts in {self._mode.value} mode. Kinds of other records: {dict(texts.others)}; "
                    f"identities: {texts.identities or 'none'}"
                )
            if not texts.ended:
                texts.missing.append(group)
            if self._closing.is_set() or not texts.received:
                raise SetupError("no_texts")
        texts.read_at = datetime.now(timezone.utc)
        return texts

    async def _exchange(
        self,
        name: str,
        frame: bytes,
        texts: KeypadTexts,
        timeout: float,
        abort: Optional[Callable[[], bool]] = None,
    ) -> bool:
        """Send one frame, and collect in ``texts`` what comes until the end, or until nothing came for ``timeout``.

        False if the frame was not sent.
        """
        texts.ended = False
        if not await self._wait(lambda: self._in_mode() or self._closing.is_set(), LEAVE_TIMEOUT):
            return False
        prefix = b"\xe5" if frame == IDENTIFY else b"\xec"
        command = JablotronCommand(
            name=name, code=frame, accepted_prefix=prefix, max_retries=0, frame=True, abort=abort
        )
        self._cu._connection.record_listener = texts.feed
        try:
            await self._cu._connection.add_command(command)
            await self._wait(
                lambda: command.all_keys_sent or command._event.is_set() or self._closing.is_set(),
                LEAVE_TIMEOUT,
            )
            received = -1
            while command.all_keys_sent and not texts.ended and texts.received != received:
                received = texts.received
                await self._wait(lambda: texts.ended or self._closing.is_set(), timeout)
                if self._closing.is_set():
                    break
            return command.all_keys_sent
        finally:
            command.cancelled = True
            self._cu._connection.record_listener = None

    async def _write_texts(self, new: Dict[int, bytes], base: KeypadTexts) -> ApplyResult:
        started: List[int] = []
        after: Optional[KeypadTexts] = None
        problem: Optional[SetupError] = None
        self._interrupted = False

        async def write() -> None:
            nonlocal after, problem
            now = await self._read_texts(sorted({number // 100 for number in new}))
            if now.missing:
                raise SetupError("read_incomplete")
            if any(now.texts.get(number) != base.texts[number] for number in new):
                now.texts = {**base.texts, **now.texts}
                now.missing = base.missing
                self.texts = now
                raise SetupError("changed_meanwhile")
            abort = self._abort_check()
            for number, text in new.items():
                if self._closing.is_set() or abort():
                    break
                started.append(number)
                answer = KeypadTexts()
                for _ in range(TEXT_TRIES):  # the same text again does no harm
                    await self._exchange(
                        "Write keypad text", write_frame(number, text), answer, TEXT_ANSWER_TIMEOUT, abort
                    )
                    if answer.ended or self._closing.is_set() or abort():
                        break
                if not answer.ended or answer.answer:
                    # The kinds of the answers tell what this panel does differently.
                    kinds = ", ".join(record[:5] for record in answer.unrecognised) or "none"
                    outcome = f"refused ({answer.answer:02x})" if answer.ended else "not confirmed"
                    LOGGER.warning(f"Keypad text {number} was {outcome}; other answers: {kinds}")
                    if not abort():  # somebody at a keypad explains it better
                        problem = SetupError("text_refused" if answer.ended else "no_text_answer")
                    break
            # The keypads copy the texts while the panel sends them, so read all of them.
            after = self.texts = await self._read_texts(GROUPS)

        try:
            await self._session(write, Mode.SERVICE)
        except SetupError as err:
            if not started:
                raise
            problem = err

        def result(number: int) -> str:
            if number not in started:
                return "not_sent"
            if after is None or number // 100 in after.missing:
                return "unknown"
            # compare the way it is shown
            wanted = decode(new[number])
            return "saved" if after.texts.get(number) == wanted else "not_saved"

        results = {str(number): result(number) for number in new}
        if problem is None and self._interrupted and set(results.values()) != {"saved"}:
            problem = SetupError("keypad_in_use")
        if problem is None and after is not None:
            others = [
                str(number)
                for number, text in sorted(base.texts.items())
                if number not in new
                and number // 100 not in after.missing
                and after.texts.get(number) != text
            ]
            if others:
                LOGGER.warning(f"{len(others)} other keypad texts changed too")
                problem = SetupError("other_values_changed", ", ".join(others))
        return ApplyResult(results, problem)

    async def _send_to_keypads(self, new: Dict[int, bytes], base: KeypadTexts) -> ApplyResult:
        """Without a communicator that stores the texts. Nobody confirms them and they cannot be read back."""
        results = {str(number): "not_sent" for number in new}
        problem: Optional[SetupError] = None
        self._interrupted = False

        async def send() -> None:
            answers = KeypadTexts()
            await self._wait(self._closing.is_set, KEYPAD_QUIET)
            await self._exchange("Identify", IDENTIFY, answers, 1.0)
            abort = self._abort_check()
            for number, text in new.items():
                for _ in range(2):  # a frame can get lost on the bus
                    if self._closing.is_set() or abort():
                        return
                    if await self._exchange(
                        "Send keypad text", write_frame(number, text), answers, KEYPAD_PAUSE, abort
                    ):
                        results[str(number)] = "sent"
                        base.texts[number] = decode(text)
                        self.sent_texts = {**(self.sent_texts or {}), number: decode(text)}
            LOGGER.info(
                f"Sent {len(new)} texts to the keypads; answers: {answers.received}, "
                f"other records: {dict(answers.others)}, identities: {answers.identities or 'none'}"
            )

        try:
            await self._session(send, Mode.SERVICE)
        except SetupError as err:
            if "sent" not in results.values():
                raise
            problem = err
        if problem is None and self._interrupted:
            problem = SetupError("keypad_in_use")
        base.read_at = datetime.now(timezone.utc)
        return ApplyResult(results, problem)

    async def _start_applying(
        self, changes, expected=None, mode: Mode = Mode.MAINTENANCE, expected_code=None
    ) -> ApplyResult:
        if self.busy:
            raise SetupError("busy")
        self._start(self._apply(changes, expected, mode, expected_code), applying=True)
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
        self,
        changes: Dict[str, Change],
        expected: Optional[Dict[str, Any]],
        mode: Mode,
        expected_code: Optional[Tuple[int, str]],
    ) -> ApplyResult:
        started: List[str] = []
        before: Optional[PanelSnapshot] = None
        after: Optional[PanelSnapshot] = None
        self._interrupted = False
        self._unanswered = False

        async def compare() -> None:
            nonlocal before
            before = await self._read_settings()
            now = {name: change.stored(before) for name, change in changes.items()}
            if None in now.values():
                raise SetupError("read_incomplete")
            try:
                unchanged = now == expected and all(change.allowed(before) for change in changes.values())
            except SetupError as err:
                raise SetupError("changed_meanwhile" if err.code == "code_in_use" else err.code) from None
            if not unchanged:
                raise SetupError("changed_meanwhile")

        async def write() -> None:
            nonlocal after
            if expected is not None and mode is not Mode.NONE:
                await compare()
            for name, change in changes.items():
                started.append(name)
                if not await self._type(change.keys()):
                    # Nobody knows what the panel made of it. Leaving the mode clears unfinished keys.
                    if mode is Mode.NONE:
                        await self._leave()
                    return
            if mode is not Mode.NONE:
                after = await self._read_settings()

        if mode is Mode.NONE:
            # The settings cannot be read outside the modes. This also shows that the master code is right.
            await self._session(compare)
            await self._wait(self._closing.is_set, CODE_PAUSE)
            await self._settle()
        problem = None
        try:
            await self._session(write, mode)
        except SetupError as err:
            if not started:
                raise
            problem = err
        if after is None:
            if mode is Mode.NONE:
                await self._wait(self._closing.is_set, CODE_PAUSE)
            await self._settle()
            try:
                after = await self._session(lambda: self._read_settings(expected_code))
                problem = None
            except SetupError as err:
                if err.code == "mode_refused" and before is not None:
                    err = SetupError("not_read_back")  # the same code was right a moment ago
                # The first problem says more, e.g. that the panel is still in the mode.
                problem = problem or err

        def result(name: str) -> str:
            if name not in started:
                return "not_sent"
            saved = None if after is None else changes[name].saved(after)
            return "unknown" if saved is None else "saved" if saved else "not_saved"

        results = {name: result(name) for name in changes}
        if problem is None and self._interrupted and set(results.values()) != {"saved"}:
            problem = SetupError("keypad_in_use")
        if problem is None and mode is Mode.NONE and self._unanswered and "not_saved" in results.values():
            problem = SetupError("no_answer")
        if problem is None and before is not None and after is not None:
            requested = {"code:" + str(expected_code[0])} if expected_code else changes
            accidents = changed_by_accident(before, after, requested)
            if accidents:
                LOGGER.warning("Other values of the panel changed too")
                problem = SetupError("other_values_changed", ", ".join(accidents))
        return ApplyResult(results, problem)

    async def _settle(self) -> None:
        """The central unit notices later than the connection that the mode was left."""
        await self._wait(
            lambda: self._closing.is_set()
            or JablotronState.is_disarmed_state(self._cu._last_state)
            and not self._cu._connection.keypad_in_use(),
            IDLE_TIMEOUT,
        )

    async def _type(self, keys: str) -> bool:
        """Send one programming sequence, each key once. False if the panel did not confirm it."""
        # In another mode the digits would mean something else. Outside they would be taken for an access code.
        if self._closing.is_set() or not await self._wait(self._in_mode, LEAVE_TIMEOUT):
            return False
        command = await self._cu.send_keypress_sequence(
            keys,
            # Outside the modes A5 means that a part of the keys is right, e.g. the master code (OLink: next part).
            (b"\xa1", b"\xa5") if self._mode is Mode.NONE else b"\xa1",
            max_retries=0,
            from_setup=True,
            abort=self._abort_check(),
            step_prefix=(b"\xa0\xff", b"\xa5\xff") if self._mode is Mode.NONE else b"\xa0\xff",
            answer_records=30,
            after_status=True,
        )
        try:
            await self._wait(lambda: command._event.is_set() or self._closing.is_set(), SEQUENCE_TIMEOUT)
            confirmed = command._event.is_set() and command._confirmed
            self._unanswered = not confirmed and not command.answers
            if not confirmed:
                # The answers tell what this panel does differently. They contain no keys.
                answers = " ".join(f"{answer:02x}" for answer in command.answers) or "none"
                LOGGER.warning(
                    f"The panel did not confirm key {command.keys_sent} of {len(keys)}; answers: {answers}"
                )
            return confirmed
        finally:
            command.cancelled = True

    def _abort_check(self) -> Callable[[], bool]:
        connection = self._cu._connection
        last_activity = connection._last_keypad_activity

        def abort() -> bool:
            """Somebody pressed a key, or the mode ended: the rest would mean something else."""
            if connection._last_keypad_activity != last_activity:
                self._interrupted = True
                return True
            return connection._panel_state is not None and not self._in_mode()

        return abort

    async def _read_settings(self, expected_code: Optional[Tuple[int, str]] = None) -> PanelSnapshot:
        snapshot = PanelSnapshot(expected_code)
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

    async def _session(self, work: Callable[[], Awaitable], mode: Mode = Mode.MAINTENANCE):
        """Enter the mode, do the work, and always leave the mode again."""
        if self._refusals >= MAX_REFUSALS:
            raise SetupError("too_many_refusals")
        code = self._mode_code(mode)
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
            self._mode = mode
            if mode is Mode.NONE:
                return await work()
            try:
                await self._enter(code)
                return await work()
            finally:
                await self._leave()
        finally:
            self._cu.setup_active = False

    def _mode_code(self, mode: Mode) -> str:
        if mode is not Mode.SERVICE:
            return self._cu._master_code
        if self.snapshot is not None and self.snapshot.settings.get("697"):
            raise SetupError("service_needs_both")
        # The panel sends it together with the user codes.
        code = self._cu._codes[0].code2 if 0 in self._cu._codes else None
        if not code or not re.fullmatch("[0-9]{4}", code):
            raise SetupError("no_service_code")
        return code

    async def _enter(self, code: str) -> None:
        command = await self._cu.send_keypress_sequence(
            "*0" + code, b"\xa1", b"\xb8\xff", max_retries=0, from_setup=True, after_status=True
        )

        def stopped_early() -> bool:
            return command._event.is_set() and not command.all_keys_sent

        # The status tells whether it worked; the last beep may get lost.
        await self._wait(lambda: self._in_mode() or self._closing.is_set() or stopped_early(), MODE_TIMEOUT)
        command.cancelled = True
        if self._in_mode():
            self._refusals = 0
        elif self._closing.is_set():
            raise SetupError("read_incomplete")
        elif stopped_early():
            raise SetupError("no_answer")
        elif self._cu.fresh_panel_state is None:
            raise SetupError("panel_unavailable")
        elif self._disarmed():
            self._refusals += 1
            answers = " ".join(f"{answer:02x}" for answer in command.answers) or "none"
            LOGGER.warning(f"The panel did not enter {self._mode.value} mode; answers: {answers}")
            raise SetupError("service_refused" if self._mode is Mode.SERVICE else "mode_refused")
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
                    f"The panel did not confirm that it left {self._mode.value} mode; press # on the keypad"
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
                name="Leave setup",
                code=b"\x8e",
                accepted_prefix=(b"\xa1\xff", b"\xa4\xff"),
                max_retries=0,
                after_status=True,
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

    def _in_mode(self) -> bool:
        state = self._cu.fresh_panel_state
        if state is None:
            return False
        if self._mode is Mode.NONE:
            return self._disarmed()
        if self._mode is Mode.SERVICE:
            return bool(JablotronState.is_service_state(state))
        return bool(JablotronState.is_maintenance_state(state))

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

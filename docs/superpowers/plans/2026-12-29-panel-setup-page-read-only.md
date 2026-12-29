# Read-only Panel Setup Page (Phase 1) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** An administrator opens "Alarm panel setup" in Home Assistant, presses *Read from panel*, and sees every setting, schedule slot, device and user code stored in the control panel. Nothing can be changed yet.

**Architecture:** A new `programming/` package holds a table of settings (`registry.py`), a parser for the `E6` dump (`snapshot.py`) and the only code that enters and leaves maintenance mode (`session.py`). `JA80CentralUnit` gets small hooks: it forwards `E6` records, exposes a fresh panel state, and refuses other commands during a session. An admin-only WebSocket API feeds a plain custom-element page.

**Tech Stack:** Python 3 / asyncio, Home Assistant `panel_custom` + `websocket_api`, plain JavaScript (no build step), pytest with the repo's HA stubs, node for the page test.

**Spec:** `docs/superpowers/specs/2026-12-27-panel-configuration-design.md` (phase 1 in section 8; sections 5.1–5.3, 5.5, 6)

## Global Constraints

- Nothing is written to the panel's configuration. The only keys sent are `*0`+master code, `8A` (Get settings) and `#`.
- The master code is sent **once** per read. A key sequence of the session is never resent.
- A PIN never leaves the parser: no PIN in a snapshot, log line, exception text, WebSocket answer or page. Records starting `E6 06 03` are never kept raw.
- Log unexpected exceptions by type name only, as `processing_loop` does.
- The page and its commands are for HA administrators; the server checks this.
- Record meanings are unconfirmed until trial T1, so the page says "not checked against a real panel yet".
- Page texts are English only in this phase. Names come from the registry through the API, keyed by record, so cs/fr can follow after T1.
- Black, line length 110. Tests run without Home Assistant installed: `python -m pytest -q tests` (needs `pytest pyserial voluptuous cryptography`). Baseline: 578 passed.
- Do not push or open a pull request; do not connect to a real panel.

## Review Focus

1. **The panel refuses the master code** (changed on the keypad): each click costs one of the 10 wrong tries before a tamper alarm. After 3 refusals in a row reading is blocked until the integration is reloaded. → Task 4
2. **The connection stalls with our code still queued:** the code must not be typed minutes later, when the cable is back. A timed-out command is cancelled. → Task 3
3. **Some records are lost on the bus:** the page shows "not received", never 0 or a factory default. → Tasks 1, 2, 7
4. **The panel does not leave maintenance mode:** the house is unprotected; the user must see a warning that disappears when the mode ends. → Tasks 4, 5
5. **Two browser windows press Read, or the tab is closed halfway:** one read only, and it still leaves the mode. → Task 6

## Files

| File | Responsibility |
|---|---|
| `custom_components/jablotron80/programming/__init__.py` | Empty package marker |
| `…/programming/registry.py` | Settings table and texts for values. No I/O |
| `…/programming/snapshot.py` | `E6` records → values. No I/O |
| `…/programming/session.py` | Enter mode, read, leave |
| `…/programming/warning.py` | "Panel is still in service mode" notification and repair issue |
| `…/programming/view.py` | Snapshot + names → JSON for the page |
| `…/programming/api.py` | Admin WebSocket commands |
| `…/frontend/jablotron-setup-panel.js` | The page |
| `…/jablotron.py`, `__init__.py`, `frontend.py`, `manifest.json`, `strings.json`, `translations/*.json` | Hooks and registration |
| `tests/setup_panel_sim.py` | Simulated panel shared by the tests |

---

### Task 1: Settings registry

**Files:** Create `programming/__init__.py`, `programming/registry.py`; Test `tests/test_setup_registry.py`

**Interfaces — Produces:**
- `@dataclass(frozen=True) class SettingDef: record: str; group: str; name: str; options: Mapping[int, str]`
- `SETTINGS: dict[str, SettingDef]`, keyed by record, in display order
- `value_text(record: str, value: int, settings: Mapping[str, int]) -> str | None` — `None` when the value has no known meaning
- `REACTIONS: dict[int, str]`, `SCHEDULE_ACTIONS: dict[int, str]`
- `section_text(reaction: int, section: int) -> str | None`

Table (record: name — values; "on/off" is 1 = On, 0 = Off). Groups in this order:

- **Delays and alarm:** 20 Exit delay; 21 Entrance delay; 22 Alarm length — 0 "10 s", 1–8 "N min", 9 "15 min"; 65 Final-door detectors — 0 None, 1 "Addresses 1–5", 2 "Addresses 46–50"; 32 Alarm confirmation by a second detector (on/off); 691 Indicate one alarm only (on/off)
- **Arming:** 30 Arm without a code; 39 Bypass must be approved with *; 31 Show triggered detectors; 692 Arm with the service code; 695 Code and card — 0 "Code or card", 1 "Code and card"; 66 System split — 0 Unsplit, 1 Partial arming, 2 Split
- **Sounds:** 33 Exit delay beeps; 34 Exit delay beeps, partial arming; 35 Entrance delay beeps; 36 Wired siren chirp when arming; 37 Sirens sound in every audible alarm; 38 Wireless sirens; 684 Audible tamper alarm when disarmed; 693 Audible panic alarm; 696 Audible 24-hour alarm
- **Outputs:** 23 PGX function; 24 PGY function; 682 PG control with *8 and *9; 685 Record PG changes in memory
- **Radio:** 26 Radio interference indication; 27 Radio supervision; 694 Receiver sensitivity — 0 Normal, 1 Higher
- **System:** 25 Phone numbers editable in maintenance mode; 28 Reset jumper; 680 Automatic summer time; 681 Permanently triggered tamper contacts — 0 "Cause a tamper alarm", 1 "Ignored"; 683 Permanent status display; 686 Engineer reset; 687 Social alarm; 690 Yearly inspection reminder; 697 Service mode needs service and master code

Everything without listed values is on/off. Values that depend on other settings, computed in `value_text`:

- 20: value 1–9 → `value*10` s; 21: 1–9 → `value*5` s. When record 65 is received and not 0, append the longer delay, which is `value*30` s: `"30 s (90 s with a final door)"`.
- 23/24, values 0–8. Unsplit or partial: Whole system armed; Any section armed; A and B armed, C not; Fire alarm; Panic alarm; Any alarm; Mains failure. Split (66 = 2): Alarm in A; Alarm in B; Entrance delay in A; Entrance delay in B; "A armed" for 23 / "B armed" for 24; "Panic in A" / "Panic in B"; "Fire alarm" / "Mains failure". Both: 7 "Switched on and off", 8 "2-second pulse". When 66 was not received, values 0–6 give `None`.

Reactions 0–9: Off, Natural, Panic, Fire, 24 hours, Next delay, Instant, Arm, PG control, Arm/disarm. Schedule actions 0–6: Nothing, Arm all, Disarm all, Arm A, Arm B, Disarm A, Disarm B. Sections 1–3: A, B, C; for reaction 8: PGX, PGY, PGX and PGY.

- [ ] **Step 1: Write the failing tests**

```python
from custom_components.jablotron80.programming.registry import SETTINGS, section_text, value_text

def test_every_setting_of_the_manual_is_present_once():
    assert set(SETTINGS) == {str(n) for n in [*range(20, 29), *range(30, 40), 65, 66, *range(680, 688), *range(690, 698)]}
    assert all(key == item.record and item.name for key, item in SETTINGS.items())

@pytest.mark.parametrize("record,value,settings,text", [
    ("20", 3, {}, "30 s"),
    ("20", 3, {"65": 1}, "30 s (90 s with a final door)"),
    ("20", 0, {}, None),
    ("21", 4, {"65": 0}, "20 s"),
    ("22", 0, {}, "10 s"), ("22", 4, {}, "4 min"), ("22", 9, {}, "15 min"),
    ("23", 1, {"66": 0}, "Any section armed"), ("23", 1, {"66": 2}, "Alarm in B"),
    ("23", 5, {"66": 2}, "Panic in A"), ("24", 5, {"66": 2}, "Panic in B"),
    ("23", 1, {}, None), ("23", 7, {}, "Switched on and off"),
    ("30", 1, {}, "On"), ("30", 0, {}, "Off"), ("30", 7, {}, None),
    ("694", 1, {}, "Higher"), ("66", 2, {}, "Split"),
])
def test_value_text(record, value, settings, text):
    assert value_text(record, value, settings) == text

def test_section_means_output_for_pg_control():
    assert (section_text(1, 3), section_text(8, 3), section_text(1, 9)) == ("C", "PGX and PGY", None)
```

- [ ] **Step 2:** Run `python -m pytest -q tests/test_setup_registry.py` — FAIL, no module `programming`.
- [ ] **Step 3:** Implement `registry.py` as above.
- [ ] **Step 4:** Run the same command — PASS.
- [ ] **Step 5:** Commit: `Add the table of control panel settings`

---

### Task 2: Snapshot of the settings dump

**Files:** Create `programming/snapshot.py`; Test `tests/test_setup_snapshot.py`

**Interfaces — Produces:**
- `ScheduleSlot(action: int, hour: int, minute: int)`, `DeviceSetup(serial: str | None = None, reaction: int | None = None, section: int | None = None)`, `CodeSetup(has_code: bool | None = None, has_card: bool | None = None, reaction: int | None = None, section: int | None = None)` — dataclasses
- `class PanelSnapshot`: attributes `settings: dict[str, int]`, `schedule: dict[int, ScheduleSlot]`, `devices: dict[int, DeviceSetup]`, `codes: dict[int, CodeSetup]`, `wired_inputs: int | None`, `unrecognised: list[str]`, `complete: asyncio.Event`, `read_at: datetime | None`; method `feed(record: bytes) -> None`, which never raises

Record layouts (`record[-2]` is the CRC, already checked by the caller; `record[-1]` is `FF`):

| Record | Meaning |
|---|---|
| `E6 02 i v` (6 bytes), i 0–8 | settings `"2i"` |
| `E6 03 i v` | settings `"3i"` |
| `E6 06 05 v`, `E6 06 06 v` | settings `"65"`, `"66"` |
| `E6 06 08 i v`, `E6 06 09 i v` | settings `"68i"`, `"69i"` |
| `E6 02 09 t u` | `wired_inputs` = `t*10+u` (OLink: "Number of wired inputs"; not sent by every panel) |
| `E6 06 00 t u n1..n6` | device `t*10+u`; six hex digits → `f"{int(hex, 16):08d}"`; all from `0F 0F …` → `None` |
| `E6 06 01 t u r s`, `E6 06 02 t u r s` | device / code reaction and section |
| `E6 06 03 t u a1..a4 b1..b4` | `has_code` / `has_card` = not all four digits are `0F`. Position 0 (master and service code) is skipped |
| `E6 06 04 n a h1 h2 m1 m2` | schedule slot n: action, `h1*10+h2`, `m1*10+m2` |
| `E6 04 …` | end of the dump: sets `complete`; also goes to `unrecognised` |

Anything else starting with `E6` — a setting index not in `SETTINGS`, positions outside 1–50, slots outside 0–9, digits over 9 or serial digits over 15 — goes to `unrecognised` as lower-case hex with spaces, without CRC and `FF`. Exception: `E6 06 03` records are dropped silently. Other headers are ignored.

- [ ] **Step 1: Write the failing tests.** Helper: `rec(*b)` appends a valid CRC and `FF` with `JablotronMessage.crc7(bytes(b) + b"\x00")`.

```python
def test_settings_follow_the_programming_sequence_numbers():
    s = fed(rec(0xE6,2,1,4), rec(0xE6,3,6,1), rec(0xE6,6,5,2), rec(0xE6,6,6,0), rec(0xE6,6,8,3,1), rec(0xE6,6,9,5,0))
    assert s.settings == {"21": 4, "36": 1, "65": 2, "66": 0, "683": 1, "695": 0}

def test_missing_records_stay_missing():
    assert "20" not in fed(rec(0xE6,2,1,4)).settings

def test_devices_and_schedule():
    s = fed(rec(0xE6,6,0,0,5,4,8,6,2,8,0xD), rec(0xE6,6,1,0,5,1,3), rec(0xE6,6,0,0,6,*[0xF]*2,0,0,0,0),
            rec(0xE6,6,4,2,1,2,2,3,0))
    assert s.devices[5] == DeviceSetup("04743821", 1, 3) and s.devices[6].serial is None
    assert s.schedule == {2: ScheduleSlot(1, 22, 30)}

def test_pins_are_reduced_to_yes_or_no():
    s = fed(rec(0xE6,6,3,0,7,4,3,2,1,*[0xF]*4), rec(0xE6,6,2,0,7,9,1), rec(0xE6,6,3,0,0,1,2,3,4,8,0,8,0))
    assert s.codes == {7: CodeSetup(True, False, 9, 1)}
    assert "4, 3, 2, 1" not in repr(vars(s)) and "4321" not in repr(vars(s)) and s.unrecognised == []

@pytest.mark.parametrize("record", [rec(0xE6,6,3,9,9,1,2,3,4,5,6,7,8), b"\xe6\x06\x03\xff", b"\xe6", b""])
def test_odd_records_do_not_raise_and_never_reveal_a_code(record):
    assert fed(record).unrecognised == []

def test_number_of_wired_inputs():
    assert fed(rec(0xE6,2,9,1,4)).wired_inputs == 14 and fed().wired_inputs is None

def test_unknown_record_is_kept_for_the_trial_and_e604_ends_the_dump():
    s = fed(rec(0xE6,6,7,1,4)); assert s.unrecognised == ["e6 06 07 01 04"] and not s.complete.is_set()
    s.feed(rec(0xE6,4,2,0,1,0,1,4,1,1,2,0)); assert s.complete.is_set()
```

- [ ] **Step 2:** Run `python -m pytest -q tests/test_setup_snapshot.py` — FAIL.
- [ ] **Step 3:** Implement `snapshot.py`. It imports only `registry` and the standard library.
- [ ] **Step 4:** Run — PASS.
- [ ] **Step 5:** Commit: `Parse the settings dump of the control panel`

---

### Task 3: Hooks in the central unit, and the simulated panel

**Files:** Modify `jablotron.py` (`JablotronCommand`, `JablotronConnection._get_command`, `JA80CentralUnit.__init__`, `_send_device_query`, `_process_state`, `_process_settings`, `send_keypress_sequence`); Create `tests/setup_panel_sim.py`; Test `tests/test_setup_hooks.py`

**Interfaces — Produces:**
- `JablotronCommand.cancelled: bool = False` (last field). `_get_command` calls `confirm(False)` and `task_done()` for a cancelled command, then takes the next one or returns `None`
- On `JA80CentralUnit`: `setup_active: bool = False`; `setup_record_listener: Callable[[bytes], None] | None = None`; `panel_state_listener: Callable[[int], None] | None = None`; property `fresh_panel_state -> int | None` (= `self._connection._panel_state`, `None` until a status arrives after our last key); property `command_idle -> bool` (command queue empty and none in flight)
- `send_keypress_sequence(..., from_setup: bool = False) -> JablotronCommand`. Without `from_setup`, while `setup_active`, it raises `JablotronException("The alarm panel is being configured. Try again when it is finished.")`. This covers arm, disarm and the panic button
- `_send_device_query` returns at once while `setup_active`, for manual queries too
- `_process_state` calls `panel_state_listener(status)` on every status; `_process_settings` calls `setup_record_listener(bytes(data))` **before** its own parsing, only for `data[0] == 0xE6`
- `tests/setup_panel_sim.py`: `class SimulatedPanel(master="1234", dump=DEFAULT_DUMP, refuse=False, ignore_esc=0, mute_after=None)` with `write`, `read_until`, `flush`, `close`, attributes `state`, `writes: list[int]`; `async running_unit(panel) -> JA80CentralUnit` (context manager: starts `processing_loop` and `read_send_packet_loop` on the panel, stops them on exit); `DEFAULT_DUMP: list[bytes]`

Simulator behaviour, modelled on `FakePanel` in `tests/test_code_not_resent.py`: each key is echoed as `key FF`. Digits answer `A0`. The last digit of `*0`+master answers `A1`, then `B8 FF`, and the state becomes `0x20`; a wrong code or `refuse` answers `A4`. `8A` in state `0x20` answers `A1` and then the dump, ending with `E6 04`. `#` in a mode answers `A1` and returns to `0x40`, except for the first `ignore_esc` presses, which answer `A0` and change nothing. `#` in `0x40` clears typed digits and answers `A4`. With nothing queued, `read_until` returns an `ED` status of the current state. After `mute_after` writes it answers nothing but `C6 FF`. `DEFAULT_DUMP` has all settings with the factory values of the manual, device 5, code 7 = `4321` and one schedule slot.

- [ ] **Step 1: Write the failing tests** (assertions as named; `async` parts through `asyncio.run`, as in the existing tests)
  - `test_records_reach_the_listener_before_parsing`: a listener receives `E6 02 01 04`; a listener that is `None` changes nothing
  - `test_state_listener_gets_every_status`: feeding `ED 20 …` calls it with `0x20`
  - `test_other_commands_are_refused_while_setup_is_active`: `arm("1234")`, `disarm("1234")` and `send_keypress_sequence("*71234", b"\xa1")` raise `JablotronException`, the queue stays empty and `"1234" not in str(error)`; with `from_setup=True` it is queued and the command returned
  - `test_detector_query_waits_for_setup`: `_send_device_query(manual=True)` queues nothing while active, and queues one command after
  - `test_cancelled_command_is_never_written`: queue a command, set `cancelled`, run the unit; `panel.writes == []` and `wait_for_confirmation()` returns `False`
  - `test_fresh_state_is_unknown_after_a_key`: `None` directly after a key was written, `0x40` after the next status
- [ ] **Step 2:** Run `python -m pytest -q tests/test_setup_hooks.py` — FAIL.
- [ ] **Step 3:** Implement the hooks and the simulator.
- [ ] **Step 4:** Run `python -m pytest -q tests` — all PASS, including the 578 existing ones.
- [ ] **Step 5:** Commit: `Prepare the central unit for configuration sessions`

---

### Task 4: The read session

**Files:** Create `programming/session.py`; Test `tests/test_setup_session.py`

**Interfaces — Consumes:** `PanelSnapshot`, the hooks of Task 3. **Produces:**
- `class SetupError(Exception)` with `code: str`; `str()` is the English text from `SETUP_ERROR_MESSAGES`
- `class PanelSetup(cu, on_stuck: Callable[[], None])`: `snapshot: PanelSnapshot | None`, property `busy: bool`, `async read() -> PanelSnapshot`, `async close() -> None`
- Module constants, so tests can shorten them: `IDLE_TIMEOUT = 30.0`, `MODE_TIMEOUT = 15.0`, `DUMP_TIMEOUT = 120.0`, `LEAVE_TIMEOUT = 10.0`, `LEAVE_PRESSES = 3`, `MAX_REFUSALS = 3`

| Code | Message |
|---|---|
| `panel_unavailable` | The alarm panel is not connected. |
| `not_disarmed` | Disarm the whole system first. |
| `keypad_in_use` | Somebody is using a keypad. Try again in a moment. |
| `busy` | The panel is busy with another command. Try again in a moment. |
| `mode_refused` | The panel did not enter maintenance mode. Check the master code in the integration's settings. |
| `too_many_refusals` | The panel refused the master code 3 times. More tries could cause a tamper alarm. Check the code, then reload the integration. |
| `read_incomplete` | The panel did not send all of its settings. Try again. |
| `still_in_mode` | The panel is still in maintenance mode. Press # on the keypad. |

`read()` in order:

1. A second call while one runs awaits the same task. The read runs in its own task and callers wait through `asyncio.shield`, so a cancelled caller does not stop it.
2. Check refusals, connection (`cu._connection.is_connected()` and the central unit's existing "connection alive" flag), `cu._last_state` in `STATES_DISARMED`, and `keypad_in_use()`. Nothing has been sent at this point.
3. Set `cu.setup_active`, wait for `cu.command_idle` up to `IDLE_TIMEOUT` (else `busy`), then repeat the checks of step 2.
4. Set the listener to a **new** snapshot's `feed`. Send `"*0" + master code` with accepted `A1`, complete `B8 FF`, `max_retries=0`, `from_setup=True`. What counts is `is_maintenance_state(cu.fresh_panel_state)` within `MODE_TIMEOUT`; a missed beep alone is no failure. Otherwise count a refusal and raise `mode_refused`. Entering successfully resets the count.
5. `send_settings_command()`, then wait for `snapshot.complete`, both within `DUMP_TIMEOUT`; else `read_incomplete`.
6. In `finally`, once anything was sent: press `#` (one `JablotronCommand` with `max_retries=0`), wait up to `LEAVE_TIMEOUT` for a fresh disarmed state, and press again only while the state is not disarmed, at most `LEAVE_PRESSES` in total. If it fails, call `on_stuck()`, and raise `still_in_mode` whether or not the read worked.
7. Always clear the listener and `setup_active`. Set `read_at` (UTC) and replace `self.snapshot` only after a complete read; after a failure the previous snapshot stays.

A command that times out gets `cancelled = True`. `send_settings_command` therefore has to give access to its command: split out `queue_settings_command() -> JablotronCommand` and keep the old method calling it. `close()` waits for a running read, at most `LEAVE_PRESSES * LEAVE_TIMEOUT` seconds, then cancels it.

- [ ] **Step 1: Write the failing tests** with `SimulatedPanel`; shorten the constants with `monkeypatch`.

```python
ENTER, GET, ESC = [0x8F, 0x80, 0x81, 0x82, 0x83, 0x84], 0x8A, 0x8E

def test_read_enters_reads_and_leaves():        # writes == ENTER + [GET, ESC]; state 0x40; snapshot.settings["20"] == 3
def test_refused_code_is_sent_once():           # refuse=True: mode_refused; writes == ENTER + [ESC]
def test_fourth_read_after_three_refusals_sends_nothing():   # too_many_refusals; no new writes
def test_success_resets_the_refusal_count():
def test_armed_panel_is_left_alone():           # state 0x43: not_disarmed; writes == []
def test_keypad_in_use_sends_nothing():
def test_lost_end_of_dump_still_leaves_the_mode():   # dump without E6 04: read_incomplete; state 0x40; old snapshot kept
def test_esc_is_repeated_only_while_in_the_mode():   # ignore_esc=1: succeeds; writes end [GET, ESC, ESC]
def test_stuck_panel_calls_on_stuck():          # ignore_esc=99: still_in_mode; on_stuck called once; 3 ESC
def test_silent_panel_never_gets_the_code_later():   # mute_after=1: fails; when it answers again no further digit is written
def test_two_readers_share_one_read():          # gather(read(), read()): same object; ENTER written once
def test_cancelled_caller_does_not_leave_the_panel_in_the_mode():
def test_commands_are_accepted_again_after_success_and_after_failure():   # setup_active False, listener None
def test_no_pin_in_logs_or_errors(caplog):      # DEBUG level; neither "1234" nor "4321" in caplog.text or str(error)
```

- [ ] **Step 2:** Run `python -m pytest -q tests/test_setup_session.py` — FAIL.
- [ ] **Step 3:** Implement `session.py`.
- [ ] **Step 4:** Run `python -m pytest -q tests` — PASS. Run this file 5 times; it must not be flaky.
- [ ] **Step 5:** Commit: `Read the panel's settings in one guarded session`

---

### Task 5: Warning when the panel stays in the mode

**Files:** Create `programming/warning.py`; Modify `strings.json`, `translations/en.json`, `cs.json`, `fr.json` (new top-level `issues`); Test `tests/test_setup_warning.py`

**Interfaces — Produces:** `class ModeWarning(hass, entry_id: str)`: `show() -> None`, `panel_state(state: int) -> None`, `close() -> None`

- `show()` creates a persistent notification with id `jablotron80_mode_<entry_id>` and a repair issue `panel_in_mode_<entry_id>` (`is_fixable=False`, `severity=IssueSeverity.WARNING`, `translation_key="panel_in_mode"`). Calling it twice shows it once.
- `panel_state()` is the `panel_state_listener`. The **first** state after start that `JablotronState.is_elevated_state` accepts calls `show()`; HA may have stopped during a session. Later elevated states do nothing, because an installer may have entered the mode at the keypad. Any state that is not elevated removes the warning.
- `close()` removes both.
- Text (title / description). English: "Alarm panel is in service or maintenance mode" / "The alarm does not protect the house in this mode. Press # on the keypad until the normal display returns." The notification uses the English text; the issue is translated to cs and fr.

- [ ] **Step 1: Write the failing tests** (stub `persistent_notification` and `issue_registry` the way `tests/test_user_code_api.py` stubs its modules): `test_elevated_at_start_warns`, `test_installer_entering_later_does_not_warn`, `test_warning_disappears_when_the_mode_ends`, `test_show_twice_creates_once`, `test_close_removes_it`, `test_issue_text_exists_in_every_language` (reads the four JSON files, compares keys).
- [ ] **Step 2:** Run `python -m pytest -q tests/test_setup_warning.py` — FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run — PASS.
- [ ] **Step 5:** Commit: `Warn when the panel stays in service mode`

---

### Task 6: Admin API and registration

**Files:** Create `programming/view.py`, `programming/api.py`; Modify `__init__.py`, `frontend.py`, `const.py` (`DATA_PANEL_SETUP = "panel_setup"`, `DATA_MODE_WARNING = "mode_warning"`), `manifest.json` (add `"panel_custom"` to `dependencies`), `tests/test_frontend.py`; Test `tests/test_setup_api.py`

**Interfaces — Produces:**
- `view.describe(cu, snapshot: PanelSnapshot) -> dict` with JSON-safe values only:

```json
{"read_at": "2026-12-29T10:00:00+00:00", "wired_inputs": 14,
 "settings": [{"record": "20", "group": "Delays and alarm", "name": "Exit delay", "value": 3, "text": "30 s"}],
 "schedule": [{"slot": 2, "action": "Arm all", "time": "22:30"}],
 "devices": [{"id": 5, "name": "Hall", "model": "JA-81F", "serial": "04743821", "reaction": "Natural", "section": "C"}],
 "codes": [{"id": 7, "name": "Anna", "has_code": true, "has_card": false, "reaction": "Arm/disarm", "section": "A"}],
 "unrecognised": ["e6 04 …"]}
```

  - `settings` always lists all of `SETTINGS`; one that was not received has `value: null, text: null`. An unknown value has its number and `text: null`.
  - `schedule` leaves out action 0. `devices` lists enrolled devices and wired ones (`id <= cu._max_number_of_wired_devices`). `codes` lists positions with a code or a card.
  - Names and models come from the central unit's existing objects, read without creating new ones.
- WebSocket commands, both `@websocket_api.require_admin`:
  - `jablotron80/setup/get` `{entry_id?: str}` → `{"panels": [{"entry_id", "title"}], "entry_id", "busy", "snapshot": {…} | null}`. Without `entry_id`: the first loaded entry; none loaded: `entry_id: null`
  - `jablotron80/setup/read` `{entry_id: str}` → `{"snapshot": {…}}`. `SetupError` → `send_error(id, err.code, str(err))`; unknown entry → `not_found`; anything else → `operation_failed` / "Reading failed." and the exception's type name in the log
- `api.async_setup_api(hass)` registers the commands once
- `frontend.async_setup_panel(hass)` / `frontend.async_remove_panel(hass)`: URL path `jablotron80-setup`, component `jablotron-setup-panel`, title "Alarm panel setup", icon `mdi:shield-edit`, `require_admin=True`, `embed_iframe=False`, module URL `/jablotron80/frontend/jablotron-setup-panel.js?v=<manifest version>`. Registered for the first entry, removed with the last one. The script is added to the existing single static-path registration

Wiring in `async_setup_entry`: create `ModeWarning` and set `cu.panel_state_listener` **before** `cu.initialize()`, so that the first status is seen; close it when setup fails. Create `PanelSetup(cu, on_stuck=warning.show)` afterwards and store both in the entry's runtime dict. In `async_unload_entry`, after the platforms: `await setup.close()`, `warning.close()`, then `cu.shutdown()`.

- [ ] **Step 1: Write the failing tests:** `test_both_commands_require_admin` (the stub decorator marks the function), `test_get_before_the_first_read_has_no_snapshot`, `test_read_returns_described_values`, `test_not_received_is_null`, `test_answer_contains_no_pin` (`"4321"`, `"1234"`, `"8080"` not in `json.dumps(answer)`), `test_setup_error_reaches_the_page_with_its_code`, `test_unexpected_error_is_not_shown_or_logged_in_full`, `test_unknown_entry`, `test_describe_creates_no_devices_or_codes`, `test_page_registered_once_for_two_entries_and_removed_with_the_last`, `test_unload_waits_for_a_running_read`. Update `test_frontend.py`: two assets instead of one.
- [ ] **Step 2:** Run `python -m pytest -q tests/test_setup_api.py tests/test_frontend.py` — FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run `python -m pytest -q tests` — PASS.
- [ ] **Step 5:** Commit: `Offer the panel's settings to administrators`

---

### Task 7: The page

**Files:** Create `frontend/jablotron-setup-panel.js`; Test `tests/test_setup_panel.cjs`

**Interfaces — Consumes:** the two WebSocket commands. **Produces:** custom element `jablotron-setup-panel`; HA sets `hass`, `narrow`, `route` and `panel` on it.

- Top: title, panel selector (only with more than one panel), button **Read from panel**, time of the last read.
- Before reading, `window.confirm`: "The panel must be disarmed. It does not protect the house while it is being read, which can take a minute or two. Continue?"
- While reading: button disabled, "Reading… Do not use the keypads." Errors show the server's message and keep the old values.
- Permanent note: "These values have not been checked against a real panel yet. Compare important ones with your keypad."
- Tabs: Settings (tables by group), Schedule, Devices, Codes, and Unrecognised records (only when there are any). No tabs for later phases.
- The Devices tab starts with "Number of wired inputs: 14", or "Number of wired inputs: Not received".
- Not received: "Not received". Unknown value: "Unknown (7)". No code or card: "–". Empty table: one sentence, such as "No schedule is set."
- Before the first read: only "Nothing has been read yet."
- All values are inserted with `textContent`; device and code names are user input. Use HA's CSS variables, real `<button>`/`<table>` elements, and one column on narrow screens. Follow the element structure of `jablotron-user-code-card.js`.
- An answer that arrives after another panel was selected is ignored. The page fetches when `hass` is first set, not on every `hass` update.

- [ ] **Step 1: Write the failing test** in the style of `tests/test_user_code_card.cjs`, with a small fake DOM that supports `createElement`, `append`, `replaceChildren` and `textContent`: empty state; values, "Not received" and "Unknown (7)" after a read; declined confirmation sends nothing; double click sends one request; an error keeps the old values and enables the button; the name `<img src=x>` stays text; a late answer for another panel is ignored; ten `hass` updates cause one `get`.
- [ ] **Step 2:** Run `node tests/test_setup_panel.cjs` — FAIL, file not found.
- [ ] **Step 3:** Implement the page.
- [ ] **Step 4:** Run `node tests/test_setup_panel.cjs && node tests/test_user_code_card.cjs` — both exit 0.
- [ ] **Step 5:** Commit: `Add the panel setup page`

---

### Task 8: Check in real Home Assistant, and document

**Files:** Create `PANEL-SETUP.md`; Modify `README.md` (short section with a link), `tests/README.md` (new files and node command)

- [ ] **Step 1:** Start a real Home Assistant with the simulated panel behind `serial.serial_for_url`. In a browser: open the page as administrator, read, look at every tab at desktop and phone width, then make the panel refuse the code and get stuck in the mode, and see the warning come and go. As a non-administrator, both the sidebar entry and the command must be refused. Reload the integration twice: no errors in the log, one sidebar entry. Keep a screenshot of each tab.
- [ ] **Step 2:** Write `PANEL-SETUP.md`: what the page does, that it is read-only, that the house is not protected during a read, every error message with what to do, and the T1 instructions: read, compare each value with the keypad or OLink, note differences and the unrecognised records. State that a recording of the bus contains PINs and must not be posted.
- [ ] **Step 3:** Run `python -m pytest -q tests`, both node tests, `black --check --line-length 110 custom_components/jablotron80`, and `git diff --check` — all clean.
- [ ] **Step 4:** Commit: `Document the panel setup page`

## After this plan

Trial T1 on the owner's panel decides whether phase 1 can be released. Phase 2 (clock and schedule) gets its own plan, because the panel's answers to programming keys are first seen in trial T2.

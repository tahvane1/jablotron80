# Configuring the JA-80 control panel from Home Assistant

Status: **approved 2026-12-29**. Phase 0 is done. Nothing here has been tried on a panel yet.

## 1. Goal

Replace OLink for everyday work. An administrator can read, change and check the control panel's
configuration in Home Assistant (HA): panel settings, the arming schedule, devices, user codes and
the texts shown on the keypads. No Windows PC is needed.

We are not copying OLink feature by feature. Section 7 lists what stays out, and why.

### It is done when

- Every setting in section 6 marked "yes" can be read in HA, and changed where the table says so.
- A change is reported as saved only after it was read back from the panel and matched.
- An interrupted change never leaves the panel in service mode without a visible warning.
- PIN codes never appear in logs, entity states, exports or browser responses.

## 2. How sure we are

Each function has a source label:

| Label | Meaning |
|---|---|
| **M** | Described in Jablotron's JA-80K installation or user manual |
| **O** | Found by disassembling OLink. Read from its code only, never seen on the bus |
| **R** | The integration already receives this data; most of it is thrown away today |
| **?** | A guess that must be tested first |

M and O tell us what to send. Neither shows exactly what the panel answers, so every write needs a
live trial (section 9) before it is released.

## 3. Facts that shape the design

1. **Settings are written as keypad keys.** To change a setting, OLink sends the same digit sequences that the
   manual gives for the keypad (O). The record number plus the value is the sequence: record 21, value 4 → `214`.
2. **Settings are read as a dump.** Pressing "Get settings" (key byte `8A`) in maintenance mode returns `E6`
   records whose numbers mirror the sequences: `E6 02 01 04` is `214` (R). The integration keeps
   the arm-without-code setting, the system split, devices, reactions and codes, and discards the rest.
3. **Keypad texts have their own protocol.** They are not key sequences. Holding `?` on a keypad edits only that keypad.
   OLink uses `EC` frames, and the panel stores the texts (O).
4. **There are two modes.** Both need the panel to be fully disarmed (M).

   | Mode | Entered with | Allows |
   |---|---|---|
   | Maintenance | `*0` + master code | Clock, schedule, bypass, tests, reading settings |
   | Service | `*0` + service code | Everything else |

5. **The house is not protected in either mode.** The panel does not raise alarms. Service mode may
   also be reported to a monitoring centre, and leaving it resets the yearly-inspection date (M).
6. **More than 10 wrong codes in a row trigger a tamper alarm** (M). A code must never be retried blindly.
7. **A repeated digit changes the meaning.** Sending a key twice inside `6112 21` programs something else.
   The current "send again until acknowledged" behaviour must not be used for programming.
8. **`#` has two meanings.** It cancels an unfinished sequence; with nothing to cancel, it leaves the mode.

## 4. Approaches considered

| | Approach | For | Against |
|---|---|---|---|
| **A** (recommended) | Key sequences for settings, `EC` frames only for texts, one admin page in HA | Settings are documented by Jablotron; the same method OLink uses; changes are grouped into one short session | Needs a custom page; slow (one key at a time) |
| B | A `select`, `number` or `switch` entity for every setting | No custom page | About 40 switches that any automation could flip. Each flip would put the panel in service mode and drop protection. Codes and texts do not fit entities |
| C | OLink's `EC` block transfers for everything | Probably faster | Not decoded, not documented, and a wrong block could damage more than one setting |
| D | Run OLink itself in Wine or a virtual machine | Complete | Needs the cable for itself, so HA is offline meanwhile; it is not a replacement |

**Recommendation: A.**

## 5. Design

### 5.1 What the administrator sees

A page called **Jablotron 80** in the HA sidebar, titled "Jablotron 80 setup", for administrators only. One page serves
all installations. Tabs: *Settings*, *Schedule*, *Devices*,
*Codes*, *Keypad texts*, *Backup*.

1. **Read from panel.** This also needs maintenance mode, so the panel must be disarmed and is briefly not protecting.
   Values appear with the time they were read. Before the first read the page is empty; it never
   shows factory defaults as if they were real.
2. **Edit.** Changes stay in the browser. Nothing is sent.
3. **Review.** A list of old → new values, plus warnings such as "HA will need a code to arm after this".
4. **Apply.** The page says the panel must be disarmed and that the house is not protected meanwhile, then
   shows progress.
5. **Result.** Each change ends as *saved*, *not saved*, or *unknown*. A failed change is never hidden by a later success.

No service actions are offered, so automations cannot change the configuration. The clock is the one exception:
a "Set panel clock" button entity, disabled by default. Automations can press it, and it can only set HA's current time.

### 5.2 Parts

| Part | Job |
|---|---|
| `programming/registry.py` | Table of every function: name, record, options, mode, access level, warning. Page, validation, sequence and read-back all come from this table |
| `programming/snapshot.py` | Turns the `E6` dump into values. Knows "not received" from "zero" |
| `programming/session.py` | The only code that enters a mode, sends programming keys and leaves again |
| `programming/texts.py` | Reads and writes texts with `EC` frames |
| `programming/api.py` | Admin-only WebSocket commands. Requests carrying a PIN use HTTP POST, like today's `user_code_api.py` |
| `frontend/jablotron-setup-panel.js` | The page |

### 5.3 One programming session

1. Check: the panel is disarmed, nobody is using a keypad, no other session or command is running.
2. Pause HA's own traffic. The automatic detector query and arm/disarm from HA are refused with a clear message.
3. Enter the mode, sending the code **once**. Continue only when the panel's status frame shows that mode.
   If the panel refuses, stop. The user must start again.
4. Read the settings again and compare them with what the page was based on. If somebody changed one of them meanwhile,
   stop and show it.
5. Send one sequence at a time, one key at a time. Wait for each key's echo. **Never resend a digit.**
6. If a key gets no answer or an unexpected one, stop sending. Do not guess what the panel accepted.
7. Leave with `#`, and check the status frame. Press again only while it still shows the mode, a few times at most.
8. Read everything back and set each result.
9. If the panel is still in the mode, raise a persistent HA notification and a repair issue:
   "Panel is in service mode. Press # on the keypad."

One session uses one mode. Changes that need more run as separate sessions: user codes first (`*6` works while
disarmed, outside both modes, so steps 3 and 7 are skipped), then maintenance, then service.

If HA stops during a session the panel stays in the mode. The status frame shows this on the next start, and the
warning in step 9 appears. HA does not press `#` by itself then, because an installer may be at the keypad.

### 5.4 Keypad texts

A text number is `group × 100 + position`. The panel has room for 8 groups:

| Group | Texts | Useful examples |
|---|---|---|
| 0 | 1–50 device names | "KITCHEN" |
| 2 | 201–206 panel, service code, communicator, keypad, monitoring centre | |
| 3 | 300 master code, 301–350 user names | "ANNA" |
| 4 | 401–426 status texts | |
| 5 | 501–556 event texts, including PGX (526) and PGY (527) | "GATE" |
| 6 | SMS keywords | |
| 7 | 701–721 display texts; 720 is the idle line | "HOME" |

Frames (O). The last two bytes are the usual CRC and `FF`:

```
Read group 0:                EC 40 0C 00 5B FF
Panel answers, per text:     EC 2g ii <text> .. crc FF      g = group, ii = position
Panel, end of group:         EC 00 00 .. crc FF
Write device 5 = "KITCHEN":  EC 60 05 4B 49 54 43 48 45 4E 00 21 FF
Write idle line = "HOME":    EC 67 14 48 4F 4D 45 00 4F FF
Wake/identify first:         E8 0D 22 FF                    an E5 reply is expected
```

- Only changed texts are written. All texts are saved to a backup before the first write.
- Keypads copy the texts by listening while the panel is being read. They must be awake (cover open), and wireless
  keypads must be connected to the bus cable. The page explains this and has a **Send to keypads** button, which
  simply reads all texts again.
- HA can confirm what the **panel** stored. It cannot read a keypad's own memory, so the page asks the user to look.
- "Copy names from HA" and "Copy names to HA" save typing device and user names twice.
- Until the character set is known, only capital letters `A–Z`, digits, space and basic punctuation are accepted.
  The length limit is also unknown (16 is a guess).

### 5.5 Security

- Only HA administrators can open the page or call its API. The server checks this, not only the page.
- The service code is already in the imported code table. It is used from there and never shown or asked for in the browser.
- Stored PINs follow the existing options in `ENCRYPTION.md`. PINs shown on the page are only "set" or "not set".
- The programming log records who changed which setting and when. It records "code changed", never the code.
- Key and code hiding in debug logs stays on, and covers programming sequences too.

### 5.6 Effects on the rest of the integration

After a verified change the integration imports devices, reactions, codes and "arm without code" again, so its entities follow.
Settings that change how HA itself can control the panel show a warning in the review step:

| Setting | Effect on HA |
|---|---|
| `300` arm without code off | HA must send a code to arm |
| `6951` code **and** card | HA has no card, so it cannot disarm for users who have both |
| `6971` service mode needs both codes | HA cannot enter service mode until that is supported; see section 7 |
| `23x`/`24x` PG functions | PGX and PGY may no longer follow HA's commands |

### 5.7 Testing

- A simulated panel gets modes, settings, texts, lost keys, refused codes and power loss mid-session. All failure rules in
  5.3 are tested against it, without hardware.
- Every registry entry gets a round-trip test: sequence → simulated panel → dump → same value.
- Captured answers from the live trials become test data, with PINs replaced.
- A function stays read-only in releases until its live trial has passed.

## 6. Functions we will support

Phase numbers refer to section 8. "Mode": M = maintenance, S = service, – = disarmed, no mode.

### 6.1 Panel settings

| Function | Sequence | Read record | Mode | Source | Phase |
|---|---|---|---|---|---|
| Exit delay | `20x` | `E6 02 00` | S | M R | 3 |
| Entrance delay | `21x` | `E6 02 01` | S | M R | 3 |
| Alarm length | `22x` | `E6 02 02` | S | M R | 3 |
| PGX function | `23x` | `E6 02 03` | S | M R | 3 |
| PGY function | `24x` | `E6 02 04` | S | M R | 3 |
| Phone numbers editable in maintenance mode | `25x` | `E6 02 05` | S | M ? | 3 |
| Radio interference indication | `26x` | `E6 02 06` | S | M ? | 3 |
| Radio supervision | `27x` | `E6 02 07` | S | M ? | 3 |
| Reset jumper: **turn on only** | `281` | `E6 02 08` | S | M ? | 3 |
| Arm without a code | `30x` | `E6 03 00` | S | M R | 3 |
| Show triggered detectors | `31x` | `E6 03 01` | S | M R | 3 |
| Alarm confirmation by a second detector | `32x` | `E6 03 02` | S | M R | 3 |
| Beeps: exit delay, partial exit delay, entrance delay | `33x` `34x` `35x` | `E6 03 03`–`05` | S | M R | 3 |
| Siren chirp when arming | `36x` | `E6 03 06` | S | M R | 3 |
| Siren sounds in every alarm | `37x` | `E6 03 07` | S | M R | 3 |
| Wireless siren | `38x` | `E6 03 08` | S | M R | 3 |
| Bypass must be approved with `*` | `39x` | `E6 03 09` | S | M R | 3 |
| Final-door detectors | `65x` | `E6 06 05` | S | M R | 3 |
| Automatic summer time | `680x` | `E6 06 08 00` | S | M R | 3 |
| Tamper only on change | `681x` | `E6 06 08 01` | S | M R | 3 |
| PG control with `*8`/`*9` | `682x` | `E6 06 08 02` | S | M R | 3 |
| Permanent status display | `683x` | `E6 06 08 03` | S | M R | 3 |
| Audible tamper when disarmed | `684x` | `E6 06 08 04` | S | M R | 3 |
| Record PG changes in memory | `685x` | `E6 06 08 05` | S | M R | 3 |
| Yearly inspection reminder | `690x` | `E6 06 09 00` | S | M R | 3 |
| Indicate one alarm only | `691x` | `E6 06 09 01` | S | M R | 3 |
| Arm with the service code | `692x` | `E6 06 09 02` | S | M R | 3 |
| Audible panic alarm | `693x` | `E6 06 09 03` | S | M R | 3 |
| Higher radio sensitivity | `694x` | `E6 06 09 04` | S | M R | 3 |
| Code and card together | `695x` | `E6 06 09 05` | S | M R | 3 |
| Audible 24-hour alarm | `696x` | `E6 06 09 06` | S | M R | 3 |

The meaning of each read record is derived from the numbering. One comment in today's code disagrees: it calls `E6 03 06`
"reset enabled", while the numbering and OLink's own table make it the siren chirp (`36x`). Record `E6 02 09` is not a
setting to change: OLink names it "Number of wired inputs". Trial T1 compares every record with what the keypad or OLink
shows.

### 6.2 Clock, schedule and daily functions

| Function | How | Mode | Source | Phase |
|---|---|---|---|---|
| Set the panel clock from HA's time | `4hhmmDDMMYY` | M | M R | 2 |
| Automatic arming schedule, 10 slots | `64n a hh mm`; empty a slot with `64n0` | M | M R | 2 |
| Bypass devices: once, permanently, or cancel all | `1` menu in maintenance mode: arrows, then `2`, `3` or `4` | M | M ? | 6 |
| PGX and PGY control | Exists today | – | M | done |
| Online events | Exists today, as entities and logbook | – | R | done |
| Service, maintenance and normal mode | Handled by the session, not offered as a manual switch | – | M | 1 |

Bypass comes late because it moves through a menu. The keypad display must be read after every key, and a wrong step
switches off protection for the wrong detector.

### 6.3 Devices

| Function | How | Mode | Source | Phase |
|---|---|---|---|---|
| List: address, type, serial number, reaction, section | Settings dump | M | R | 1 |
| Reaction and section | `61 nn r s` | S | M R | 4 |
| Name | HA name, and the keypad text in group 0 | S | O | 5 |
| Add a wireless device by production code | `60 nn xxxxxxxx`, only at an empty address | S | M R | 6 |
| Replace or remove a device | `60 nn` + new code or eight zeros; the address must be typed to confirm | S | M R | 6 |
| Low battery per device; one shared radio level for the panel | Exists today | – | R | done |

Removing a device leaves the HA entities in place until the user removes them, so history and automations are not lost by a mistake.

### 6.4 User codes

| Function | How | Mode | Source | Phase |
|---|---|---|---|---|
| List: position, name, has code, has card, reaction, section | Settings dump, PINs hidden | M | R | 1 |
| Reaction and section | `62 nn r s` | S | M R | 4 |
| Set or replace a user code | `*6 MC nn NC` (MC = master code) | – | M | 4 |
| Remove one user's code and card | `*6 MC nn 0000` | – | M | 4 |
| User name | Text in group 3 | S | O | 5 |

OLink seems to write codes in service mode as `63 nn <code>` (O ?). The manual does not mention it, so the documented
`*6` sequence is used. HA rejects a code already used at another position before sending anything.

### 6.5 Keypad texts and backup

| Function | How | Mode | Source | Phase |
|---|---|---|---|---|
| Read all texts | `EC 40 0C g` | M or S | O | 5 |
| Edit any text | `EC 6g ii text 00` | S | O | 5 |
| Send texts to the keypads | Read all texts while the keypads listen | M or S | O | 5 |
| Restore a text to the last backup | Same as edit | S | O | 5 |
| Download a backup | A file with settings, schedule, devices and texts. **No PINs and no card numbers**. Texts are included from phase 5 | – | – | 3 |
| Restore from a backup | Loads the file as edits; the user still reviews and applies them | S | – | 6 |
| Print or share a report | Page view of the backup | – | – | 6 |

### 6.6 Door contact on the JA-80E keypad

The JA-80E can sound a chime when the contact on its `IN` input opens. Switching the chime on or off is done in the
keypad's own menu. The panel is not involved, and HA cannot change it.

HA can react to the contact, though. Tested on a real JA-80K on 2026-12-29 by listening only, disarmed, chime off: each
of four openings put one `C5 FF` on the bus, and closing put nothing. This fits the manual: the input reports only the moment
it is triggered, and two keypads cannot be told apart. The integration ignores `C5` today.

It becomes an HA **event entity** "Keypad door contact" with the event `opened`. It is no door sensor: HA cannot know that
the door is still open or was closed. A chime on a speaker is then an ordinary automation. This is a separate small
change, independent of the phases.

## 7. Functions we will not support

"Never" means the reason will not change. "Not now" can be reconsidered.

| Function | Decision | Reason |
|---|---|---|
| Turn the reset jumper off (`280`) | Never | If a code is later lost, there is no way back into the panel. The page can only turn the reset on |
| Reset the master code to 1234 (`291`) | Never | Sets a publicly known code on a working alarm |
| Erase all codes (`*6 MC 00 0000`) or all devices | Never | One wrong press removes the whole setup. Removing one by one is enough |
| Turn on engineer reset (`6861`) | Never | After a confirmed alarm the panel locks until a monitoring centre gives a code. HA shows whether it is on |
| Change the master code (`*5`) | Not now | HA uses this code itself. A failure halfway leaves HA with the wrong code, and more attempts lead to a tamper alarm. It takes one minute on the keypad; then update it in HA |
| Change the service code (`5 NC NC`) | Not now | Same problem, and HA would also lose the way to fix it |
| Service mode with both codes (`697x`) | Not now, shown only | The exact entry sequence is not tested. If it is on, HA offers reading and maintenance functions only |
| Change the system split (`66x`) | Not now, shown only | It changes the meaning of sections, reactions and PG functions, and which HA entities exist. It is normally chosen once, at installation |
| Social alarm (`687x`) | Not now, shown only | The manual reserves it for future use; only later OLink versions show it |
| Enrol by learning (`1`) | Not now | The person must be at the device within a time limit anyway. Adding by production code does the same job |
| Enrol the panel to UC/AC modules or a second panel (`290`, `299`) | Not now | Rare, needs both units in hand, and cannot be checked by reading back |
| Read a new access card | Not now | The card must be held to a keypad. The keypad already does this with `*6` |
| Guided signal test (`298`) | Not now | Every device must be triggered by hand next to a keypad. HA already has one shared radio-level sensor |
| Radio interference chart | Not now | The frames behind OLink's chart are not decoded |
| Stored event memory (last 255 events) | Not now | OLink's request for it is not decoded; stepping through 255 events with `*4` is slow. HA keeps its own history from the day it is installed. **This is the first candidate to add later** |
| On-screen keypad | Not now | It would let users program without the checks in 5.3. HA already has arm, disarm and PG controls |
| Raw key or packet sending | Never | Same reason, with fewer limits |
| GSM, LAN and phone communicator settings | Not now | A separate device with its own large tables. The write format is not decoded. An error could silently stop alarm calls |
| Monitoring centre settings | Never | They belong to the monitoring company and are locked with its code |
| Remote access by SMS or OLink's internet service | Never | HA has its own remote access and notifications |
| JA-82Y firmware upgrade | Never | An interrupted upgrade can destroy the module, and we have no way to test it |
| Upload a picture to the keypad | Not now | Cosmetic, limited to certain keypads, format not decoded |
| Keypad's own menu: language, door chime on or off | Never | Stored in the keypad and not reachable over the bus. Hold `*` while the keypad is powered up. What HA can do is react to the door contact on the keypad's `IN` input, see 6.6 |
| Building map | Never | HA dashboards do this better |
| OLink database import | Not now | Everything can be read from the panel itself |
| Other panels: JA-82K, JA-80 variants with other limits | Read-only at first | Only the JA-80K manual was used. Writing is enabled per panel model after a trial |

## 8. Phases

Each phase is useful alone and becomes its own pull request. Nothing starts before this document is approved.

| Phase | Result | Needs trial |
|---|---|---|
| **0** | Merge the open fixes this depends on: #242–#246 (keypad in use, code resend, reload, bad frames, failed commands) | – |
| **1** | Admin page that reads and shows everything. No writing. Session handling, tested in the simulator | T1 |
| **2** | Clock and schedule. Lower risk: maintenance mode only | T2 |
| **3** | Panel settings, and backup download | T3 |
| **4** | Reactions, sections and user codes | T4 |
| **5** | Keypad texts and names. Text *reading* can move up to phase 1 if T5a succeeds early | T5 |
| **6** | Add and remove devices, bypass, restore from backup, report | T6 |

## 9. Live trials

Done with somebody at the panel, a keypad in reach and the monitoring centre informed, if there is one. Bus traffic is recorded. The recording
contains PINs, so it stays private.

| Trial | What | Answers |
|---|---|---|
| T1 | Read settings. Compare every value with the keypad or OLink | Are the record meanings right? Which are missing for this firmware? |
| T2 | Set the clock. Then write, change and empty one unused schedule slot | What does the panel answer to an accepted sequence, a refused one and an unfinished one? |
| T3 | Enter service mode, change exit-delay beeps `331` → `330` → `331`, leave | Same questions in service mode. Does `#` behave as described? |
| T4 | On an unused position: set a code, change its reaction, remove it | Is `*6` confirmed the same way? |
| T5a | Read all 8 text groups, change nothing | Text length, character set, number of texts, whether maintenance mode is enough |
| T5b | Change one device name, read it back, restore it | Is the write frame right? Does it reset other texts? Do keypads take it over? |
| T6 | Add, move and remove a spare detector | Are production codes accepted, and do entities follow? |

T5b carries the most uncertainty. An OLink message says that setting texts resets all of them to default. We do not know
when that applies, so T5b runs only after T5a has saved every text.

If T5b fails, recording OLink itself while it writes one text would settle the format.

## 10. Decisions (confirmed 2026-12-29)

1. Changing the master and service codes stays on the keypad.
2. The system split and the communicators are left out for now.
3. Configuration is available on the admin page only, not to automations.
4. Texts come in phase 5. They do not depend on phases 2–4, so they can still be moved.

# Jablotron 80 alarm panel setup

The page **Jablotron 80 alarm panel setup** is for administrators. It shows and changes what is stored in the control panel: settings,
the clock and the arming schedule, devices, reactions and user codes. It also chooses which of the panel's devices and
codes Home Assistant has.

The meaning of the values comes from the JA-80K installation manual and was compared with one real JA-80K.
Other panels and firmware versions may differ, so compare important values with your keypad.

## Opening the page

Go to **Settings > Devices & services > Jablotron 80**, then either:

- open the device **JA-80K** and press **Visit** (Home Assistant chooses this word), or
- press the gear of the installation and follow the link **Jablotron 80 alarm panel setup** at the top of the options.

<img src="examples/setup_page_device.png" alt="The Visit button on the page of the JA-80K device" width="700"/>

With several installations the gear opens the page of its own installation. **Visit** opens the first one, and a list on the
page lets you choose another. Installations with the same name show their serial port too. To give them better names, rename them under **Settings > Devices & services > Jablotron 80**.

<img src="examples/setup_page_settings.png" alt="Settings on the Jablotron 80 alarm panel setup page" width="700"/>

<img src="examples/setup_page_devices.png" alt="Devices on the Jablotron 80 alarm panel setup page" width="700"/>

The names and values in the pictures are made up.

## Reading

1. Disarm the whole system.
2. Open the page and press **Read from panel**.
3. Do not use the keypads until it is finished. It can take a minute or two.

Home Assistant puts the panel into maintenance mode with the master code from the integration's settings, asks for the
settings, and leaves the mode again. **The alarm does not protect the house during that time**, and arming or disarming from
Home Assistant is refused. The values are kept until the integration is reloaded or Home Assistant restarts.

- **Not received**: the panel did not send this value, or it got lost. Above a list it names the missing addresses,
  positions or slots. Read again. Some panels do not send everything.
- **Unknown (7)**: the panel sent a value that the manual does not describe.
- **Unrecognised records**: data whose meaning is not known.

## Changing the panel

Every change needs a reading first. The buttons that write the changes of a tab are at its top. The page lists old and new values and asks before it sends anything.

| What | Where | Mode of the panel |
|---|---|---|
| Clock, to the nearest minute of Home Assistant's time | Clock and schedule | maintenance |
| Automatic arming schedule | Clock and schedule | maintenance |
| Settings | Settings | service |
| Reaction and section of a device or a code | Devices, Codes | service |
| Add a wireless device by its production code, or remove one | Devices | service |
| Set, replace or remove a user's code | Codes | none, only disarmed |

<img src="examples/setup_page_schedule.png" alt="Clock and schedule on the Jablotron 80 alarm panel setup page" width="700"/>

The panel must be disarmed, and **does not protect the house meanwhile**. Do not use the keypads. **Service mode** may also be
reported to a monitoring centre, so tell it first. Leaving service mode restarts the panel's yearly inspection reminder.
Home Assistant knows the service code from the reading.

Below a setting you see what the chosen value does. **What do the reactions and sections mean?** on the **Devices** and
**Codes** tabs explains those, and what A, B and C mean with the system split of your panel. Where
sections do nothing, e.g. for codes with partial arming, the page does not offer them. The reaction *PG control* has an
output instead of a section.

**Write to panel** sends the changes of all tabs together, except the schedule. Before writing, Home Assistant reads the
panel again and stops if somebody changed one of these values at the keypad. Afterwards it reads everything back, and shows
for each change:

- **saved**: the panel returned the new value.
- **NOT saved**: the panel returned another value.
- **not sent**: an earlier change failed, so this one was not tried.
- **unknown**: it could not be read back. Read again, or look at the keypad.

No key is ever sent twice, because a repeated digit could program something else. If somebody presses a key meanwhile, Home
Assistant stops typing. It also tells you if any other value changed.

### System split

This setting decides what the sections A, B and C mean, so it changes much more than itself: which detectors are armed when, what a
code or a keyfob controls, some actions of the schedule, some functions of the outputs, and the alarm entities of Home Assistant.

- It is written alone. Before that, the page lists everything that will mean something else.
- Home Assistant then starts the integration again, so that its alarm entities match. With **Split** there are two of them. Entities
  of sections that do not exist any more are removed. Dashboards and automations that use the alarm may need changes.
- Afterwards, check the sections of all devices and codes, then arm and disarm once and look whether the right detectors are active.
- If the split was changed at the keypad, press **Read from panel**. Home Assistant then follows in the same way.

A backup can only be loaded with the system split that it was made with.

### User codes

**Remove…** in the row of a user removes the code and the card of that position from the panel. Once the panel has confirmed it, Home
Assistant forgets the user too, together with the entity. The integration starts again for that, so its entities are
unavailable for some seconds. To keep a user in the panel but not in Home Assistant, untick **In HA** instead.

A code that is already in use is refused before anything is sent. If a
person saved the old code in their Home Assistant account ([USER-CODES.md](USER-CODES.md)), they have to change it there.
Cards can only be added at the keypad.

### Clock

If the setting *Automatic summer time* is on, the panel itself moves its clock on 31 March and 31 October, which are
usually not the days of the official change. Set the clock again on the official day, or switch the setting off.

For automations there is a button **Set panel clock** on the JA-80K device. It is disabled at first. Enable it only if you
accept that every press takes the panel into maintenance mode for a moment. It fails if the panel is not disarmed.
Nothing else of the setup is available to automations.

### What cannot be changed here

- The master and the service code: a failure halfway would lock out Home Assistant. Change them at the keypad, and the
  master code in the integration too.
- Engineer reset, social alarm, and service mode with two codes.
- The reset jumper can only be switched on. It is the way back into the panel after a lost code.

## Backup

**Download backup** saves what the page shows, and the keypad texts if they were read. It contains no codes and no card numbers.

**Load backup…** puts the old settings, reactions and schedule into the fields. Check them, then write them. A reaction is only
taken over if the same device is still at its address. Keypad texts are taken over too if you read them first. Codes and
devices are not restored.

## Keypad texts

The **Keypad texts** tab shows the texts of the keypads. This works only with a serial cable (JA-80T). 
Only a GSM or LAN communicator stores the texts. If you have one, the first **Read from panel** also asks it for the texts,
and **Read keypad texts** asks for them again. Without one, see
[If the texts cannot be read](#if-the-texts-cannot-be-read).
It is experimental: the format comes from analysing OLink, so please check the texts against your keypad.

<img src="examples/setup_page_texts.png" alt="Keypad texts on the Jablotron 80 alarm panel setup page" width="700"/>

To change texts, edit them and press **Write texts to communicator**. **Use the names of Home Assistant** fills in the names of the
devices and users that Home Assistant has, in capital letters. Latin letters lose their accents there.

- Read the texts and download a backup first. Writing is new, and texts can get lost.
- A text has up to 16 characters, or as many as the old one. Cyrillic letters worked on a real keypad.
  Greek and accented letters are sent in the same way but were not tried yet. A keypad may not have all letters, so try one text first.
- The panel goes into service mode, so it must be disarmed, and the service code must be known (see above).
- Every text is sent once. The page then reads all texts and shows which ones were saved, and which others changed too.
- A keypad copies the texts while the communicator sends them, and only when it is awake. If it still shows the old text, open its
  cover and press **Read keypad texts**.

### If the texts cannot be read

Without a GSM or LAN communicator the texts are only in the keypads. A keypad can receive texts, but nobody can read them out of
it; OLink cannot either. This was tried with a JA-80K without such a communicator: sending new texts to the keypad worked.
At the first **Read from panel**, Home Assistant looks which devices answer on the bus. If there is no communicator among them,
it does not ask for texts, and remembers that. The fields then show what was sent from Home Assistant before, also after a restart. An empty field does not mean that the keypad
has no text, and a text that was changed at the keypad is not known. To change texts:

1. Open the covers of all keypads, so that they are awake. A wireless keypad has to be connected to the bus cable.
2. Fill in only the texts that you want to change, and press **Send texts to keypads**.
3. Check the texts at the keypads. They do not confirm anything, so the page can only say **sent**.

**Send all again** sends all of these texts once more, for example to a new keypad. **Try to read the texts** asks for them in
any case, also in service mode, for example after a communicator was added.

If the panel does not answer, the log has a line with the kinds of the panel's answers and its version. Add it if you report a problem; it contains no
codes.

## Choosing the devices and codes in Home Assistant

The panel reports how many wired inputs it has and which wireless devices are enrolled, so Home Assistant does not ask for
a number when you add the integration. Set unused inputs to **Empty** there.

Later on, for example after a detector or a user code was added, press **Read from panel** and open the **Devices** or
**Codes** tab:

- Tick a device to add it, and choose its name and type. For a code, choose a name. Untick it to remove it with its entities.
- To rename something that Home Assistant already has, use its settings in Home Assistant.
- **Not in the panel any more** means that the device was removed from the panel. Untick it to remove it here too.

**Save to Home Assistant** changes only Home Assistant. The integration starts again, so its entities are unavailable for
some seconds.

The page shows only whether a user has a code or a card. PINs and card numbers never reach the browser.

## Messages

| Message | What to do |
|---|---|
| The alarm panel is not connected. | Check the cable and the serial port. |
| Disarm the whole system first, and leave service or maintenance mode. | Disarm all sections. If somebody works in service mode, wait until they are done. |
| Somebody is using a keypad. | Wait 10 seconds after the last key press, then try again. |
| The panel is busy with another command. | Try again. If it stays, reload the integration. |
| The panel did not answer every key. | Try again. The code was not entered completely, so this does not count as a wrong code. |
| The panel did not enter maintenance mode. | Usually the master code was changed on the keypad. Correct it in the integration. |
| The panel could not be read after this change. | The master code is right. Press **Read from panel** and look whether the code was changed. |
| The panel did not enter service mode. | The service code was probably changed at the keypad. Read from the panel, then try again. |
| This panel wants the service and the master code for service mode. | Only reading, the clock, the schedule and user codes work. |
| The panel refused a code 3 times. | Correct the code first, then reload the integration. After 10 wrong codes in a row the panel raises a tamper alarm, so Home Assistant stops at 3. |
| The values on this page are not the latest ones. | The panel was read again in the meantime. Check the values, then try again. |
| Somebody changed this in the panel since it was read. | Check the new values, then try again. |
| These texts cannot be written. | Use 1 to 16 letters, digits and common signs in the texts with these numbers. |
| The panel refused a text, or did not confirm a text. | The rest was not sent. Look which texts were saved, then try the others again. Please report it if it happens again. |
| The panel did not send all of its settings. | Try again. The previous values stay on the page. |
| The panel may still be in service or maintenance mode. | Look at the keypad and press `#` until the normal display returns. A notification and a repair issue remind you, and disappear by themselves when the mode ends. |

## If a value differs from your keypad

1. Read the settings on the page.
2. Compare each value with the keypad, OLink or your installation notes. On the **Devices** tab, compare the number of
   wired inputs too.
3. Report differences with the panel type, the name of the setting, and both values. Add the *Unrecognised records*.

Do not post recordings of the panel's bus or raw debug logs. They contain PINs in readable form.

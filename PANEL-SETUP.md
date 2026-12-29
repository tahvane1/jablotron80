# Alarm panel setup

The page **Alarm panel setup** is for administrators. It shows what is stored in the control panel:
settings, the automatic arming schedule, devices and user codes. **The clock and the schedule can be changed too; everything else in the
panel is read-only.** It also chooses which of the panel's devices Home Assistant has.

The meaning of the values comes from the JA-80K installation manual and was compared with one real JA-80K.
Other panels and firmware versions may differ, so compare important values with your keypad.

## Opening the page

Go to **Settings > Devices & services > Jablotron 80**, then either:

- open the device **JA-80K** and press **Visit** (Home Assistant chooses this word), or
- press the gear of the installation and follow the link **Alarm panel setup** at the top of the options.

<img src="examples/setup_page_device.png" alt="The Visit button on the page of the JA-80K device" width="700"/>

With several installations the gear opens the page of its own installation. **Visit** opens the first one, and a list on the
page lets you choose another. Installations with the same name show their serial port too. To give them better names, rename them under **Settings > Devices & services > Jablotron 80**.

<img src="examples/setup_page_settings.png" alt="Settings on the alarm panel setup page" width="700"/>

<img src="examples/setup_page_devices.png" alt="Devices on the alarm panel setup page" width="700"/>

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

## Changing the clock and the schedule

On the **Clock and schedule** tab:

<img src="examples/setup_page_schedule.png" alt="Clock and schedule on the alarm panel setup page" width="700"/>

- **Set to Home Assistant's time** sets the panel's clock to the nearest minute.
- Choose an action and a time for a slot of the schedule, then press **Write schedule to panel**. The page lists old and new
  values and asks before it sends anything. The actions depend on the panel's system split.

The panel must be disarmed, and does not protect the house meanwhile. Before writing, Home Assistant reads the schedule
again and stops if somebody changed one of these slots at the keypad. Afterwards it reads everything back, and shows for each change:

- **saved**: the panel returned the new value.
- **NOT saved**: the panel returned another value.
- **not sent**: an earlier change failed, so this one was not tried.
- **unknown**: it could not be read back. Read again, or look at the keypad.

No key is ever sent twice, because a repeated digit could program something else.

If the setting *Automatic summer time* is on, the panel itself moves its clock on 31 March and 31 October, which are
usually not the days of the official change. Set the clock again on the official day, or switch the setting off.

For automations there is a button **Set panel clock** on the JA-80K device. It is disabled at first. Enable it only if you
accept that every press takes the panel into maintenance mode for a moment. It fails if the panel is not disarmed.
Nothing else of the setup is available to automations.

## Choosing the devices in Home Assistant

The panel reports how many wired inputs it has and which wireless devices are enrolled, so Home Assistant does not ask for
a number when you add the integration. Set unused inputs to **Empty** there.

Later on, for example after a detector was added, press **Read from panel** and open the **Devices** tab:

- Tick a device to add it, and choose its name and type. Untick it to remove it with its entities.
- To rename a device that Home Assistant already has, use the settings of the device in Home Assistant.
- **Not in the panel any more** means that the device was removed from the panel. Untick it to remove it here too.

**Save to Home Assistant** changes only Home Assistant. The integration starts again, so its entities are unavailable for
some seconds. The devices you keep also get their current reaction, section and serial number from the panel.

New user codes are not added this way yet.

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
| The panel refused the master code 3 times. | Correct the code first, then reload the integration. After 10 wrong codes in a row the panel raises a tamper alarm, so Home Assistant stops at 3. |
| The values on this page are not the latest ones. | The panel was read again in the meantime. Check the values, then try again. |
| Somebody changed the schedule in the panel since it was read. | Check the new values, then try again. |
| The panel did not send all of its settings. | Try again. The previous values stay on the page. |
| The panel may still be in maintenance mode. | Look at the keypad and press `#` until the normal display returns. A notification and a repair issue remind you, and disappear by themselves when the mode ends. |

## If a value differs from your keypad

1. Read the settings on the page.
2. Compare each value with the keypad, OLink or your installation notes. On the **Devices** tab, compare the number of
   wired inputs too.
3. Report differences with the panel type, the name of the setting, and both values. Add the *Unrecognised records*.

Do not post recordings of the panel's bus or raw debug logs. They contain PINs in readable form.

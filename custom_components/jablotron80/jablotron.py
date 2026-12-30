import queue
import select
import time
import datetime
from dataclasses import dataclass, field
from typing import List, Any, Optional, Union
import asyncio
from concurrent.futures import ThreadPoolExecutor
import logging
import serial

from custom_components.jablotron80.const import DEVICE_CONTROL_PANEL

LOGGER = logging.getLogger(__package__)
expected_warning_level = logging.WARN
verbose_connection_logging = False
_loop = None  # global variable to store event loop

# #165/#97: how long the packet loop waits before retrying after a failed
# reconnect, so a dropped USB/serial link is retried (not abandoned) and the
# integration recovers automatically once the device returns.
RECONNECT_BACKOFF_SECONDS = 5

# #167/#168: the automatic detector query presses '?' (ESC) on the shared bus, which cancels whatever a
# person is typing on a keypad (a code, an arm/bypass sequence). Key presses (0x80-0x8F) and the panel's
# keypad beeps (0xA0-0xAF) that we did not cause ourselves mean somebody is using a keypad, so no
# automatic query is started or sent until the bus has been free of them for this long.
KEYPAD_HOLDOFF_SECONDS = 10.0
# For this long after one of our own key presses, a frame with that same key is taken as its echo and a
# beep as the panel's answer to it. Any other key is somebody else's, however recently we wrote.
OWN_KEYPRESS_ECHO_SECONDS = 2.0

# Time-based, ack-independent staleness sweep (issue #153 follow-up). With many
# detectors open at once the "?" detail-query response can overflow and never get
# acked, so the query-gated _update_device() never runs and a detector the panel
# has stopped reporting (e.g. a closed door) stays stuck active=True. The panel's
# status-text reports DO come through, so we record the last time each device was
# reported active and deactivate any active device not re-reported within the
# timeout. This ONLY deactivates, never activates. 120s is ~3 worst-case cycles.
DEVICE_STALE_TIMEOUT_SECONDS = 120
STALE_SWEEP_INTERVAL_SECONDS = 10

# How long one wait for data from the JA-82T may block its thread. Closing the device does not wake up a
# read() that is already waiting, so without a limit the thread would be stuck as long as the panel is silent.
HID_READ_TIMEOUT_SECONDS = 1.0


from typing import Any, Dict, Optional, Union, Callable
from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.const import EVENT_HOMEASSISTANT_STOP

if __name__ == "__main__":
    from const import (
        CONFIGURATION_SERIAL_PORT,
        # 		CONFIGURATION_NUMBER_OF_DEVICES,
        CONFIGURATION_PASSWORD,
        CENTRAL_UNIT_MODEL,
        MANUFACTURER,
        MAX_NUMBER_OF_DEVICES,
        CONFIGURATION_DEVICES,
        CONFIGURATION_CODES,
        CABLE_MODEL,
        CABLE_MODEL_JA82T,
        CABLE_MODEL_JA80T,
    )
    import hid_identity
    from errors import JablotronException
else:
    from . import hid_identity
    from .errors import JablotronException
    from .const import (
        CONFIGURATION_SERIAL_PORT,
        CONFIGURATION_NUMBER_OF_WIRED_DEVICES,
        CONFIGURATION_QUIETEN_EXPECTED_WARNINGS,
        CONFIGURATION_VERBOSE_CONNECTION_LOGGING,
        CONFIGURATION_QUERY_DETECTOR_ACTIVITY,
        DEFAULT_CONFIGURATION_QUERY_DETECTOR_ACTIVITY,
        MIN_NUMBER_OF_WIRED_DEVICES,
        CONFIGURATION_PASSWORD,
        CENTRAL_UNIT_MODEL,
        MANUFACTURER,
        MAX_NUMBER_OF_DEVICES,
        CONFIGURATION_DEVICES,
        CONFIGURATION_CODES,
        CABLE_MODEL,
        CABLE_MODEL_JA82T,
        CABLE_MODEL_JA80T,
        CONFIGURATION_CENTRAL_SETTINGS,
        DEVICE_CONFIGURATION_REQUIRE_CODE_TO_ARM,
        DEVICE_CONFIGURATION_SYSTEM_MODE,
        DOMAIN,
        EVENT_CODE_USED,
    )


def log_change(func):
    def wrapper(*args, **kwargs):
        LOGGER.debug(f"{args[0].__class__.__name__} function call {func.__name__}")
        _id = "N/A"
        if hasattr(args[0], "_id"):
            _id = getattr(args[0], "_id")

        var_name = f"{func.__name__}"
        # var_name = func.__code__.co_varnames[1]

        prev = None
        if hasattr(args[0], f"_{var_name}"):
            prev = getattr(args[0], f"_{var_name}")
        func(*args, **kwargs)
        if hasattr(args[0], f"_{var_name}"):
            cur = getattr(args[0], f"_{var_name}")
            if not prev == cur:
                if prev is None:
                    LOGGER.info(f"{args[0].__class__.__name__}({_id}): initializing {var_name} to {cur}")
                else:
                    if args[0].__class__.__name__ == "JablotronSensor" and _id == 1:
                        # RF value changed frequently, only log this as debug
                        LOGGER.debug(
                            f"{args[0].__class__.__name__}({_id}): {var_name} changed from {prev} to {cur}"
                        )
                    else:
                        LOGGER.info(
                            f"{args[0].__class__.__name__}({_id}): {var_name} changed from {prev} to {cur}"
                        )
                if hasattr(args[0], "publish_updates"):
                    update_op = getattr(args[0], "publish_updates", None)
                    if callable(update_op):
                        LOGGER.debug("publishing updates")
                        asyncio.get_event_loop().create_task(update_op())

    return wrapper


def format_packet(data):
    return " ".join(["%02x" % c for c in data])


def format_log_packet(data):
    # Raw bus records can contain PIN tables or individual keypad digits. Honor
    # the existing sensitive-output flags even for verbose connection logging.
    if JablotronSettings.HIDE_CODE or JablotronSettings.HIDE_KEY_PRESS:
        return "<raw packet omitted>"
    return format_packet(data)


class JablotronSettings:
    # sleep when no command
    # SERIAL_SLEEP_NO_COMMAND = 0.2

    # these are hiding sensitive output from logs
    HIDE_CODE = True
    HIDE_KEY_PRESS = True

    # this is just to control with zone is used in unsplit system
    ZONE_UNSPLIT = 3

    # these are known settings
    SETTING_ARM_WITHOUT_CODE = "Arm without code"

    def __init__(self) -> None:
        # these are parsed settings from central unit
        self._settings = {}
        # default values
        self._settings[JablotronSettings.SETTING_ARM_WITHOUT_CODE] = False

    def add_setting(self, name: str, value: str) -> None:
        self._settings[name] = value

    def get_setting(self, name) -> str:
        if name in self._settings:
            return self._settings[name]
        else:
            return None

    def __str__(self) -> None:
        s = f"Setting hide_code={self.HIDE_CODE},hide_key_press={self.HIDE_KEY_PRESS}\n"
        s += "Settings from central unit:\n"
        for key, value in self._settings.items():
            s += f"{key}={value}\n"
        return s


class JablotronConstants:
    # codes and devices use reactions
    REACTION_OFF = "Off"
    REACTION_NATURAL = "Natural"
    REACTION_PANIC = "Panic"
    REACTION_FIRE_ALARM = "Fire alarm"
    REACTION_24_HOURS = "24 Hours"
    REACTION_NEXT_DELAY = "Next delay"
    REACTION_INSTANT = "Instant"
    REACTION_SET = "Set"
    REACTION_PG_CONTROL = "PG Control"
    REACTION_SET_UNSET = "Set/Unset"
    JABLOTRON_REACTION_MAPPING = {
        # 0x00 = Off (not set in my setup, instead natural is default)
        0x00: REACTION_OFF,
        # 0x01 = Natural
        0x01: REACTION_NATURAL,
        # 0x02 = Panic
        0x02: REACTION_PANIC,
        # 0x03 = fire alarm
        0x03: REACTION_FIRE_ALARM,
        # 0x04 = 24 hours
        0x04: REACTION_24_HOURS,
        # 0x05 = Next delay
        0x05: REACTION_NEXT_DELAY,
        # 0x06 = Instant
        0x06: REACTION_INSTANT,
        # 0x07 = Set
        0x07: REACTION_SET,
        # 0x08 = PG control,
        0x08: REACTION_PG_CONTROL,
        # 0x09 = Set / Unset,
        0x09: REACTION_SET_UNSET,
    }


# first two of the six hexadecimal digits of the serial number
_WIRELESS_MODELS = {
    "48": "JA-81F",  # wireless keypad
    "7e": "JA-80W",  # motion
    "6e": "JA-86P",  # dual band motion
    "50": "JA-80A",  # external siren
    "81": "RC-86",  # fob
    "83": "RC-86",
    "91": "RC-86",
    "93": "RC-86",
    "54": "JA-84P",  # pir camera
    "11": "JA-80S",  # smoke
    "14": "JA-82M",  # magnetic contact
    "58": "JA-80L",  # wireless internal siren
    "59": "JA-80L",
}


def wireless_model(serial_number: str) -> Optional[str]:
    """Model of a wireless device, or None if it is not known."""
    return _WIRELESS_MODELS.get(f"{int(serial_number):06x}"[:2])


@dataclass
class JablotronCommon:
    _id: int = field(default=-1, init=True)
    _active: bool = field(default=False, init=False)
    _name: str = field(default=None, init=False)
    _zone: Any = field(default=None, init=False)
    _reaction: str = field(default=None, init=False)
    _type: str = field(default=None, init=False)
    _enabled: bool = field(default=False, init=False)

    @property
    def id_part(self):
        return f"{self.__class__.__name__}"

    @property
    def id(self):
        return self._id

    @property
    def device_id(self) -> int:
        return 0

    @property
    def enabled(self) -> bool:
        return self._enabled

    @enabled.setter
    def enabled(self, val: bool) -> None:
        self._enabled = val

    @property
    def type(self) -> str:
        return self._type

    @type.setter
    def type(self, type: str) -> None:
        self._type = type

    @property
    def reaction(self) -> str:
        return self._reaction

    @reaction.setter
    def reaction(self, reaction: str) -> None:
        # An unknown value must not make the device (or code) disappear from the setup.
        self._reaction = JablotronConstants.JABLOTRON_REACTION_MAPPING.get(reaction, f"Unknown ({reaction})")

    @property
    def name(self) -> str:
        return self._name

    @name.setter
    def name(self, name: str) -> None:
        self._name = name

    @property
    def active(self) -> bool:
        return self._active

    @property
    def zone(self) -> Any:
        return self._zone

    @zone.setter
    def zone(self, zone: Any) -> None:
        self._zone = zone

    @active.setter
    @log_change
    def active(self, active: bool) -> None:
        self._active = active

    def __post_init__(self):
        self._callbacks = set()

    def register_callback(self, callback) -> None:
        """Register callback, called when device changes state."""
        self._callbacks.add(callback)

    def remove_callback(self, callback) -> None:
        """Remove previously registered callback."""
        self._callbacks.discard(callback)

    async def publish_updates(self) -> None:
        """Schedule call all registered callbacks."""
        for callback in self._callbacks:
            callback()


@dataclass
class JablotronCode(JablotronCommon):

    _code1: str = field(default=None, init=False)
    _code2: str = field(default=None, init=False)

    @property
    def code_id(self) -> int:
        return self._id

    @property
    def code1(self) -> str:
        return self._code1

    @code1.setter
    def code1(self, code: str) -> None:
        self._code1 = code

    @property
    def type(self):
        return "code"

    @property
    def code2(self) -> str:
        return self._code2

    @code2.setter
    def code2(self, code: str) -> None:
        self._code2 = code

    def __post_init__(self) -> None:
        super().__post_init__()
        if self._id == 0:
            self._reaction = "Admin"

    def __str__(self) -> str:
        s = f"code id={self.code_id},reaction={self.reaction},"
        if not self.name is None:
            s += f"name={self.name},"
        if not self.zone is None:
            s += f"zone={self.zone.name},"
        if not self.code1 is None:
            if JablotronSettings.HIDE_CODE:
                s += "code1=****,"
            else:
                s += f"code1={self.code1},"
        if not JablotronSettings.HIDE_CODE and not self.code2 is None:
            if JablotronSettings.HIDE_CODE:
                s += "code2=****,"
            else:
                s += f"code2={self.code2},"
        s += f"active={self.active}"
        return s


@dataclass(order=True)
class JablotronDevice(JablotronCommon):
    _model: str = field(default=None, init=False)
    _manufacturer: str = field(default=None, init=False)
    _serial_number: str = field(default=None, init=False)
    _tampered: bool = field(default=False, init=False)
    _battery_low: bool = field(default=False, init=False)
    _available: bool = field(default=True, init=False)

    def __post_init__(self) -> None:
        super().__post_init__()
        self.enabled = True

    @property
    def device_id(self) -> int:
        return self._id

    @property
    def manufacturer(self) -> str:
        return self._manufacturer

    @manufacturer.setter
    def manufacturer(self, manufacturer: str) -> None:
        self._manufacturer = manufacturer

    @property
    def model(self) -> str:
        return self._model

    @model.setter
    def model(self, model: str) -> None:
        self._model = model

    @property
    def battery_low(self) -> bool:
        return self._battery_low

    @battery_low.setter
    @log_change
    def battery_low(self, state: bool) -> None:
        self._battery_low = state

    @property
    def available(self) -> bool:
        return self._available

    @available.setter
    @log_change
    def available(self, state: bool) -> None:
        self._available = state

    @property
    def name(self) -> str:
        if self._name is None:

            if self.model is None and self.serial_number is not None:
                return f"serial {self.serial_number}"
            elif self.model is not None and self.serial_number is not None:
                return f"{self.model} serial {self.serial_number}"
            elif self.model is not None:
                return f"{self.model} device {self.device_id}"
            else:

                # device 52 & 53 are visible in Bypass
                if self.device_id == 52:
                    return "Keypad"

                elif self.device_id == 53:
                    return "Communicator"

                elif self.device_id == 60:
                    return "PGX"

                elif self.device_id == 61:
                    return "PGY"

                # device 63 is when home assisant sets the alarm (with no code)
                elif self.device_id == 63:
                    return "Device on line"

                return f"device {self.device_id}"
        return self._name

    @name.setter
    def name(self, name: str) -> None:
        self._name = name

    @property
    def serial_number(self) -> str:
        return self._serial_number

    @serial_number.setter
    def serial_number(self, serial_number: str) -> None:
        self._serial_number = serial_number

    @property
    def is_keypad(self) -> bool:
        return self.model == "JA-81F"

    @property
    def is_motion(self) -> bool:
        return self.model == "JA-80W" or self.model == "JA-86P" or self.model == "JA-84P"

    @property
    def is_outdoor_siren(self) -> bool:
        return self.model == "JA-80A"

    @property
    def is_indoor_siren(self) -> bool:
        return self.model == "JA-80L"

    @property
    def is_door(self) -> bool:
        return self.model == "JA-82M"

    @property
    def is_keyfob(self) -> bool:
        return self.model == "RC-86" or self.model == "RC-86 (80)"

    @property
    def is_central_unit(self) -> bool:
        return self.device_id == 0 or self.device_id == 51

    @property
    def tampered(self) -> bool:
        return self._tampered

    @tampered.setter
    @log_change
    def tampered(self, tampered: bool) -> None:
        self._tampered = tampered

    def __str__(self) -> str:
        s = f"Device id={self.device_id},model={self.model},reaction={self.reaction},tampered={self.tampered},battery_low={self.battery_low}"
        if not self.name is None:
            s += f",name={self.name}"
        if not self.zone is None:
            s += f",zone={self.zone.name}"
        if not self.serial_number is None:
            s += f",serial={self.serial_number}"
        s += f",active={self._active}"
        return s


@dataclass
class JablotronControlPanel(JablotronDevice):
    _last_event: str = field(default="", init=False)

    def __post_init__(self) -> None:
        super().__post_init__()

    @property
    def last_event(self) -> str:
        return self._last_event

    @last_event.setter
    @log_change
    def last_event(self, last_event: str) -> None:
        self._last_event = last_event


def check_active(func):
    def wrapper(*args, **kwargs):
        LOGGER.debug(f"{args[0].name} action {func.__name__}")
        prev = args[0]._status
        if not args[0].enabled:
            return
        func(*args, **kwargs)
        if not prev == args[0]._status:
            LOGGER.info(f"{args[0].name} status changed from {prev} to {args[0]._status}")

    return wrapper


@dataclass
@dataclass
class JablotronOtherSource:
    """Who/what acted when the source byte is neither a device nor a user code (service code, PGX, ...).

    Only used as a zone's ``by``, so the zone does not keep showing the previous actor.
    """

    _id: int
    name: str
    is_central_unit = False


class JablotronZone(JablotronCommon):
    _status: str = field(default="Unknown", init=False)
    _by: Union[JablotronDevice, JablotronCode] = field(default=None, init=False)

    STATUS_ENTRY_DELAY = "EntryDelay"
    STATUS_ARMING = "Arming"
    STATUS_DISARMING = "Disarming"
    STATUS_DISARMED = "Disarmed"
    STATUS_ALARM = "Alarm"
    STATUS_ARMED = "Armed"
    STATUS_SERVICE = "Service"
    NAME_ID_MAPPING = {1: "Zone A", 2: "Zone B", 3: "Zone C"}

    def __post_init__(self) -> None:
        super().__post_init__()
        self._name = JablotronZone.NAME_ID_MAPPING[self._id]

    @property
    def devices(self) -> List[JablotronDevice]:
        return self._devices

    @property
    def by(self) -> Union[JablotronDevice, JablotronCode]:
        return self._by

    @by.setter
    @log_change
    def by(self, by: Union[JablotronDevice, JablotronCode]) -> None:
        self._by = by

    @property
    def formatted_by(self) -> str:
        if isinstance(self._by, JablotronDevice):
            return f"Device {self._by._id}, {self._by.name}"
        elif isinstance(self._by, JablotronCode):
            return f"Code {self._by._id}, {self._by.name}"
        elif isinstance(self._by, JablotronOtherSource):
            return self._by.name
        return "Unknown instance"

    @property
    def type(self):
        return "zone"

    @property
    def status(self) -> str:
        return self._status

    @status.setter
    @log_change
    def status(self, status: str) -> None:
        # TODO: Review is this is still needed. If it is, it needs a comment
        # if self._status == JablotronZone.STATUS_ARMED and status == JablotronZone.STATUS_ARMING:
        # 	return
        self._status = status

    def __str__(self) -> str:
        s = f"Zone id={self._id},name={self.name},active={self.active},"
        if not self.status is None:
            s += f"status={self.status},"
        if not self.by is None:
            s += f"by={self.formatted_by}"
        return s

    @check_active
    def device_activated(self, device: JablotronDevice) -> None:
        if (
            self.status == JablotronZone.STATUS_ARMED
            or device.reaction == JablotronConstants.REACTION_FIRE_ALARM
        ):
            # self.alarm(device)
            pass

    @check_active
    def device_deactivated(self, device: JablotronDevice) -> None:
        if self.status == JablotronZone.STATUS_ALARM:
            # self.disarm()
            pass

    @check_active
    def code_activated(self, code: JablotronCode) -> None:
        if (
            self.status == JablotronZone.STATUS_ARMED
            or code.reaction == JablotronConstants.REACTION_FIRE_ALARM
        ):
            # self.alarm(code)
            pass

    @check_active
    def code_deactivated(self, device: JablotronDevice) -> None:
        if self.status == JablotronZone.STATUS_ALARM:
            # self.disarm()
            pass

    @check_active
    def tamper(self, by: Optional[JablotronDevice] = None) -> None:
        # self.alarm(by)
        pass

    @check_active
    def clear(self, by: Optional[JablotronCode] = None) -> None:
        self.disarm(by)

    @check_active
    def arming(self, by: Optional[JablotronCode] = None) -> None:
        if not by is None:
            self.by = by
        self.status = JablotronZone.STATUS_ARMING

    @check_active
    def entering(self, by: Optional[JablotronDevice]) -> None:
        # #181: if this zone is currently being disarmed, do not flip it into
        # entry-delay. A disarm sets the zone to DISARMING; a stray entry-delay
        # report arriving in that window would otherwise surface a spurious
        # "alarm pending" right after the disarm.
        if self.status == JablotronZone.STATUS_DISARMING:
            return
        if not by is None:
            self.by = by
        self.status = JablotronZone.STATUS_ENTRY_DELAY

    @check_active
    def disarm(self, by: Optional[JablotronCode] = None) -> None:
        if not by is None:
            self.by = by
        self.status = JablotronZone.STATUS_DISARMED

    @check_active
    def alarm(self, by: Optional[Union[JablotronCode, JablotronDevice]] = None) -> None:
        if not by is None:
            self.by = by
        self.status = JablotronZone.STATUS_ALARM

    @check_active
    def armed(self, by: Optional[JablotronCode] = None) -> None:
        if not by is None:
            self.by = by
        self.status = JablotronZone.STATUS_ARMED


@dataclass
class JablotronCommand:
    name: str = None
    code: str = None
    complete_prefix: str = None
    accepted_prefix: Union[bytes, tuple] = None  # a tuple means "any of these"
    step_prefix: Union[bytes, tuple] = b"\xa0\xff"  # the answer to every key but the last one
    max_records: int = 20
    answer_records: int = 10  # how many reads the answer to a key may take
    # Send every key right after a status of the panel, when it is silent for a moment. A key that meets a message of
    # the panel on the bus is lost, and with 12 keys that happens often.
    after_status: bool = False
    # Retry budget for the send loop: 2 retries = 3 attempts in total.
    # Deliberately LOW by default. The arm/disarm key sequences carry the access
    # code, and the panel starts a tamper (sabotage) alarm after 10 unsuccessful
    # code entries in a row (JA-80K manual, 13.2). A rejected code must therefore
    # never be hammered. Only the code-less "Details" query raises this budget.
    max_retries: int = 2
    # #181: what a bare access code is meant to do ("set" / "unset"). It toggles set/unset, so it is never
    # repeated once its last key has been sent. None for everything else.
    purpose: Optional[str] = None

    PURPOSE_SET = "set"
    PURPOSE_UNSET = "unset"

    # #167/#168: automatic background commands that must not be sent while somebody uses a keypad.
    keypad_holdoff: bool = False
    # Set when nobody waits for this command any more. None of its keys may be sent from then on: it can
    # carry an access code, and the connection may come back much later.
    cancelled: bool = False
    # Whether the last key was sent. The sending stops at the first key that gets no answer.
    all_keys_sent: bool = False
    keys_sent: int = 0
    # A frame of a computer (serial cable only) instead of keys. It is written in one piece.
    frame: bool = False
    # Asked before every key. True ends the sequence, e.g. because the panel left the expected mode.
    abort: Optional[Callable[[], bool]] = None
    # Beeps of the panel since the last key, for the log when a key was not confirmed.
    answers: List[int] = field(default_factory=list)

    def __post_init__(self) -> None:
        self._event = asyncio.Event()

    def achieved(self, state_before: Optional[int], state: Optional[int]) -> bool:
        """Whether the panel state (None = unknown) shows that this command has done its job."""
        if state is None:
            return False
        disarmed = JablotronState.is_disarmed_state(state)
        if self.purpose == self.PURPOSE_UNSET:
            return disarmed
        # In a split system another section may have been set before, so look for a change.
        return self.purpose == self.PURPOSE_SET and not disarmed and state != state_before

    async def wait_for_confirmation(self) -> bool:
        await self._event.wait()
        return self._confirmed

    def confirm(self, confirmed: bool) -> None:
        self._confirmed = confirmed
        _loop.call_soon_threadsafe(self._event.set)

    def __str__(self) -> str:
        s = f"Command name={self.name}"
        return s


class JablotronConnection:

    @staticmethod
    def factory(cable_model: str, serial_port: str):
        if cable_model == CABLE_MODEL_JA82T:
            return JablotronConnectionHID(serial_port)
        else:
            return JablotronConnectionSerial(serial_port)

    def __init__(self, device: str) -> None:
        self._device = device
        self._cmd_q = asyncio.Queue()
        self._output_q = asyncio.Queue()
        self._stop = asyncio.Event()
        self._connection = None
        # Serial connection lifecycle is shared with the shutdown path.
        self._lifecycle_lock = asyncio.Lock()
        self._messages = asyncio.Event()
        self.update_devices = False
        # #181: state byte of the last status frame read, None if none came since the last key was sent
        self._panel_state = None
        self.panel_state_listener: Optional[Callable[[int], None]] = None
        # #97: track when we last received data so a watchdog can detect a
        # silently dead connection (the HID read blocks without a timeout).
        self._last_data_time = time.monotonic()
        # #167/#168: keypad activity by somebody else, and our own key presses (to tell them apart).
        self._last_keypad_activity = float("-inf")
        self._own_keypresses = {}  # key byte -> time we last sent it
        # #153/#167 (heifisch): de-duplicate the repeated detail query so it
        # doesn't pile up behind itself and block disarm.
        self.record_listener: Optional[Callable[[bytes], None]] = None  # gets everything that is received
        self._cmd_list = []
        self._send_cmd = None

    @property
    def seconds_since_last_data(self) -> float:
        return time.monotonic() - self._last_data_time

    @property
    def seconds_since_keypad_activity(self) -> float:
        """Seconds since a key press or keypad beep on the bus that was not caused by us."""
        return time.monotonic() - self._last_keypad_activity

    def keypad_in_use(self) -> bool:
        return self.seconds_since_keypad_activity < KEYPAD_HOLDOFF_SECONDS

    def get_record(self) -> List[bytearray]:
        records = []
        while not self._output_q.empty():
            records.extend(self._output_q.get_nowait())
            self._output_q.task_done()
        return records

    @property
    def device(self):
        return self._device

    async def _disconnect_without_lock(self) -> None:
        """Release the current port. Call only while holding _lifecycle_lock."""
        connection = self._connection
        if connection is None:
            LOGGER.info("No need to disconnect; not connected")
            return

        LOGGER.info("Disconnecting from JA80...")
        try:
            try:
                await asyncio.to_thread(connection.flush)
            except Exception as ex:
                # A failed flush must not prevent closing an invalid port.
                LOGGER.warning("JA80 flush failed during disconnect (%s)", type(ex).__name__)
        finally:
            try:
                await asyncio.to_thread(connection.close)
            except Exception as ex:
                LOGGER.warning("JA80 close failed during disconnect (%s)", type(ex).__name__)
            finally:
                if self._connection is connection:
                    self._connection = None

    async def disconnect(self) -> None:
        async with self._lifecycle_lock:
            await self._disconnect_without_lock()

    async def reconnect(self) -> bool:
        if self._stop.is_set():
            return False
        # Identify the connection that triggered the reconnection. Another
        # coroutine may have already replaced it while we were waiting.
        previous_connection = self._connection
        LOGGER.warning("connection failed, reconnecting")
        await asyncio.sleep(1)
        async with self._lifecycle_lock:
            if self._stop.is_set():
                return False
            if self._connection is not previous_connection and self._connection is not None:
                # Another concurrent reconnect already opened a new port.
                return True
            await self._disconnect_without_lock()
            if self._stop.is_set():
                return False
            await self.connect()
            if self._stop.is_set():
                # Shutdown may have begun while connect() was in progress.
                await self._disconnect_without_lock()
                return False
            return self.is_connected()

    def shutdown(self) -> None:
        self._stop.set()

    def is_connected(self) -> bool:
        return self._connection is not None

    async def add_command(self, command: JablotronCommand) -> None:
        # #153/#167 (heifisch): de-duplicate ONLY the automatic "Details" detail
        # query so repeated background queries don't pile up behind each other and
        # block disarm. User/functional commands (arm, disarm, settings) are never
        # de-duplicated, so a deliberately repeated arm/disarm sequence still goes
        # through every time.
        if command.name == "Details" and (command in self._cmd_list or command == self._send_cmd):
            return
        LOGGER.debug(f"Adding command {command}")
        self._cmd_list.append(command)
        await self._cmd_q.put(command)

    async def _get_command(self) -> Union[JablotronCommand, None]:
        while not self._cmd_q.empty():
            cmd = await self._cmd_q.get()
            if self._cmd_list:
                self._cmd_list.pop(0)
            if cmd.cancelled:
                cmd.confirm(False)
                self._cmd_q.task_done()
                continue
            self._send_cmd = cmd  # mark in flight for de-duplication
            return cmd
        return None

    async def _forward_records(self, records: List[bytearray]) -> None:
        # #97: any data at all means the connection is alive; record the time so
        # the central-unit watchdog can mark entities unavailable when it stops.
        if records:
            self._last_data_time = time.monotonic()
            self._note_panel_state(records)
            self._note_keypad_activity(records)
            if self.record_listener is not None:
                for record in records:
                    self.record_listener(bytes(record))
        await self._output_q.put(records)
        # self._log_detail(f"Forwarding {len(records)} records")
        self._messages.set()

    def _note_panel_state(self, records: List[bytearray]) -> None:
        for record in records:
            if len(record) == 10 and record[0] == 0xED and record[-1] == 0xFF:
                if JablotronMessage.check_crc(record):
                    self._panel_state = record[1]
                    if self.panel_state_listener is not None:
                        self.panel_state_listener(record[1])

    async def _clear_key_entry(self) -> None:
        """Press '#' so that keys the panel already has do not become part of the next code (#181)."""
        if not self.is_connected():
            return
        LOGGER.debug("clearing incomplete key entry")
        self._note_own_keypress(0x8E)  # its echo is ours, not somebody at a keypad
        await asyncio.to_thread(self._connection.write, self._get_cmd(JablotronKeyPress.get_key_command("#")))
        await self.read_until_found((b"\xa0\xff", b"\xa4\xff"))

    def _note_own_keypress(self, key: int) -> None:
        self._own_keypresses[key] = time.monotonic()

    def _note_keypad_activity(self, records: List[bytearray]) -> None:
        # The detector query can repeat faster than OWN_KEYPRESS_ECHO_SECONDS (#214: every ~1.3 s), so
        # "we wrote recently" alone must not hide other keys: compare with the keys we really sent.
        now = time.monotonic()
        own_keys = {
            key for key, sent in self._own_keypresses.items() if now - sent < OWN_KEYPRESS_ECHO_SECONDS
        }
        for record in records:
            if not record:
                continue
            foreign_key = 0x80 <= record[0] <= 0x8F and record[0] not in own_keys
            # a beep does not say whose key it answers
            foreign_beep = 0xA0 <= record[0] <= 0xAF and not own_keys
            if foreign_key or foreign_beep:
                self._last_keypad_activity = now
                return

    def _log_detail(self, log: str):
        if verbose_connection_logging:
            level = LOGGER.getEffectiveLevel()
            LOGGER.log(level, log)

    def connect(self) -> None:
        raise NotImplementedError

    def _read_data(self, max_package_sections: int = 15) -> List[bytearray]:
        raise NotImplementedError

    def _get_cmd(self, code: bytes) -> str:
        raise NotImplementedError

    def _confirmed(self, record, send_cmd: JablotronCommand):
        raise NotImplementedError

    async def read_send_packet_loop(self) -> None:
        LOGGER.debug("Loop endlessly reading serial")
        while not self._stop.is_set() or not self._cmd_q.empty():
            try:
                if not self.is_connected():
                    # #165/#97: do NOT exit the loop on a transient disconnect.
                    # Keep trying to reconnect with backoff so the integration
                    # recovers automatically when the device returns. `continue`
                    # re-enters the while loop (re-checking the stop condition and
                    # is_connected), and crucially skips the _read_data /
                    # _forward_records(records) path below so `records` is never
                    # referenced before assignment on this branch.
                    LOGGER.warning("Not connected to JA80, attempting to reconnect")
                    if not await self.reconnect():
                        if self._stop.is_set():
                            # A disconnected port cannot drain queued commands during shutdown.
                            break
                        await asyncio.sleep(RECONNECT_BACKOFF_SECONDS)
                    continue

                try:
                    records = await self._read_data()
                except serial.serialutil.PortNotOpenError:
                    await self.reconnect()
                    # No valid `records` in this iteration; try reading afresh.
                    continue

                await self._forward_records(records)
                send_cmd = await self._get_command()

                if send_cmd is not None:
                    accepted = False
                    confirmed = False
                    held_off = False
                    # Per-command retry budget (see JablotronCommand.max_retries).
                    # The code-less "Details" query raises it: the panel answers each press
                    # with A0 while it shows the next item of the keypad status list and with
                    # A4 (the accepted prefix) only at the end of the list, so the budget is
                    # the longest list one query can walk (#153). Everything carrying the
                    # access code keeps the low default, so a rejected arm/disarm code is not
                    # re-sent into the panel's "10 wrong entries in a row" tamper alarm.
                    retries = send_cmd.max_retries
                    state_before = self._panel_state

                    while retries >= 0 and not (accepted and confirmed):
                        if send_cmd.keypad_holdoff and self.keypad_in_use():
                            # Somebody started typing after this was queued, or while it walks a
                            # long status list: stop pressing '?', the next trigger re-queries.
                            LOGGER.debug(f"{send_cmd} dropped, a keypad is in use")
                            held_off = True
                            break
                        if send_cmd.cancelled:
                            break

                        last = 0 if send_cmd.frame else len(send_cmd.code) - 1
                        for i in range(last + 1):
                            if send_cmd.after_status:
                                await self._wait_for_status(send_cmd)
                            if send_cmd.cancelled or send_cmd.abort is not None and send_cmd.abort():
                                accepted = False
                                break
                            accepted_prefix = send_cmd.accepted_prefix if i == last else send_cmd.step_prefix

                            if send_cmd.code is not None:
                                cmd = (
                                    send_cmd.code
                                    if send_cmd.frame
                                    else self._get_cmd(send_cmd.code[i].to_bytes(1, byteorder="big"))
                                )
                                LOGGER.debug(f"Sending keypress, sequence:{i}")
                                self._panel_state = None
                                # The first byte of a frame is no key, but beeps after it are the answer to it.
                                self._note_own_keypress(send_cmd.code[i])
                                await asyncio.to_thread(self._connection.write, cmd)
                                LOGGER.debug(f"keypress sent, sequence:{i}")
                                send_cmd.all_keys_sent = i == last
                                send_cmd.keys_sent = i + 1
                                send_cmd.answers = []

                            found = await self.read_until_found(accepted_prefix, send_cmd.answer_records)
                            if found:
                                LOGGER.debug(f"keypress accepted, sequence:{i}")
                                accepted = True
                            else:
                                level = self._no_ack_log_level(send_cmd.name, retries)
                                LOGGER.log(level, f"no accepted message for sequence:{i} received")
                                accepted = False
                                break

                        if not accepted and send_cmd.purpose is not None:
                            # #181: the panel's answer was missed. Its state tells whether the
                            # keys did their job; only repeat them if they surely did not.
                            all_keys_sent = i == last
                            if not send_cmd.achieved(state_before, self._panel_state):
                                await self._clear_key_entry()
                            if send_cmd.achieved(state_before, self._panel_state):
                                LOGGER.info(f"command {send_cmd} confirmed by the panel state")
                                accepted = True
                            elif all_keys_sent or self._panel_state is None:
                                break

                        if accepted:
                            if send_cmd.complete_prefix is not None:
                                confirmed = await self.read_until_found(
                                    send_cmd.complete_prefix, send_cmd.max_records
                                )
                                if confirmed:
                                    LOGGER.info(f"command {send_cmd} completed")
                                else:
                                    if retries == 0:
                                        LOGGER.warning(f"no completion message found for command {send_cmd}")
                                    # Fall through to the retry decrement below. This used to
                                    # `continue`, which skipped the decrement and re-sent the
                                    # sequence forever. Not academic: elevated mode
                                    # ("*0" + master code) carries the code AND has a
                                    # completion handshake, so an unconfirmed one hammered
                                    # the code into the panel without any limit.
                            else:
                                # No completion handshake (the "Details" query and the
                                # arm/disarm key sequences): the command is done the moment
                                # it is accepted - there is nothing further to wait for.
                                # Mark it confirmed so the loop exits now instead of
                                # re-sending the same keypresses. For arm/disarm that
                                # re-entry matters: the master code toggles arm/disarm, so
                                # sending it again flips the state straight back.
                                confirmed = True

                            send_cmd.confirm(True)
                            if send_cmd.name == "Details":
                                self.update_devices = True

                        retries -= 1

                    if not (accepted and confirmed):
                        # Budget exhausted without the command ever succeeding. Report the
                        # failure, otherwise anyone awaiting wait_for_confirmation() waits
                        # forever - read_settings() does exactly that, during startup.
                        if not held_off and send_cmd.name != "Send keypad text":
                            LOGGER.warning(f"command {send_cmd} not confirmed")
                        send_cmd.confirm(False)

                    self._cmd_q.task_done()
                    self._send_cmd = None

            except Exception:
                LOGGER.exception("Unexpected error in packet loop")
                if self._send_cmd is not None:
                    # Report the command that was being sent as failed: somebody may be waiting for
                    # it, and as long as it counts as in flight every later "Details" query is
                    # dropped as its duplicate.
                    self._send_cmd.confirm(False)
                    self._cmd_q.task_done()
                    self._send_cmd = None
        await self.disconnect()

    async def _wait_for_status(self, send_cmd: JablotronCommand) -> None:
        """Wait until the bus is free. The adapter of a USB cable takes care of that itself."""

    async def read_until_found(self, prefix: Union[bytes, tuple], max_records: int = 10) -> bool:
        for i in range(max_records):
            if self._send_cmd is not None and self._send_cmd.cancelled:
                return False  # do not keep the next command waiting
            records_tmp = await self._read_data()
            await self._forward_records(records_tmp)
            for record in records_tmp:
                LOGGER.debug(f"record:{i}:{format_log_packet(record)}")
                if self._send_cmd is not None and len(record) == 2 and record[0] >> 4 in (0xA, 0xB):
                    self._send_cmd.answers.append(record[0])
                if record.startswith(prefix):
                    return True
        return False

    @staticmethod
    def _no_ack_log_level(command_name: str, retries: int) -> int:
        # The repeating background "Details" detail-query is EXPECTED not to be
        # "accepted" on most presses: the panel answers a press with A0 while it
        # shows the next item of the keypad status list (open detectors, faults,
        # active outputs) and with A4 (the accepted prefix) only when the list
        # ends, so a query takes one press per item plus one. Reconciliation runs off the rounds that DO ack
        # and the staleness sweep covers the rest, so a failed "Details" round is
        # normal operation, not a fault - it must never reach WARN (otherwise the
        # log fills with ~2-3 false warnings per minute). For real commands
        # (arm/disarm, settings, esc) a missing ack on the FINAL retry IS
        # meaningful and still escalates to WARN. Keypads never answer a text.
        if retries == 0 and command_name not in ("Details", "Send keypad text"):
            return logging.WARN
        return logging.INFO


class JablotronConnectionHID(JablotronConnection):

    async def connect(self) -> None:
        LOGGER.info(f"Connecting to JA80 via HID using {self._device}...")
        loop = asyncio.get_running_loop()

        # #165/#97: tolerate a failed open so the reconnect loop can keep
        # retrying instead of the packet loop dying. On failure we leave
        # _connection as None (is_connected() stays False) and return.
        try:
            # Resolve the node by the cable's USB ID on every (re)connect, since hidraw
            # numbering can change across restarts. self._device is left alone: it is
            # the configured path and the integration's identity (serial_port).
            node, found = await loop.run_in_executor(None, hid_identity.resolve_ja82t_node, self._device)
            if found is None:
                LOGGER.info(
                    f"Cannot identify the JA-82T by USB ID ({hid_identity.SYSFS_HIDRAW_ROOT} not readable); "
                    f"opening the configured {self._device}"
                )
            if node is None:
                LOGGER.warning(
                    f"No single JA-82T (USB 16d6:0007) node usable here (in sysfs: {found or 'none'}); "
                    f"not opening {self._device}"
                )
                self._connection = None
                return
            if node != self._device:
                LOGGER.warning(f"JA-82T found at {node}, configured is {self._device}; using {node}")
            self._connection = await loop.run_in_executor(None, open, node, "w+b", 0)

            LOGGER.debug("Sending startup message")
            await asyncio.to_thread(self._connection.write, b"\x00\x00\x01\x01")
            LOGGER.debug("Successfully sent startup message")
        except OSError as ex:
            LOGGER.warning(f"Failed to connect to JA80 ({ex})")
            self._connection = None

    def _get_cmd(self, code: bytes) -> bytes:
        return b"\x00\x02\x01" + code

    @staticmethod
    def _read_report(connection) -> bytes:
        """Read one report, or b"" when none arrives within HID_READ_TIMEOUT_SECONDS."""
        readable, _, _ = select.select([connection], [], [], HID_READ_TIMEOUT_SECONDS)
        return connection.read(64) if readable else b""

    async def _read_data(self, max_package_sections: int = 30) -> List[bytearray]:
        read_buffer = []
        ret_val = []

        # #165: a concurrent disconnect/shutdown can set self._connection to None
        # while this read loop is in flight; bail out cleanly instead of crashing
        # on None.read ("Unexpected error in packet loop").
        if self._connection is None:
            return []

        for _ in range(max_package_sections):
            data = b""
            while data == b"":
                try:
                    data = await asyncio.to_thread(self._read_report, self._connection)
                except (OSError, AttributeError, ValueError, TypeError):
                    # #165: None.read -> AttributeError; a closed underlying file ->
                    # ValueError "I/O operation on closed file"; select() on None ->
                    # TypeError. They occur on a
                    # concurrent disconnect/shutdown - bail cleanly and reconnect.
                    await self.reconnect()
                    return []

            self._log_detail(f"Received raw data {format_log_packet(data)}")

            if len(data) > 0 and data[0] == 0x82:
                size = data[1]
                if size + 2 > len(data):
                    size = len(data) - 2
                    LOGGER.warning(f"Corrupt packet section: {format_log_packet(data)}")

                read_buffer.append(data[2 : 2 + int(size)])

                if data[1 + int(size)] == 0xFF:
                    ret_bytes = []
                    for i in b"".join(read_buffer):
                        ret_bytes.append(i)
                        if i == 0xFF:
                            record = bytearray(ret_bytes)
                            self._log_detail(f"received record: {format_log_packet(record)}")
                            ret_val.append(record)
                            ret_bytes.clear()
                    return ret_val

        return ret_val


class JablotronConnectionSerial(JablotronConnection):

    # How many records a key of the setup waits for a status of the panel. After that it is sent anyway.
    STATUS_WAIT_RECORDS = 20

    async def connect(self) -> None:
        LOGGER.info(f"Connecting to JA80 via Serial using {self._device}...")

        while self._connection is None and not self._stop.is_set():
            try:
                self._connection = await asyncio.to_thread(
                    serial.serial_for_url,
                    url=self._device,
                    baudrate=9600,
                    parity=serial.PARITY_NONE,
                    bytesize=serial.EIGHTBITS,
                    dsrdtr=True,
                    timeout=1,
                )
            except serial.SerialException as ex:
                ex_msg = str(ex).lower()
                if "timed out" in ex_msg:
                    LOGGER.info("Timeout, retrying")
                elif "connection refused" in ex_msg:
                    LOGGER.info("Connection refused by remote serial host, retrying")
                elif "unreachable" in ex_msg:
                    LOGGER.info("Remote serial host is currently unreachable, retrying")
                else:
                    # #165/#97: tolerate an unexpected open failure instead of
                    # raising, so the packet loop's reconnect-with-backoff keeps
                    # retrying. Leave _connection None (is_connected() False) and
                    # return; the in-loop retries above still cover the known
                    # transient remote errors.
                    LOGGER.warning(f"Failed to connect to JA80 ({ex})")
                    self._connection = None
                    return

    async def _read_data(self, max_package_sections: int = 15) -> List[bytearray]:
        ret_val = []
        data = b""

        # #165: bail out cleanly if a concurrent disconnect/shutdown set the
        # connection to None while this read loop is in flight.
        if self._connection is None:
            return []

        while data == b"":
            try:
                data = await asyncio.to_thread(self._connection.read_until, b"\xff")
            except (OSError, AttributeError, ValueError):
                # #165: also catch a closed-file ValueError, not just None.read.
                await self.reconnect()
                return []

            if data == b"":
                await self.reconnect()
                if self._connection is None:
                    return []
                await asyncio.to_thread(
                    self._connection.read_until, b"\xff"
                )  # discard first potentially corrupt record

        self._log_detail(f"received record: {format_log_packet(data)}")
        ret_val.append(data)
        return ret_val

    async def _wait_for_status(self, send_cmd: JablotronCommand) -> None:
        for _ in range(self.STATUS_WAIT_RECORDS):
            if send_cmd.cancelled or self._connection is None:
                return
            records = await self._read_data()
            await self._forward_records(records)
            # With more data waiting this one is old already.
            if records and records[-1][:1] == b"\xed" and not getattr(self._connection, "in_waiting", 0):
                return

    def _get_cmd(self, code: bytes) -> bytes:
        return code


class JablotronKeyPress:

    _KEY_MAP = {
        "0": b"\x80",
        "1": b"\x81",
        "2": b"\x82",
        "3": b"\x83",
        "4": b"\x84",
        "5": b"\x85",
        "6": b"\x86",
        "7": b"\x87",
        "8": b"\x88",
        "9": b"\x89",
        "#": b"\x8e",
        "?": b"\x8e",
        "*": b"\x8f",
    }
    _KEYPRESS_OPTIONS = {
        0x0: {"val": "0", "desc": "Key 0 pressed on keypad"},
        0x1: {"val": "1", "desc": "Key 1 (^) pressed on keypad"},
        0x2: {"val": "2", "desc": "Key 2 pressed on keypad"},
        0x3: {"val": "3", "desc": "Key 3 pressed on keypad"},
        0x4: {"val": "4", "desc": "Key 4 (<) pressed on keypad"},
        0x5: {"val": "5", "desc": "Key 5 pressed on keypad"},
        0x6: {"val": "6", "desc": "Key 6 (>) pressed on keypad"},
        0x7: {"val": "7", "desc": "Key 7 (v) pressed on keypad"},
        0x8: {"val": "8", "desc": "Key 8 pressed on keypad"},
        0x9: {"val": "9", "desc": "Key 9 pressed on keypad"},
        0xE: {"val": "#", "desc": "Key # (ESC/OFF) pressed on keypad"},
        0xF: {"val": "*", "desc": "Key * (ON) pressed on keypad"},
    }

    _BEEP_OPTIONS = {
        # happens when warning appears on keypad (e.g. after alarm)
        0x0: {"val": "1s", "desc": "1 subtle (short) beep triggered"},
        0x1: {"val": "1l", "desc": "1 loud (long) beep triggered"},
        0x2: {"val": "2l", "desc": "2 loud (long) beeps triggered"},
        0x3: {"val": "3l", "desc": "3 loud (long) beeps triggered"},
        0x4: {"val": "4s", "desc": "4 subtle (short) beeps triggered"},
        0x5: {"val": "3s", "desc": "3 subtle (short) beeps, 1 then 2"},
        0x7: {"val": "0(1)", "desc": "no audible beep(1)"},
        0x8: {"val": "0(2)", "desc": "no audible beep(2)"},
        0xE: {"val": "?", "desc": "unknown beep(s) triggered"},
    }

    @staticmethod
    def get_key_command(key):
        return JablotronKeyPress._KEY_MAP[key]

    @staticmethod
    def get_keypress_option(code):
        return JablotronKeyPress._KEYPRESS_OPTIONS[code]

    @staticmethod
    def get_beep_option(code):
        # #44: _BEEP_OPTIONS does not cover every code the panel can emit (e.g.
        # 6). Look up defensively so an unmapped beep code degrades to "Unknown"
        # instead of raising KeyError and breaking message parsing.
        return JablotronKeyPress._BEEP_OPTIONS.get(code, "Unknown")


class JablotronMessage:

    TYPE_STATE = "State"
    TYPE_EVENT = "Event"
    TYPE_EVENT_LIST = "EventList"
    TYPE_SETTINGS = "Settings"
    TYPE_GSM_SETTINGS = "GSMSettings"
    TYPE_STATE_DETAIL = "StateDetail"
    TYPE_KEYPRESS = "KeyPress"
    TYPE_BEEP = "Beep"
    TYPE_KEYPAD_CONTACT = "KeypadContact"  # the contact on the IN input of a JA-80E keypad opened
    TYPE_PING = "Ping"  # regular messages that have no clear meaning (perhaps yet)
    TYPE_SAVING = "Saving"
    TYPE_CONFIRM = "Confirm"
    # e8,e9,e5,
    _MESSAGE_MAIN_TYPES = {
        0xED: TYPE_STATE,
        0xE3: TYPE_EVENT,
        0xE4: TYPE_EVENT_LIST,
        0xE5: TYPE_SETTINGS,
        0xE6: TYPE_SETTINGS,
        # JA-82Y?. ef 42 00 00 00 00 00 00 00 1b ff
        0xEF: TYPE_GSM_SETTINGS,
        # what is this exactly 03 fire alarm, 0D/0C codes section 0E/0C service mode
        0xE8: TYPE_STATE_DETAIL,
        0xE9: TYPE_SETTINGS,
        0x80: TYPE_KEYPRESS,
        0xA0: TYPE_BEEP,
        0xB3: TYPE_PING,
        0xB4: TYPE_PING,
        0xB6: TYPE_PING,
        0xB7: TYPE_BEEP,  # beep on set/unset (for all but setting AB)
        0xB8: TYPE_BEEP,  # on setup
        0xBA: TYPE_PING,
        0xC5: TYPE_KEYPAD_CONTACT,  # nothing is sent when it closes
        0xC6: TYPE_PING,
        0xE7: TYPE_EVENT,
        0xEC: TYPE_SAVING,
        0xFE: TYPE_BEEP,  # on setup
        0xFF: TYPE_CONFIRM,  # with JA-80T cable
    }
    _LENGTHS = {
        0xED: 10,
        0xE3: 9,
        0xE4: 9,
        0xE5: 7,
        0xEF: 11,  # ef 42 00 00 00 00 00 00 00 1b ff (issue #4, JA-82Y)
        #  0xe6: 6,
        0xE8: 4,
        0xE9: 6,
        0xE7: 9,
        0xEC: 5,
        0xFF: 1,
    }
    _RECORD_E6_LENGTHS = {
        # 0x02:6,
        0x03: 6,
        0x04: 14,
    }
    _RECORD_E6_02_LENGTHS = {
        0x05: 6,
        0x06: 6,
        0x07: 6,
        0x08: 6,
        0x00: 6,
        0x01: 6,
        0x02: 6,
        0x03: 6,
        0x04: 6,
        0x09: 7,
    }
    _RECORD_E6_06_LENGTHS = {
        0x00: 13,
        0x01: 9,
        0x02: 9,
        0x03: 15,
        0x04: 11,
        0x05: 6,
        0x06: 6,
        0x08: 7,
        0x09: 7,
    }

    @staticmethod
    def get_message_type(code: bytes) -> str:
        return JablotronMessage._MESSAGE_MAIN_TYPES[code]

    @staticmethod
    def get_length(main_type: str, record: bytes) -> int:
        if record[0] == 0xEC and len(record) > 4:
            # keypad texts of any length, or the echo of a frame that we wrote
            if 0x20 <= record[1] <= 0x27 or record[1] == 0x40 or 0x60 <= record[1] <= 0x67:
                return len(record)
        length = None
        try:
            length = JablotronMessage._LENGTHS[record[0]]
        except KeyError:
            pass

        if length is None:
            if main_type in [
                JablotronMessage.TYPE_BEEP,
                JablotronMessage.TYPE_KEYPRESS,
                JablotronMessage.TYPE_KEYPAD_CONTACT,
                JablotronMessage.TYPE_PING,
            ]:
                return 2
            else:
                # settings
                try:
                    if main_type == JablotronMessage.TYPE_SETTINGS and record[0] == 0xE6:
                        if not record[1] in [0x06, 0x02]:
                            return JablotronMessage._RECORD_E6_LENGTHS[record[1]]
                        if record[1] == 0x06:
                            return JablotronMessage._RECORD_E6_06_LENGTHS[record[2]]
                        else:
                            return JablotronMessage._RECORD_E6_02_LENGTHS[record[2]]
                except KeyError:
                    return -1
        else:
            return length

    @staticmethod
    def validate_length(main_type: str, record: bytes) -> bool:
        return len(record) == JablotronMessage.get_length(main_type, record)

    @staticmethod
    def crc7(data: bytes) -> int:
        """7-bit CRC of the JA-80 bus.

        The register starts at 0x7F and every bit of ``data`` is shifted in MSB first; whenever bit 7 of
        the register becomes set it is reduced with 0xA3. The CRC byte of a frame is the CRC of
        header + payload followed by one 0x00 byte, so it is always 0x00..0x7F and can never be taken for
        the 0xFF terminator. Equivalently, the CRC over header + payload + CRC byte is 0.
        """
        crc = 0x7F
        for byte in data:
            for _ in range(8):
                crc = (crc << 1) | ((byte >> 7) & 1)
                if crc & 0x80:
                    crc ^= 0xA3
                byte = (byte << 1) & 0xFF
        return crc

    @staticmethod
    def check_crc(packet: bytes) -> bool:

        length = len(packet)

        if length <= 2:
            LOGGER.debug("Short packet, no CRC to check")
            return True

        if packet[length - 1] != 0xFF:
            # cut off, e.g. by a read timeout in the middle of a frame
            return False
        # everything but the 0xFF terminator, CRC byte included, must reduce to 0
        return JablotronMessage.crc7(packet[: length - 1]) == 0

    @staticmethod
    def get_message_type_from_record(record, packet_data: bytes) -> str:
        log_data = format_log_packet(record)
        message_type = None
        try:
            message_type = JablotronMessage.get_message_type(record[0])
        except Exception as ex:
            pass
        if message_type is None:
            try:
                # try again with only highest 4 bits (e.g. 0x85 > 0x80)
                message_type = JablotronMessage.get_message_type(record[0] & 0xF0)
            except Exception as ex:
                pass
                # LOGGER.error('Error determining msg type from buffer: %s', ex)
            #  msg type is still none so next call will work
        if message_type is None:
            LOGGER.log(
                expected_warning_level,
                f"Unknown message type {hex(record[0])} with data {log_data} received",
            )
        else:
            if not JablotronMessage.check_crc(record):
                LOGGER.log(expected_warning_level, f"Invalid CRC for {log_data}")
            elif JablotronMessage.validate_length(message_type, record):
                LOGGER.debug(f"Message of type {message_type} received {log_data}")
                return message_type
            else:
                LOGGER.log(
                    expected_warning_level,
                    f"Invalid message of type {message_type} received {log_data}",
                )
        return None


class JablotronState:
    # unsplit system 40->53->43->47
    # alarm without arming 44
    # partial setting A  40->51->41->45
    # partial setting AB 40->52->42->46
    # partial setting ABC 40->53->43->47
    # without 44
    # split system
    # A 60->71->61->65
    # B 60->72->62->66
    # ABC 60->73->63->67
    # without 64

    # unsplit and partial
    DISARMED = 0x40
    # split
    DISARMED_SPLIT = 0x60
    STATES_DISARMED = [DISARMED, DISARMED_SPLIT]
    # partial
    EXIT_DELAY_A = 0x51
    EXIT_DELAY_AB = 0x52
    # partial and unsplit
    EXIT_DELAY_ABC = 0x53

    # split
    EXIT_DELAY_SPLIT_A = 0x71
    EXIT_DELAY_SPLIT_B = 0x72
    EXIT_DELAY_SPLIT_C = 0x73

    STATES_EXIT_DELAY = [
        EXIT_DELAY_SPLIT_A,
        EXIT_DELAY_SPLIT_B,
        EXIT_DELAY_SPLIT_C,
        EXIT_DELAY_A,
        EXIT_DELAY_AB,
        EXIT_DELAY_ABC,
    ]
    # partial
    ARMED_A = 0x41
    ARMED_AB = 0x42
    # unsplit and partial
    ARMED_ABC = 0x43

    # split
    ARMED_SPLIT_A = 0x61
    ARMED_SPLIT_B = 0x62
    ARMED_SPLIT_C = 0x63

    STATES_ARMED = [
        ARMED_SPLIT_A,
        ARMED_SPLIT_B,
        ARMED_SPLIT_C,
        ARMED_A,
        ARMED_AB,
        ARMED_ABC,
    ]
    ENROLLMENT = 0x01
    SERVICE = 0x00
    # SERVICE_LOADING_SETTINGS = 0x05
    # SERVICE_EXITING= 0x08
    # STATES_SERVICE = [ENROLLMENT,
    # 				SERVICE, SERVICE_LOADING_SETTINGS, SERVICE_EXITING]
    MAINTENANCE = 0x20
    BYPASS = 0x21
    # MAINTENANCE_LOADING_SETTINGS = 0x25
    # MAINTENANCE_EXITING= 0x28
    # STATES_MAINTENANCE = [MAINTENANCE,
    # 					MAINTENANCE_LOADING_SETTINGS, BYPASS, MAINTENANCE_EXITING]

    # partial
    ALARM_A = 0x45
    ALARM_B = 0x46
    # partial and unsplit
    ALARM_C = 0x47
    # partial and unsplit
    ALARM_WITHOUT_ARMING = 0x44

    # split
    ALARM_A_SPLIT = 0x65
    ALARM_B_SPLIT = 0x66
    ALARM_C_SPLIT = 0x67
    ALARM_WITHOUT_ARMING_SPLIT = 0x64
    STATES_ALARM = [
        ALARM_A,
        ALARM_B,
        ALARM_C,
        ALARM_WITHOUT_ARMING,
        ALARM_A_SPLIT,
        ALARM_B_SPLIT,
        ALARM_C_SPLIT,
        ALARM_WITHOUT_ARMING_SPLIT,
    ]

    ARMED_ENTRY_DELAY_A = 0x49
    ARMED_ENTRY_DELAY_AB = 0x4A
    ARMED_ENTRY_DELAY_ABC = 0x4B
    ARMED_ENTRY_DELAY_A_SPLIT = 0x69
    ARMED_ENTRY_DELAY_B_SPLIT = 0x6A
    ARMED_ENTRY_DELAY_C_SPLIT = 0x6B

    STATES_ENTERING_DELAY = [
        ARMED_ENTRY_DELAY_A,
        ARMED_ENTRY_DELAY_AB,
        ARMED_ENTRY_DELAY_ABC,
        ARMED_ENTRY_DELAY_A_SPLIT,
        ARMED_ENTRY_DELAY_B_SPLIT,
        ARMED_ENTRY_DELAY_C_SPLIT,
    ]
    # STATES_ELEVATED = [SERVICE,MAINTENANCE]

    @staticmethod
    def is_armed_state(status):
        return status in JablotronState.STATES_ARMED

    @staticmethod
    def is_disarmed_state(status):
        return status in JablotronState.STATES_DISARMED

    @staticmethod
    def is_elevated_state(status):
        return JablotronState.is_service_state(status) or JablotronState.is_maintenance_state(status)
        # return status in JablotronState.STATES_ELEVATED

    @staticmethod
    def is_exit_delay_state(status):
        return status in JablotronState.STATES_EXIT_DELAY

    @staticmethod
    def is_entering_delay_state(status):
        return status in JablotronState.STATES_ENTERING_DELAY

    @staticmethod
    def is_service_state(status):
        return not status & JablotronState.MAINTENANCE and not status & JablotronState.DISARMED
        # return status in JablotronState.STATES_SERVICE

    @staticmethod
    def is_maintenance_state(status):
        return status & JablotronState.MAINTENANCE and not status & JablotronState.DISARMED
        # return status in JablotronState.STATES_MAINTENANCE

    @staticmethod
    def is_alarm_state(status):
        return status in JablotronState.STATES_ALARM


class JablotronButton(JablotronCommon):
    pass


class JablotronKeypadContact(JablotronCommon):
    """Contact on the IN input of a wired keypad. The panel tells neither which keypad nor when it closes."""

    openings = 0

    async def opened(self) -> None:
        self.openings += 1
        await self.publish_updates()


class JablotronLed(JablotronCommon):
    pass


@dataclass
class JablotronSensor(JablotronCommon):
    _value: float = field(default=0, init=False)

    @property
    def value(self) -> float:
        return self._value

    @value.setter
    @log_change
    def value(self, val: float) -> None:
        self._value = val


@dataclass
class JablotronAlert(JablotronCommon):
    _value: str = field(default="OK", init=False)
    _message: str = field(default="", init=False)

    @property
    def value(self) -> str:
        return self._value

    @value.setter
    @log_change
    def value(self, val: str) -> None:
        self._value = val

    @property
    def message(self) -> str:
        return self._message

    @message.setter
    @log_change
    def message(self, message: str) -> None:
        self._message = message


@dataclass
class JablotronStatusText(JablotronCommon):
    _message: str = field(default="", init=False)

    @property
    def active(self) -> str:
        return self._message != "" or self._message is None

    @property
    def message(self) -> str:
        return self._message

    @message.setter
    @log_change
    def message(self, message: str) -> None:
        self._message = message


class JA80CentralUnit(object):
    _year = datetime.datetime.now().year

    # Statuses
    STATUS_MAINTENANCE = "Maintenance"
    STATUS_SERVICE = "Service"
    STATUS_NORMAL = "Normal"
    STATUS_ELEVATED = [STATUS_SERVICE, STATUS_MAINTENANCE]

    SYSTEM_MODE_SPLIT = "Split"
    SYSTEM_MODE_UNSPLIT = "Unsplit"
    SYSTEM_MODE_PARTIAL = "Partial"

    _ZONE_UNSPLIT = 1

    # #97: if no data has arrived from the panel for this long the connection is
    # considered stale and all entities are marked unavailable. The watchdog
    # checks at the (shorter) interval below.
    CONNECTION_DATA_TIMEOUT_SECONDS = 30
    CONNECTION_WATCHDOG_INTERVAL_SECONDS = 10
    # How long initialize() waits for the first status of the panel.
    INITIAL_STATE_TIMEOUT_SECONDS = 20

    def _create_led(self, id_: int, name: str, type: str) -> JablotronLed:
        led = JablotronLed(id_)
        led.name = f"{CENTRAL_UNIT_MODEL} {name}"
        led.manufacturer = MANUFACTURER
        led.type = type
        return led

    def __init__(
        self,
        hass: HomeAssistant,
        config: Dict[str, Any],
        options: Dict[str, Any] = None,
    ) -> None:
        self._hass: HomeAssistant.core = hass
        self._config: Dict[str, Any] = config
        self._options: Dict[str, Any] = options
        self._settings = JablotronSettings()
        self._connection = JablotronConnection.factory(config[CABLE_MODEL], config[CONFIGURATION_SERIAL_PORT])
        # #97: tracks the last published connection-alive state so the watchdog
        # only refreshes/logs on an edge (alive -> stale or stale -> alive).
        self._connection_was_alive = True
        try:
            self._max_number_of_wired_devices = config[CONFIGURATION_NUMBER_OF_WIRED_DEVICES]
        except KeyError:
            self._max_number_of_wired_devices = MIN_NUMBER_OF_WIRED_DEVICES

        self._addresses_without_wireless = set()  # as reported by the panel

        self._zones = {}
        self._zones[1] = JablotronZone(1)
        self._zones[2] = JablotronZone(2)
        self._zones[3] = JablotronZone(3)
        self.central_device = JablotronControlPanel(0)
        self.central_device.model = CENTRAL_UNIT_MODEL
        # device that receives fault alerts such as tamper alarms and communication failures
        self.central_device.name = f"{CENTRAL_UNIT_MODEL} Control panel"
        self.central_device.manufacturer = MANUFACTURER
        self.central_device.type = DEVICE_CONTROL_PANEL
        self._devices = {}
        self._devices[0] = self.central_device  # add central device as a device so it gets an entity
        self._leds = {
            "A": self._create_led(1, "zone A armed", "armed led"),
            "B": self._create_led(2, "zone B armed", "armed led"),
            "C": self._create_led(3, "zone C armed", "armed led"),
            "ALARM": self._create_led(4, "alarm", "alarm led"),
            "POWER": self._create_led(5, "power", "power led"),
        }

        self._last_event_data = None

        self._master_code = config[CONFIGURATION_PASSWORD]
        # this is in scale 0 - 40, 0 - 100% ?
        self._rf_level = JablotronSensor(1)
        self._rf_level.name = f"{CENTRAL_UNIT_MODEL} RF level"
        self._rf_level.manufacturer = MANUFACTURER
        self._rf_level.type = "signal"
        self.last_state = None
        self.system_status = None

        self._alert = JablotronAlert(2)
        self._alert.name = f"{CENTRAL_UNIT_MODEL} Alert"
        self._alert.type = "alert"

        self._statustext = JablotronStatusText(3)
        self._statustext.name = f"{CENTRAL_UNIT_MODEL} Status Text"
        self._statustext.type = "status"

        self._query = JablotronButton(4)
        self._query.name = f"{CENTRAL_UNIT_MODEL} Query Button"
        self._query.type = "button"

        self._keypad_contact = JablotronKeypadContact(1)
        self._keypad_contact.name = f"{CENTRAL_UNIT_MODEL} Keypad door contact"
        self._keypad_contact.type = "keypad contact"

        # #151 read-only: the panel's own clock (day/month/hour/minute) as reported
        # in event records, plus its drift vs HA time at that event. Both update ONLY
        # when an event arrives (arm/disarm/alarm/...), not continuously. None until
        # the first event so the sensors read "unknown" rather than a bogus value.
        self._panel_time = JablotronSensor(5)
        self._panel_time.name = f"{CENTRAL_UNIT_MODEL} Panel time"
        self._panel_time.manufacturer = MANUFACTURER
        self._panel_time.type = "panel_time"
        self._panel_time._value = None
        self._panel_time_drift = JablotronSensor(6)
        self._panel_time_drift.name = f"{CENTRAL_UNIT_MODEL} Panel time drift"
        self._panel_time_drift.manufacturer = MANUFACTURER
        self._panel_time_drift.type = "panel_time_drift"
        self._panel_time_drift._value = None

        self._active_devices = {}
        self._active_devices_tmp = {}
        # #153 follow-up: device_id -> time.monotonic() of last active report,
        # drives the ack-independent staleness sweep.
        self._device_last_active = {}
        # #153 follow-up: device_id -> wall-clock datetime of last active report,
        # surfaced as a diagnostic entity attribute (the monotonic dict above is
        # immune to clock changes and stays the source of truth for the sweep).
        self._device_last_active_wall = {}
        self._active_codes = {}
        self._codes = {}
        # #83: code_id -> wall-clock datetime the code was last used (arm/disarm).
        # Surfaced as a `last_used` attribute on the code entities; the existing
        # active/inactive state is unchanged (non-breaking).
        self._code_last_used_wall = {}
        self._device_query_pending = False
        self._force_query = False
        # Used by the setup page (programming/session.py). While a setup session is active nothing else may
        # press keys on the bus.
        self.setup_active: bool = False
        self.setup_record_listener: Optional[Callable[[bytes], None]] = None
        # Awaited when Home Assistant stops, while the connection still works.
        self.before_stop: Optional[Callable[[], Any]] = None
        self._last_state = None
        self._mode = None

        self._stop = asyncio.Event()
        self._tasks = []  # background tasks started by initialize()
        self._unsub_stop_listener = None
        self._havestate = asyncio.Event()  # has the first state message been received

        if CONFIGURATION_CENTRAL_SETTINGS in config:
            self.mode = config[CONFIGURATION_CENTRAL_SETTINGS][DEVICE_CONFIGURATION_SYSTEM_MODE]
            self._settings.add_setting(
                JablotronSettings.SETTING_ARM_WITHOUT_CODE,
                not config[CONFIGURATION_CENTRAL_SETTINGS][DEVICE_CONFIGURATION_REQUIRE_CODE_TO_ARM],
            )
        else:
            self.mode = self.SYSTEM_MODE_UNSPLIT
        devices = {}
        if CONFIGURATION_DEVICES in config:
            devices = config[CONFIGURATION_DEVICES]
        codes = {}
        if CONFIGURATION_CODES in config:
            codes = config[CONFIGURATION_CODES]
        for key, value in devices.items():
            device = self.get_device(int(key))
            device.name = value["name"]
            device.type = value["type"]
            device.serial_number = value["serial_number"]
            device._reaction = value["reaction"]
            # unknown if the panel did not send it when the device was added
            device.zone = self.get_zone(value["zone"]) if value["zone"] in (1, 2, 3) else None
            device.model = value["model"]
            device.manufacturer = value["manufacturer"]
        for key, value in codes.items():
            code = self.get_code(int(key))
            code.name = value["name"]
            code._reaction = value["reaction"]
            code.code1 = value["code1"]
            code.code2 = value["code2"]
            code.enabled = True

        global expected_warning_level
        try:
            if options[CONFIGURATION_QUIETEN_EXPECTED_WARNINGS]:
                expected_warning_level = logging.DEBUG
            else:
                expected_warning_level = logging.WARN
        except:
            pass

        global verbose_connection_logging
        try:
            verbose_connection_logging = options[CONFIGURATION_VERBOSE_CONNECTION_LOGGING]
        except:
            pass

    @property
    def connection_alive(self) -> bool:
        # #97: the connection is alive only if data has arrived recently. The
        # HID read blocks indefinitely, so a dead link produces no exception -
        # silence is the only signal we have.
        return self._connection.seconds_since_last_data < self.CONNECTION_DATA_TIMEOUT_SECONDS

    async def _refresh_all_entities(self) -> None:
        # #97: re-publish every entity-backed object so Home Assistant re-reads
        # `available` (which now depends on connection_alive). The objects are
        # @dataclass instances and therefore unhashable, so we de-duplicate by
        # identity via a dict keyed on id(); the central device in particular
        # appears both as `central_device` and as `_devices[0]`.
        candidates = [
            self.central_device,
            *self._devices.values(),
            *self._zones.values(),
            *self._codes.values(),
            *self._leds.values(),
            self._statustext,
            self._alert,
            self._query,
            self._keypad_contact,
            self._rf_level,
        ]
        objects = {id(obj): obj for obj in candidates if obj is not None}
        for obj in objects.values():
            try:
                await obj.publish_updates()
            except Exception as ex:
                LOGGER.debug(f"Failed to refresh entity {obj}: {ex}")

    async def _connection_watchdog(self) -> None:
        # #97: periodically check whether the panel is still talking to us and,
        # on a transition, refresh all entities so their availability flips.
        while not self._stop.is_set():
            await asyncio.sleep(self.CONNECTION_WATCHDOG_INTERVAL_SECONDS)
            alive = self.connection_alive
            if alive != self._connection_was_alive:
                self._connection_was_alive = alive
                if alive:
                    LOGGER.info("Connection to JA80 recovered, marking entities available")
                else:
                    LOGGER.warning(
                        "No data from JA80 for over "
                        f"{self.CONNECTION_DATA_TIMEOUT_SECONDS}s, marking entities unavailable"
                    )
                await self._refresh_all_entities()

    async def initialize(self) -> None:
        """Connect and wait for the panel's first status.

        Raises TimeoutError if none arrives. Nothing is left running then.
        """
        global _loop

        LOGGER.info("initializing")
        await self._connection.connect()
        if not self._hass is None:
            self._unsub_stop_listener = self._hass.bus.async_listen(
                EVENT_HOMEASSISTANT_STOP, self._stop_with_home_assistant
            )
        _loop = asyncio.get_running_loop()
        self._tasks = [
            asyncio.create_task(coroutine)
            for coroutine in (
                self.processing_loop(),
                self._connection.read_send_packet_loop(),
                self._connection_watchdog(),
                # #153 follow-up: ack-independent safety-net sweep for stale detectors.
                self._stale_device_sweep_loop(),
            )
        ]
        try:
            await asyncio.wait_for(self._havestate.wait(), self.INITIAL_STATE_TIMEOUT_SECONDS)
        except BaseException:  # also when the setup is cancelled
            await self.shutdown()
            raise
        LOGGER.info(f"initialization done.")

    @property
    def fresh_panel_state(self) -> Optional[int]:
        """State byte of the last status received after our last key press, None if there was none yet."""
        return self._connection._panel_state

    @property
    def panel_state_listener(self) -> Optional[Callable[[int], None]]:
        """Called with the state byte of every status received, also when nothing changed."""
        return self._connection.panel_state_listener

    @panel_state_listener.setter
    def panel_state_listener(self, listener: Optional[Callable[[int], None]]) -> None:
        self._connection.panel_state_listener = listener

    @property
    def command_idle(self) -> bool:
        return self._connection._cmd_q.empty() and self._connection._send_cmd is None

    def is_code_required_for_arm(self) -> bool:
        value = self._settings.get_setting(JablotronSettings.SETTING_ARM_WITHOUT_CODE)
        return value is None or value == False

    @property
    def devices(self) -> List[JablotronDevice]:

        def registered(device: JablotronDevice):

            if (
                device.serial_number is not None and device.reaction != JablotronConstants.REACTION_OFF
            ) or device.model == "wired":
                return True

            return False

        return list(
            filter(
                registered,
                [self.get_device(i) for i in range(1, MAX_NUMBER_OF_DEVICES)],
            )
        )

    def _mark_wired_devices(self) -> None:
        """The number of wired inputs and the addresses may arrive in any order."""
        for device_id in self._addresses_without_wireless:
            wired = 1 <= device_id <= self._max_number_of_wired_devices
            self.get_device(device_id).model = "wired" if wired else None

    @property
    def zones(self) -> List[JablotronZone]:
        return sorted(
            [zone for zone in self._zones.values() if zone.enabled],
            key=lambda zone: zone._id,
        )

    @property
    def codes(self) -> List[JablotronCode]:
        return sorted(
            [code for code in self._codes.values() if code.enabled],
            key=lambda code: code._id,
        )

    @property
    def leds(self) -> List[JablotronLed]:
        return self._leds.values()

    @property
    def serial_port(self) -> str:
        # 		return  "/dev/hidraw0"
        return self._connection.device

    @property
    def led_a(self) -> bool:
        return self._leds["A"].active

    @led_a.setter
    def led_a(self, led_a: bool) -> None:
        self._leds["A"].active = led_a

    @property
    def led_b(self) -> bool:
        return self._leds["B"].active

    @led_b.setter
    def led_b(self, led_b: bool) -> None:
        self._leds["B"].active = led_b

    @property
    def led_c(self) -> bool:
        return self._leds["C"].active

    @led_c.setter
    def led_c(self, led_c: bool) -> None:
        self._leds["C"].active = led_c

    @property
    def led_power(self) -> bool:
        return self._leds["POWER"].active

    @led_power.setter
    def led_power(self, led_power: bool) -> None:
        self._leds["POWER"].active = led_power

    @property
    def led_alarm(self) -> bool:
        return self._leds["ALARM"].active

    @led_alarm.setter
    def led_alarm(self, led_alarm: bool) -> None:
        self._leds["ALARM"].active = led_alarm

    @property
    def rf_level(self) -> JablotronSensor:
        return self._rf_level

    @rf_level.setter
    def rf_level(self, rf_level: int) -> None:
        self._rf_level.value = rf_level

    @property
    def alert(self) -> JablotronAlert:
        return self._alert

    @alert.setter
    def alert(self, alert: str) -> None:
        self._alert.value = alert

    @property
    def statustext(self) -> JablotronStatusText:
        return self._statustext

    @statustext.setter
    def statustext(self, statustext: str) -> None:
        self._statustext.message = statustext

    @property
    def query(self) -> JablotronButton:
        return self._query

    @property
    def keypad_contact(self) -> JablotronKeypadContact:
        return self._keypad_contact

    @property
    def panel_time(self) -> JablotronSensor:
        return self._panel_time

    @property
    def panel_time_drift(self) -> JablotronSensor:
        return self._panel_time_drift

    @property
    def system_status(self) -> str:
        return self._system_status

    @system_status.setter
    @log_change
    def system_status(self, system_status: str) -> None:
        self._system_status = system_status

    def update_options(self, options: Dict[str, Any] = None) -> None:
        self._options = options
        for zone in self._zones.values():
            asyncio.get_event_loop().create_task(zone.publish_updates())

    @property
    def mode(self) -> int:
        return self._mode

    @mode.setter
    @log_change
    def mode(self, mode: int) -> None:
        self._mode = mode
        for zone in self._zones.values():
            if not mode == JA80CentralUnit.SYSTEM_MODE_UNSPLIT or zone._id == JablotronSettings.ZONE_UNSPLIT:
                zone.enabled = True
            else:
                zone.enabled = False

    # Source bytes that are neither a device (1-50, 0x33 = control panel) nor a user code (0x40 master,
    # 0x41-0x72 codes 1-50). Values from the panel's display texts; 0x3F is reported for actions done
    # without a code (e.g. "Completely set without code", "Partial Set A" by key).
    NON_DEVICE_SOURCES = {
        0x34: "Keypad",
        0x35: "Communicator",
        0x36: "Signal 0/4",
        0x37: "Signal 1/4",
        0x38: "Signal 2/4",
        0x39: "Signal 3/4",
        0x3A: "Signal 4/4",
        0x3B: "Code",
        0x3C: "PGX",
        0x3D: "PGY",
        0x3F: "No code",
        0x7E: "ARC code",
        0x7F: "Service code",
    }

    def _get_source(self, source: bytes) -> Union[JablotronDevice, JablotronCode, None]:
        if source is None or source in JA80CentralUnit.NON_DEVICE_SOURCES:
            return None
        if source < 0x40:
            # source is device
            # TODO convert bytes to int (1-50)
            return self.get_device(source)
        else:
            # source is code
            # TODO convert bytes to int (1-50)
            return self.get_code(source - 64)

    def _get_zone_actor(self, source: bytes) -> Union[JablotronCommon, JablotronOtherSource, None]:
        if source in JA80CentralUnit.NON_DEVICE_SOURCES:
            return JablotronOtherSource(source, JA80CentralUnit.NON_DEVICE_SOURCES[source])
        return self._get_source(source)

    def _get_source_name(self, source: bytes) -> str:
        if source is None:
            return "Unknown"
        if source in JA80CentralUnit.NON_DEVICE_SOURCES:
            return JA80CentralUnit.NON_DEVICE_SOURCES[source]
        source_obj = self._get_source(source)
        if source_obj is None:
            return "Unknown"
        else:
            return source_obj.name

    def get_device(self, id_: int) -> JablotronDevice:
        if id_ == 51 or id_ == 0:
            return self.central_device
        if not id_ in self._devices:
            self._devices[id_] = JablotronDevice(id_)
        return self._devices[id_]

    def get_code(self, id_: int) -> JablotronCode:
        if not id_ in self._codes:
            self._codes[id_] = JablotronCode(id_)
        return self._codes[id_]

    def get_zone(self, id_: str) -> JablotronZone:
        if self.mode == JA80CentralUnit.SYSTEM_MODE_UNSPLIT:
            return self._zones[JablotronSettings.ZONE_UNSPLIT]
        if not id_ in self._zones:
            self._zones[id_] = JablotronZone(id_)
        return self._zones[id_]

    def _device_tampered(self, source: bytes) -> None:
        if source in JA80CentralUnit.NON_DEVICE_SOURCES:
            return
        device = self.get_device(source)
        device.tampered = True
        if source == 0x00:
            # central unit tampering?
            for zone in self._zones.values():
                zone.tamper()
        else:
            zone = self._get_zone_via_object(device)
            if zone is not None:
                zone.tamper(device)
            else:
                LOGGER.info("Tampered device not configured in Home Assistant")

    def _device_battery_low(self, source: bytes) -> None:
        if source in JA80CentralUnit.NON_DEVICE_SOURCES:
            return
        device = self.get_device(source)
        device.battery_low = True

    def notify_service(self) -> None:
        for zone in self._zones.values():
            zone.status = JablotronZone.STATUS_SERVICE

    def is_elevated(self) -> bool:
        for zone in self._zones.values():
            if zone.status == JablotronZone.STATUS_SERVICE:
                return True

        return False

    def _call_zones(self, source_id: bytes = None, function_name: str = None) -> None:
        for zone in self._zones.values():
            if zone is not None:
                function = getattr(zone, function_name)
                source = self._get_zone_actor(source_id)
                function(source)

    def _get_zone(self, zone_id: int) -> JablotronZone:
        return self._zones[zone_id]

    def _call_zone(self, zone_id: int, function_name: str = None, by: str = None) -> None:
        zone = self._get_zone(zone_id)
        if zone is not None:
            function = getattr(zone, function_name)
            source = self._get_zone_actor(by)
            function(source)

    # devices  can be set to different zones even if system is unsplit
    def _get_zone_via_object(self, object: JablotronCommon) -> JablotronZone:
        if self.mode == JA80CentralUnit.SYSTEM_MODE_UNSPLIT:
            return self._zones[JablotronSettings.ZONE_UNSPLIT]
        else:
            return object.zone

    def _clear_triggers(self) -> None:
        # #153 fix (heifisch): deactivate only currently-active sources; the persistent
        # _active_devices/_active_codes registries stay populated for reconciliation.
        for device in self._active_devices.values():
            device.active = False
        for code in self._active_codes.values():
            code.active = False

    def _clear_source(self, source_id: bytes) -> None:
        source = self._get_source(source_id)
        if source is not None:
            source.active = False

    # These go through _devices, not devices: the latter has only the registered detectors, but faults are
    # also recorded for the control panel (_devices[0]) and for devices that are not registered.
    def _clear_tampers(self) -> None:
        for device in self._devices.values():
            if device.tampered:
                device.tampered = False

    def _clear_battery(self) -> None:
        for device in self._devices.values():
            if device.battery_low:
                device.battery_low = False

    def _activate_source(self, source_id: bytes, type=None) -> None:
        source = self._get_source(source_id)
        if isinstance(source, JablotronDevice):
            self._activate_device(source)
            self._activate_device_tmp(source)
        elif isinstance(source, JablotronCode):
            self._activate_code_object(source)
        elif source_id in JA80CentralUnit.NON_DEVICE_SOURCES:
            name = JA80CentralUnit.NON_DEVICE_SOURCES[source_id]
            LOGGER.debug(f"Source {source_id} ({name}) is not a device")
        else:
            LOGGER.warning(f"Unknown source type {source_id}")

    def _activate_code(self, code_id, action=None):
        code = self._get_source(code_id)
        self._activate_code_object(code, action)

    def _clear_code(self, code_id):
        code = self._get_source(code_id)
        if isinstance(code, JablotronCode):
            code.active = False

    def _activate_code_object(self, source, action=None):
        # is there need to trigger state for code?
        if isinstance(source, JablotronCode):
            was_active = source.active
            self._active_codes[source._id] = source
            source.active = True
            # #83: record when this code was last used (arm/disarm).
            self._code_last_used_wall[source._id] = datetime.datetime.now(datetime.timezone.utc)
            # #83/#98 follow-up: fire a logbook event on each fresh code use so every
            # code gets its own usage history (logbook.py describes it and links it to
            # the code entity). Only on the off->on transition = one entry per use.
            if not was_active and self._hass is not None:
                self._fire_code_used_event(source, action)
            zone = self._get_zone_via_object(source)
            if not zone is None:
                zone.code_activated(source)

    def _fire_code_used_event(self, source, action=None) -> None:
        # #83/#98: emit one logbook event per code use; logbook.py renders it.
        # Callers guard that self._hass is not None. `action` ("arm"/"disarm") lets the
        # describer say "was used to arm/disarm"; None (e.g. panic/tamper code use)
        # renders as plain "was used".
        unique_id = f"{DOMAIN}.{self.serial_port}.{source.id_part}.{source._id}"
        # #83/#98 follow-up: include the resolved entity_id. HA associates a recorded
        # event with an entity via event.data["entity_id"], and the entity-scoped
        # logbook (the code's own "Activity") filters on that. Without it the entry
        # shows only in the GLOBAL logbook, not on the code entity itself.
        entity_id = None
        try:
            from homeassistant.helpers import entity_registry as er

            entity_id = er.async_get(self._hass).async_get_entity_id("binary_sensor", DOMAIN, unique_id)
        except Exception:
            entity_id = None
        self._hass.bus.async_fire(
            EVENT_CODE_USED,
            {
                "code_id": source._id,
                "name": source.name,
                "unique_id": unique_id,
                "entity_id": entity_id,
                "action": action,
            },
        )

    def _record_code_use(self, code_id, action="disarm") -> None:
        # #83/#98 follow-up: arming routes through _activate_code -> _activate_code_object,
        # which records the use and fires the logbook event. Disarming (Unsetting / alarm
        # cancelled by user) only clears the code via _clear_code, so the use was never
        # recorded and no entry ever appeared. Record it here, without marking the code
        # active (the disarm clears it).
        code = self._get_source(code_id)
        if not isinstance(code, JablotronCode):
            return
        self._code_last_used_wall[code._id] = datetime.datetime.now(datetime.timezone.utc)
        if self._hass is not None:
            self._fire_code_used_event(code, action)
            # disarm does not toggle code.active, so no @log_change render fires here;
            # trigger one explicitly so the code entity's last_used attribute updates.
            asyncio.get_event_loop().create_task(code.publish_updates())

    def _update_device(self):
        # #153 fix (heifisch): reconcile against the set found in the current query round.
        # A device in the persistent set but absent from this round (i.e. it closed) is
        # turned off independently of other still-open detectors.
        for device in self._active_devices.values():
            if device.device_id in self._active_devices_tmp:
                device.active = True
            else:
                device.active = False
        self._active_devices_tmp.clear()

    def _activate_device(self, source):
        if isinstance(source, JablotronDevice):
            source.active = True
            self._active_devices[source.device_id] = source
            # #153 follow-up: record when this device was last reported active so
            # the staleness sweep can deactivate it if the panel stops reporting it.
            self._device_last_active[source.device_id] = time.monotonic()
            self._device_last_active_wall[source.device_id] = datetime.datetime.now(datetime.timezone.utc)
            zone = self._get_zone_via_object(source)
            if not zone is None:
                zone.device_activated(source)

    def _activate_device_tmp(self, source):
        # #153 fix (heifisch): record the device in the current query round so
        # _update_device() can deactivate devices that are no longer reported.
        if isinstance(source, JablotronDevice):
            source.active = True
            self._active_devices_tmp[source.device_id] = source

    def _refresh_active_detectors_last_seen(self) -> None:
        # #208 follow-up: the panel still reports "triggered detector", but we
        # suppress the keypad query (the detector is already shown). Refresh the
        # known-active detectors' last-seen time so the staleness sweep does not
        # falsely clear a still-open single detector. On close the panel stops
        # reporting "triggered", the timestamp goes stale, and the sweep clears
        # it as intended.
        refresh_mono = time.monotonic()
        refresh_wall = datetime.datetime.now(datetime.timezone.utc)
        for device in self._active_devices.values():
            if device.active is True:
                self._device_last_active[device.device_id] = refresh_mono
                self._device_last_active_wall[device.device_id] = refresh_wall

    def _sweep_stale_devices(self) -> list:
        # #153 follow-up: ack-independent safety net. Deactivate any active device
        # not re-reported active for longer than DEVICE_STALE_TIMEOUT_SECONDS. This
        # NEVER activates a device; it only turns off detectors the panel has
        # silently stopped reporting (e.g. a closed door whose "?" query
        # reconciliation never ran because the detail-query response overflowed).
        #
        # #208 follow-up fix: only sweep while DISARMED. When armed (or arming /
        # entry-delay), the panel stops cycling the detail-query, so an open
        # detector is no longer re-reported even though it is still physically
        # open - sweeping then would falsely clear genuinely-open detectors.
        if not JablotronState.is_disarmed_state(self._last_state):
            return []
        now = time.monotonic()
        deactivated = []
        for device in self._active_devices.values():
            if device.active is not True:
                continue
            # Default to now so a device with no recorded timestamp is treated as
            # just-seen and is NOT swept.
            last = self._device_last_active.get(device.device_id, now)
            if now - last > DEVICE_STALE_TIMEOUT_SECONDS:
                LOGGER.info(
                    f"Detector {device.device_id} not reported for "
                    f">{DEVICE_STALE_TIMEOUT_SECONDS}s, marking inactive"
                )
                device.active = False
                deactivated.append(device)
        return deactivated

    def _active_tracked_devices(self) -> list:
        # #153 follow-up: active detectors that carry a last-active timestamp.
        # The sweep loop republishes these every tick so their live attributes
        # (seconds_since_reported / last_reported_active) refresh in the UI -
        # which otherwise only happens when the device's own state changes.
        return [
            device
            for device in self._active_devices.values()
            if device.active is True and device.device_id in self._device_last_active
        ]

    async def _stale_device_sweep_loop(self) -> None:
        # #153 follow-up: periodically run the ack-independent staleness sweep,
        # then republish still-active detectors so their staleness attributes
        # tick live (HA re-reads attributes only when an entity writes state).
        while not self._stop.is_set():
            await asyncio.sleep(STALE_SWEEP_INTERVAL_SECONDS)
            for device in self._sweep_stale_devices():
                try:
                    await device.publish_updates()
                except Exception:
                    pass
            for device in self._active_tracked_devices():
                try:
                    await device.publish_updates()
                except Exception:
                    pass

    def _fault_source(self, source_id: bytes) -> None:
        source = self._get_source(source_id)
        if isinstance(source, JablotronDevice):
            source.available = False
        elif source_id in JA80CentralUnit.NON_DEVICE_SOURCES:
            LOGGER.warning(f"Fault reported for {JA80CentralUnit.NON_DEVICE_SOURCES[source_id]}")
        else:
            LOGGER.error(f"Fault called for none device:{source_id}")

    def _clear_fault(self, source_id: bytes) -> None:
        source = self._get_source(source_id)
        if isinstance(source, JablotronDevice):
            source.available = True
        elif source_id in JA80CentralUnit.NON_DEVICE_SOURCES:
            LOGGER.info(f"Fault cleared for {JA80CentralUnit.NON_DEVICE_SOURCES[source_id]}")
        else:
            LOGGER.error(f"Clear_Fault called for none device:{source_id}")

    def _clear_faults(self) -> None:
        for device in self._devices.values():
            if not device.available:
                device.available = True

    def _alarm_via_source(self, source_id: bytes) -> None:
        source = self._get_source(source_id)
        self._get_zone_via_object(source).alarm(source)

    def _activate_panic_alert(self, source_id: bytes) -> None:
        self._alarm_via_source(source_id)

    # Event codes the panel defines (names as in Jablotron's event texts) that have no handler above.
    OTHER_EVENT_NAMES = {
        0x00: "Alarm after panel powering up",
        0x0A: "Panic alarm",
        0x0B: "Setting/Unsetting",
        0x12: "Communicator fault",
        0x13: "Communicator is working",
        0x16: "Periphery activated",
        0x18: "RF jamming detected",
        0x1C: "Unsetting zone A",
        0x1D: "Unsetting zone B",
        0x1E: "Setting zone C",
        0x1F: "Unsetting zone C",
        0x20: "Next-delay zone alarm",
        0x22: "Test OK",
        0x23: "Test error",
        0x32: "Low SIM card credit",
        0x33: "SMS transfer from line",
        0x43: "Alarm end",
        0x45: "Data could not be sent to ARC 1",
        0x46: "Data sent to ARC 2",
        0x47: "Data could not be sent to ARC 2",
        0x48: "Data sent to a 3rd place",
        0x49: "Data could not be sent to a 3rd place",
        0x4A: "Data sent to a 4th place",
        0x4B: "Data could not be sent to a 4th place",
        0x4C: "Data sent to another place",
        0x4D: "Data could not be sent to another place",
        0x4F: "Control panel reset",
        0x53: "No connection",
        0x54: "Connection renewal",
        0x55: "Master code reset (1234)",
        0x56: "Master code changed",
        0x57: "Report successfully sent",
        0x58: "Report not sent",
        0x59: "AC fault longer than 30 minutes",
        0x5B: "Technical check",
        0x60: "Engineer reset",
        0x61: "Engineer reset cleared",
        0x62: "Date/time changed",
        0x63: "Set with bypass",
    }
    OTHER_EVENTS_WARN = {
        0x00,
        0x0A,
        0x12,
        0x18,
        0x20,
        0x23,
        0x45,
        0x47,
        0x49,
        0x4B,
        0x4D,
        0x53,
        0x55,
        0x58,
        0x59,
    }

    def _process_event(self, data: bytearray, packet_data: str) -> None:
        date_time_obj = self._get_timestamp(data[1:5])  # type: Optional[datetime.datetime]
        # #151 read-only: update the panel-clock + drift sensors from this event.
        self._update_panel_clock(date_time_obj)
        event_type = data[5]
        event_name = "Unknown"  # default name to Unknown if we don't know what it is
        warn = False  # by defalt we will log an info message, but for important items we will install warn
        source = data[6]
        # codes 40 master code, 41 - 50 codes 1-10
        # can source be also code? Now assuming it is device.
        # logic for codes and devices? devices in range hex 01 - ??, codes in 40 -
        if event_type == 0x01:
            event_name = "Instant zone Alarm"
            self._activate_source(source)
        elif event_type == 0x02:
            event_name = "Delay zone Alarm"
            self._activate_source(source)
        elif event_type == 0x03:
            event_name = "Fire zone Alarm"
            self._activate_source(source)
        elif event_type == 0x04:
            event_name = "Panic Alarm"
            self._activate_source(source)
        elif event_type == 0x05:
            event_name = "Tampering alarm"
            # entering service mode, source = by which id
            self._device_tampered(source)
            self._activate_source(source)
            warn = True
            # if source == 0x0:
            # 	event_name += ", Control panel"
        elif event_type == 0x06:
            event_name = "Tampering key pad (wrong code?)"
            warn = True
            self._device_tampered(source)
            self._activate_source(source)
        elif event_type == 0x07:
            event_name = "Fault"
            warn = True
            self._fault_source(source)
        elif event_type == 0x08:
            event_name = "Setting"
            self._activate_code(source, action="arm")
            self._clear_triggers()
            self._call_zones(function_name="arming", source_id=source)
        elif event_type == 0x09:
            event_name = "Unsetting"
            # unsetting, source = by which code
            self._clear_code(source)
            # #83/#98 follow-up: disarm attributes the code but never activates it, so
            # record the code use here for the per-code usage logbook.
            self._record_code_use(source)
            self._call_zones(function_name="disarm", source_id=source)
        elif event_type == 0x0C:
            event_name = "Completely set without code"
            # self._zones[JablotronSettings.ZONE_UNSPLIT].armed(source)
            self._call_zones(function_name="arming", source_id=source)
        elif event_type == 0x0D:
            event_name = "Partial Set A"
            self._activate_code(source, action="arm")
            self._call_zone(1, by=source, function_name="arming")
        elif event_type == 0x0E:
            event_name = "Lost communication with device"
            warn = True
            self._fault_source(source)
        elif event_type == 0x0F:
            event_name = "Power fault of control panel"
            warn = True
            self._activate_source(source)
        elif event_type == 0x10:
            event_name = "Control panel power O.K."
            self._clear_source(source)
        elif event_type == 0x11:
            event_name = "Discharged battery"
            warn = True
            self._device_battery_low(source)
        elif event_type == 0x14:
            event_name = "Backup battery fault"
            warn = True
            self._device_battery_low(source)
            self._activate_source(source)
        elif event_type == 0x15:
            event_name = "Backup battery O.K."
            source_obj = self._get_source(source)
            if isinstance(source_obj, JablotronDevice):
                source_obj.battery_low = False
            self._clear_source(source)
        elif event_type == 0x17:
            event_name = "24 hours"  # for example panic alarm
            # 24 hours code=source
            self._activate_source(source)
        elif event_type == 0x1A:
            event_name = "Setting Zone A"
            self._activate_code(source, action="arm")
            self._call_zone(1, by=source, function_name="arming")
        elif event_type == 0x1B:
            event_name = "Setting Zone B"
            self._activate_code(source, action="arm")
            self._call_zone(2, by=source, function_name="arming")
        elif event_type == 0x21:
            event_name = "Partial Set A,B"
            self._activate_code(source, action="arm")
            self._call_zone(1, by=source, function_name="arming")
            self._call_zone(2, by=source, function_name="arming")
        elif event_type == 0x40:
            event_name = "Control panel powering up"
        elif event_type == 0x41:
            event_name = "Enter Elevated Mode"
        elif event_type == 0x42:
            event_name = "Exit Elevated Mode"
        elif event_type == 0x44:
            event_name = "Data sent to ARC"
        elif event_type == 0x4E:
            event_name = "Alarm cancelled by a user"
            # alarm cancelled / disarmed, source = by which code
            self._clear_triggers()
            # code is specific to zone or master TODO
            # #83/#98 follow-up: record the cancelling code for the per-code logbook.
            self._record_code_use(source)
            self._call_zones(function_name="disarm", source_id=source)
        elif event_type == 0x50:
            # received when all tamper alarms are removed (though alarm warnings may be present via status messages)
            event_name = "All tamper contacts OK"
            self._clear_tampers()
        elif event_type == 0x51:
            event_name = "No fault in system"
            # todo: see if this message has any detail
            if source != 0x00:
                self._clear_fault(source)
            else:
                self._clear_faults()
        elif event_type == 0x52:
            event_name = "All devices' power O.K."
            self._clear_battery()
        elif event_type == 0x5A:
            event_name = "Unconfirmed alarm"
            source_obj = self._get_source(source)
            if source_obj is not None and not source_obj.is_central_unit:
                self._activate_source(source)
            # 			else:
            # This event occurs when an entrance delay is caused by an unconfirmed alarm
            # It looks to me like a bug in the firmware to show this as the alarm should only be triggered once
            # the second detector is triggered. But the aim of this software is to replicate the alerts of the alarm system.
            # TODO: Check the alarm logs to see what is registered.
            # 				event_name = event_name + ", Control panel"
            warn = True
        elif event_type == 0x5C:
            event_name = "PGX On"
        elif event_type == 0x5D:
            event_name = "PGX Off"
        elif event_type == 0x5E:
            event_name = "PGY On"
        elif event_type == 0x5F:
            event_name = "PGY Off"

        elif event_type in JA80CentralUnit.OTHER_EVENT_NAMES:
            # known event without a handler: logged with its name, no state change
            event_name = JA80CentralUnit.OTHER_EVENT_NAMES[event_type]
            warn = event_type in JA80CentralUnit.OTHER_EVENTS_WARN

        else:
            LOGGER.error(f"Unknown timestamp event data={packet_data}")
        # crc = data[7]

        # 		if source == 0x0:
        # 			log = f'{event_name}, {date_time_obj.strftime("%H:%M %a %d %b")}'
        # 		else:
        event_time = "unknown time" if date_time_obj is None else date_time_obj.strftime("%H:%M %a %d %b")
        log = f"{event_name}, {source}:{self._get_source_name(source)}, {event_time}"

        if warn:
            LOGGER.warning(log)

        self.central_device.last_event = log

    async def _send_device_query(self, *, manual: bool = False) -> None:
        # The background detector query emulates ? / ESC on the shared bus.
        # Alarm-only users can suppress automatic queries while allowing a
        # deliberate manual refresh and explicit commands.
        # State packets still report A / AB / ABC and disarmed.
        if self.setup_active:
            return
        if not manual and not (self._options or {}).get(
            CONFIGURATION_QUERY_DETECTOR_ACTIVITY,
            DEFAULT_CONFIGURATION_QUERY_DETECTOR_ACTIVITY,
        ):
            return
        if not manual and self._connection.keypad_in_use():
            LOGGER.debug("Detector query held off, a keypad is in use")
            return
        if not self._device_query_pending:
            await self.send_detail_command(keypad_holdoff=not manual)

    def _confirm_device_query(self) -> None:
        self._device_query_pending = False

    async def _process_state(self, data: bytearray, packet_data: str) -> None:

        status = data[1]
        self._havestate.set()

        activity = data[2] & 0x3F  # take lower bit below 0x40
        detail = data[3]
        leds = data[4]
        self.led_a = (leds & 0x08) == 0x08
        self.led_b = (leds & 0x04) == 0x04
        self.led_c = (leds & 0x02) == 0x02
        self.led_power = (
            leds & 0x01
        ) == 0x01  # if this is not set, power is out on control panel and power led flashes
        self.led_alarm = (leds & 0x10) == 0x10  # alert triagle may be flashing or solid
        self.led_solid_alarm = (leds & 0x20) == 0x20  # The alert triangle is solid

        if self.led_solid_alarm:
            self.alert = "Fault"
        elif self.led_alarm:
            self.alert = "Alarm"
        else:
            self.alert = "OK"

        detail_2 = data[5]
        field_2 = data[6]
        # this is probably rf strength 00 = 0%, 0A = 10%, 1E = 75%, 28 = 100%?
        self.rf_level = int(data[7]) / 40.0 * 100.0
        # crc = data[8]
        self._last_state = status

        by = detail if detail in [0x06, 0x12] else None

        if status == JablotronState.ALARM_A or status == JablotronState.ALARM_A_SPLIT:
            self._call_zone(1, by=by, function_name="alarm")
        elif status == JablotronState.ALARM_B or status == JablotronState.ALARM_B_SPLIT:
            self._call_zone(2, by=by, function_name="alarm")
        elif status == JablotronState.ALARM_C or status == JablotronState.ALARM_WITHOUT_ARMING:
            self._call_zones(by, function_name="alarm")
        elif status == JablotronState.ALARM_C_SPLIT:
            self._call_zone(3, by=by, function_name="alarm")

        elif status in JablotronState.STATES_DISARMED:
            self.status = JA80CentralUnit.STATUS_NORMAL
            self._call_zones(function_name="disarm")

            if activity == 0x00 and not self.led_alarm:
                # clear active statuses
                self._clear_triggers()

        elif status == JablotronState.ARMED_ABC:
            self._call_zones(by, function_name="armed")
        elif status == JablotronState.ARMED_A:
            self._call_zone(1, by=by, function_name="armed")
        elif status == JablotronState.ARMED_AB:
            self._call_zone(1, by=by, function_name="armed")
            self._call_zone(2, by=by, function_name="armed")
        elif status == JablotronState.ARMED_SPLIT_A:
            self._call_zone(1, by=by, function_name="armed")
        elif status == JablotronState.ARMED_SPLIT_B:
            self._call_zone(2, by=by, function_name="armed")
        elif status == JablotronState.ARMED_SPLIT_C:
            self._call_zone(3, by=by, function_name="armed")

        elif status == JablotronState.ARMED_ENTRY_DELAY_ABC:
            self._call_zones(by, function_name="entering")
        elif status == JablotronState.ARMED_ENTRY_DELAY_A:
            self._call_zone(1, by=by, function_name="entering")
        elif status == JablotronState.ARMED_ENTRY_DELAY_AB:
            self._call_zone(1, by=by, function_name="entering")
            self._call_zone(2, by=by, function_name="entering")
        elif status == JablotronState.ARMED_ENTRY_DELAY_A_SPLIT:
            self._call_zone(1, by=by, function_name="entering")
        elif status == JablotronState.ARMED_ENTRY_DELAY_B_SPLIT:
            self._call_zone(2, by=by, function_name="entering")
        elif status == JablotronState.ARMED_ENTRY_DELAY_C_SPLIT:
            self._call_zone(3, by=by, function_name="entering")

        elif status == JablotronState.EXIT_DELAY_ABC:
            self._call_zones(by, function_name="arming")
        elif status == JablotronState.EXIT_DELAY_A:
            self._call_zone(1, by=by, function_name="arming")
        elif status == JablotronState.EXIT_DELAY_AB:
            self._call_zone(1, by=by, function_name="arming")
            self._call_zone(2, by=by, function_name="arming")
        elif status == JablotronState.EXIT_DELAY_SPLIT_A:
            self._call_zone(1, by=by, function_name="arming")
        elif status == JablotronState.EXIT_DELAY_SPLIT_B:
            self._call_zone(2, by=by, function_name="arming")
        elif status == JablotronState.EXIT_DELAY_SPLIT_C:
            self._call_zone(3, by=by, function_name="arming")

        if JablotronState.is_armed_state(status):
            state_text = ""
        elif JablotronState.is_service_state(status):
            state_text = "Service"
            self.status = JA80CentralUnit.STATUS_SERVICE
            self.notify_service()
        elif JablotronState.is_maintenance_state(status):
            state_text = "Maintenence"
            self.status = JA80CentralUnit.STATUS_MAINTENANCE
            self.notify_service()
        elif JablotronState.is_exit_delay_state(status):
            state_text = "Exit delay"
        elif JablotronState.is_alarm_state(status):
            state_text = ""
        elif JablotronState.is_entering_delay_state(status):
            state_text = "Entrance delay"
        elif JablotronState.is_disarmed_state(status):
            state_text = ""
        else:
            state_text = "Unknown"
            LOGGER.error(f"Unknown status message status={hex(status)} received data={packet_data}")

        warn = False  # should a warning message be logged
        log = True  # should a message be logged at all

        if activity == 0x00:
            activity_name = ""

        elif activity == 0x01:
            activity_name = "Service"

        elif activity == 0x02:
            activity_name = "Maintenence"

        elif activity == 0x03:
            activity_name = "Enrollment"

        elif activity == 0x04:
            activity_name = "Complete entry"

        elif activity == 0x06:
            warn = True
            activity_name = "Alarm"
            self._activate_source(detail)

        elif activity == 0x07:
            warn = True
            activity_name = "Tamper alarm"
            self._activate_source(detail)

        elif activity == 0x08:
            warn = True
            activity_name = "Fault"
            self._activate_source(detail)

        elif activity == 0x09:
            warn = True
            activity_name = "Discharged battery"
            self._device_battery_low(detail)

        elif activity == 0x0A:
            activity_name = "Set/Unset"

        elif activity == 0x0B:
            activity_name = "Bypass"

        elif activity == 0x0C:
            activity_name = "Exit delay"

        elif activity == 0x0D:
            activity_name = "Entrance delay"

        elif activity == 0x05:
            activity_name = "Signal quality"

        elif activity == 0x0E:
            activity_name = "Test OK"

        elif activity == 0x0F:
            warn = True
            activity_name = "Test error"

        elif activity == 0x11:
            activity_name = "Annual check"

        elif activity == 0x15:
            warn = True
            activity_name = "Engineer reset required"

        elif activity == 0x10:
            # permanent trigger during standard (unset) mode, e.g. a door open detector
            activity_name = "Triggered detector"
            # something is active
            if detail == 0x00:
                # don't send query if we already have "triggered detector" displayed
                if (
                    activity_name not in self.statustext.message
                    or activity_name == self.statustext.message
                    or self._force_query
                ):
                    await self._send_device_query()
                    self._force_query = False
                else:
                    log = False
                    # #208 follow-up: keep still-open detectors fresh while the
                    # query is suppressed, so the staleness sweep does not
                    # falsely clear a genuinely-open single detector.
                    self._refresh_active_detectors_last_seen()
            else:
                self._activate_source(detail)
                self._confirm_device_query()

        elif activity == 0x12:
            activity_name = "Active output"
            self._activate_source(detail)

        elif activity == 0x13:
            activity_name = "Codes"

        elif activity == 0x14:
            # Unconfirmed alarm
            warn = True
            activity_name = "Unconfirmed alarm"
            source_obj = self._get_source(detail)
            if source_obj is not None and not source_obj.is_central_unit:
                self._activate_source(detail)

        elif activity == 0x16:
            activity_name = "Triggered detector (multiple)"
            # multiple things are active
            if detail == 0x00:
                # no details... ask..
                await self._send_device_query()
            else:
                self._activate_source(detail)
                self._confirm_device_query()
            # #153 fix (heifisch): force a re-query on the next single-detector report so
            # the active set is re-enumerated and closed detectors get reconciled off.
            self._force_query = True

        else:
            warn = True
            activity_name = f"Unknown Activity:{hex(activity)}"

        message = f"{activity_name}"

        if detail != 0x0:
            message = message + f", {detail}:{self._get_source_name(detail)}"

        if log:

            # This condition is complex for a couple of reasons
            # Sometime a normal message needs displaying even if there is a Fault in the system, in this case the triangle is solid
            # Also for some status' they can be alarms or normal, e.g. testing a system in maint mode isn't an alert
            if not warn or (warn and self.alert.value == "OK"):

                # build the "non alert" message text out of the state and the activity text
                # if they are different, concatenate them so we don't lose any info
                # note that this is more verbose that the real Jablotron keypad messages and we may remove at some point
                if activity_name == state_text:
                    state_text = message
                else:
                    if state_text != "" and message != "":
                        state_text = state_text + ", " + message
                    elif message != "":
                        state_text = message

                if warn:
                    LOGGER.warning(message)

            # log the message as an alert/alarm since the warning triangle is lit
            else:
                if message != self.alert.message and message != "":
                    LOGGER.warning(message)
                    self.alert.message = message

            if state_text != self.statustext.message:
                self.statustext.message = state_text

        else:
            LOGGER.debug("message: " + message)

        if self._connection.update_devices:
            self._update_device()
            self._connection.update_devices = False

        # LOGGER.info(f'Status: {hex(status)}, {format(status, "008b")}')
        # LOGGER.info(f'{self}')

    def _get_timestamp(self, data: bytearray) -> Optional[datetime.datetime]:
        day = f"{data[0]:02x}"
        month = f"{data[1]:02x}"
        hours = f"{data[2]:02x}"
        minutes = f"{data[3]:02x}"
        date_time_str = f"{self._year}-{month}-{day} {hours}:{minutes}"
        try:
            return datetime.datetime.strptime(date_time_str, "%Y-%m-%d %H:%M")
        except ValueError:
            # e.g. the panel clock was never set; the event itself still counts
            LOGGER.debug(f"Invalid panel time {date_time_str}")
            return None

    def _update_panel_clock(self, panel_dt) -> None:
        # #151 read-only: surface the panel's own clock and its drift vs HA time.
        # panel_dt is naive local time (minute resolution; year assumed). Make it
        # tz-aware in the local zone and record the signed drift (panel - now) in
        # whole seconds. Guarded so it never breaks event processing.
        if panel_dt is None:
            return
        try:
            local_tz = datetime.datetime.now().astimezone().tzinfo
            aware = panel_dt.replace(tzinfo=local_tz)
            self._panel_time.value = aware
            self._panel_time_drift.value = round((aware - datetime.datetime.now(local_tz)).total_seconds())
        except Exception:
            pass

    def _process_settings(self, data: bytearray, packet_data: str) -> None:
        if data[0] == 0xE6 and self.setup_record_listener is not None:
            self.setup_record_listener(bytes(data))
        setting_type_1 = data[1]
        if setting_type_1 == 0x02:
            # E6 02 05 00 4C FF
            # selection lists
            # known index values (range 00-09)
            # 0x00 = exit delay time
            # 0x01 = entrance delay time
            # 0x02 = alarm duration time
            # 0x03 = PGX function
            # 0x04 = PGY function
            index = data[2]
            # running list index value specific to selection
            setting_value = data[3]
            # crc = data[4]
            if index == 0x09 and data[3] <= 9 and data[4] <= 9:
                # E6 02 09 00 04: number of wired inputs, two digits
                self._max_number_of_wired_devices = data[3] * 10 + data[4]
                self._mark_wired_devices()
        elif setting_type_1 == 0x03:
            # E6 03 00 00 21 FF
            # some general settings
            # known index values (range 00-09)
            # 0x00 = setting(armed) without access code
            # 0x03 = exit delay beeps
            # 0x04 = exit delay beeps while partially arming
            # 0x05 = Entrance delay beeps
            # 0x06 = reset enabled
            index = data[2]
            # 0x01 = checked
            # 0x00 = unchecked
            setting_value = data[3]
            if index == 0x00:
                if setting_value == 0x01:
                    self._settings.add_setting(JablotronSettings.SETTING_ARM_WITHOUT_CODE, True)
                else:
                    self._settings.add_setting(JablotronSettings.SETTING_ARM_WITHOUT_CODE, False)
            # crc = data[4]
        elif setting_type_1 == 0x04:
            # some general settings
            # E6 04 02 00 01 00 01 04 01 01 02 00 1D FF
            # E6 04 02 00 01 07 01 04 01 01 02 00 07 FF
            # E6 04 02 00 02 00 01 04 01 01 02 00 1B FF
            # crc = data[12]
            pass
        elif setting_type_1 == 0x06:
            setting_type_2 = data[2]
            if setting_type_2 == 0x00:
                # E6 06 00 00 01 0F 0F 00 00 00 00 34 FF
                # E6 06 00 00 05 04 08 06 02 08 0D 02 FF
                # serial numbers of devices
                device_id = int(data[3]) * 10 + int(data[4])
                # data 5 - 10 serial number as hex
                # 0F 0F at least for wired
                # with same logic 04 08 for JA-81F?
                # 04 08 06 02 08 0D = hex 48628D, serial 04743821 (of JA-81F)
                # crc = data[11]
                device = self.get_device(device_id)
                if data[5:7] == b"\x0f\x0f":  # no wireless device at this address
                    device.serial_number = None
                    device.manufacturer = None
                    device.model = None
                    self._addresses_without_wireless.add(device_id)
                    self._mark_wired_devices()
                else:
                    self._addresses_without_wireless.discard(device_id)
                    serial = "".join(f"{digit:x}" for digit in data[5:11])
                    device.serial_number = f"{int(serial, 16):08d}"
                    device.model = wireless_model(device.serial_number)
                    device.manufacturer = MANUFACTURER
            elif setting_type_2 == 0x01:
                # E6 06 01 00 01 01 01 2B FF
                # device reactions and associated zones
                device_id = int(data[3]) * 10 + int(data[4])
                # LOGGER.debug(f'Settings received data={packet_data}')
                # 0x00 = Off (not set in my setup, instead natural is default)
                # 0x01 = Natural
                # 0x02 = Panic
                # 0x03 = fire alarm
                # 0x04 = 24 hours
                # 0x05 = Next delay
                # 0x06 = Instant
                # 0x07 = Set
                # 0x08 = PG control
                # 0x09 = Set / Unset
                # crc = data[7]
                device = self.get_device(device_id)
                # NOT AVAILABLE AT THIS POINT
                # if self.system_mode == JA80CentralUnit.SYSTEM_MODE_UNSPLIT:
                #    # use only zone A if unsplit system
                #    device.zone = self.zones[1]
                # else:
                device.zone = self.get_zone(data[6])
                device.reaction = data[5]
            elif setting_type_2 == 0x02:
                # E6 06 02 00 01 01 01 39 FF
                # code id, reaction and associated zones
                # code id range 1 - 50
                code_id = int(data[3]) * 10 + int(data[4])
                code = self.get_code(code_id)
                code.reaction = data[5]
                code.zone = self.get_zone(data[6])
                # crc = data[7]
                pass
            elif setting_type_2 == 0x03:
                # E6 06 03 00 00 01 02 03 04 08 00 08 00 01 FF
                # code id and two codes
                # code id range 0 - 50
                # code id 0, code_1 = master code, code_2 = service code
                code_id = int(data[3]) * 10 + int(data[4])
                code = self.get_code(code_id)
                # code_1 5-8
                code1 = "".join(map(lambda x: hex(x)[2:], data[5:9]))
                if not code1 == "ffff":
                    code1 = "".join(map(lambda x: hex(x)[2:], data[5:9]))
                    code.code1 = code1
                    code.enabled = True
                else:
                    code.code1 = None  # removed at the keypad
                # code_2 9-12
                code2 = "".join(map(lambda x: hex(x)[2:], data[9:13]))
                if not code2 == "ffff":
                    code.code2 = code2
                    code.enabled = True
                else:
                    code.code2 = None
                # crc = data[13]
                pass
            elif setting_type_2 == 0x04:
                # E6 06 04 00 00 00 00 00 00 43 FF
                # timers
                # id range 0 - 9
                # timer_id = int(data[3])
                # activity = data[4]
                # hours_start = data[5]
                # minutes_start = data[6]
                # hours_end = data[7]
                # minutes_end =data[8]
                # crc = data[9]
                pass
            elif setting_type_2 == 0x05:
                # E6 06 05 00 3A FF
                # some setting, only one field
                # setting = data[4]
                # crc = data[5]
                pass
            elif setting_type_2 == 0x06:
                # E6 06 06 00 44 FF
                # this tells if system is unsplit, partial or split
                system_type_setting = data[3]
                if system_type_setting == 0x00:
                    # unsplit
                    self.mode = JA80CentralUnit.SYSTEM_MODE_UNSPLIT
                elif system_type_setting == 0x01:
                    # partial
                    self.mode = JA80CentralUnit.SYSTEM_MODE_PARTIAL
                elif system_type_setting == 0x02:
                    # split
                    self.mode = JA80CentralUnit.SYSTEM_MODE_SPLIT
                # crc = data[4]
            elif setting_type_2 == 0x08:
                # E6 06 08 00 01 41 FF
                # some (binary?) settings
                # id range 0-7
                id_ = int(data[3])
                setting = data[4]
                # crc = data[5]
                pass
            elif setting_type_2 == 0x09:
                # E6 06 09 00 00 4B FF
                # some (binary?) settings
                # id range 0-7
                # id = int(data[3])
                # setting = data[4]
                # crc = data[5]
                pass

    def _process_state_detail(self, data: bytearray, packet_data: str) -> None:

        # if we are in elevated mode, don't process the detail
        if self.is_elevated():
            return

        detail = data[1]
        # crc = data[2]
        if detail == 0x00:
            # ???
            pass
        elif detail == 0x01:
            # panic alarm / what to do with this?
            pass
        elif detail == 0x02:
            # alarm / should this alarm all armed zoned?
            pass
        elif detail == 0x03:
            # fire alarm /should this alarm all zones?
            pass
        elif detail == 0x05:
            # battery flat on backup battery
            pass
        elif detail == 0x08:
            # comes at least when trying to enter service mode while already in service mode
            pass
        elif detail == 0x0E:
            # ???
            pass
        elif detail == 0x0B:
            # ???
            pass
        elif detail == 0x0D:
            # ???
            pass
        elif detail == 0x0C:
            # ???
            pass

        else:
            LOGGER.error(f"Unknown state detail received data={packet_data}")

    async def _process_message(self, data: bytearray) -> None:
        packet_data = format_packet(data)
        message_type = JablotronMessage.get_message_type_from_record(data, packet_data)
        if message_type is None:
            return
        if message_type == JablotronMessage.TYPE_STATE:
            await self._process_state(data, packet_data)
        elif message_type == JablotronMessage.TYPE_EVENT or message_type == JablotronMessage.TYPE_EVENT_LIST:
            # only process an event once
            if self._last_event_data != packet_data[3:21]:
                self._last_event_data = packet_data[3:21]
                LOGGER.debug(f"Last Event: {self._last_event_data}")
                self._process_event(data, packet_data)
        elif message_type == JablotronMessage.TYPE_SETTINGS:
            # service or master code needed to get these
            self._process_settings(data, packet_data)
        elif message_type == JablotronMessage.TYPE_STATE_DETAIL:
            self._process_state_detail(data, packet_data)
        elif message_type == JablotronMessage.TYPE_KEYPRESS:
            # keypress = JablotronMessage.get_keypress_option(data[0]& 0x0f)
            pass
        elif message_type == JablotronMessage.TYPE_BEEP:
            beep = JablotronKeyPress.get_beep_option(data[0] & 0x0F)
            description = beep["desc"] if isinstance(beep, dict) else beep
            LOGGER.info(f"Keypad Beep: {hex(data[0])}, {description}")
            # A4 incorrect?
            # A0 "received"?
            # A1 correct?
            pass
        elif message_type == JablotronMessage.TYPE_KEYPAD_CONTACT:
            LOGGER.debug("Keypad contact opened")
            await self._keypad_contact.opened()
        elif message_type == JablotronMessage.TYPE_PING:
            LOGGER.debug("Ping Message: " + hex(data[0]))

    def __str__(self) -> str:
        s = f"System status={self.system_status},rf={self.rf_level.value}, system mode={self._mode}\n"
        s += f"leds: alarm={self.led_alarm}, a={self.led_a}, b={self.led_b}, c={self.led_c}, power={self.led_power}\n"
        s += f"{self._settings}"
        s += f"Zones:\n"
        for zone in self._zones.values():
            s += f"{zone}\n"
        s += "Active devices:\n"
        for device in self._active_devices.values():
            s += f"{device}\n"
        s += "Devices:\n"
        for device in self.devices:
            s += f"{device}\n"
        s += "Codes:\n"
        for code in self._codes.values():
            if code.enabled:
                s += f"{code}\n"
        return s

    async def send_return_mode_command(self) -> JablotronCommand:
        # if self.system_status in self.STATUS_ELEVATED:
        command = JablotronCommand(
            name="Esc / back",
            code=b"\x8e",
            accepted_prefix=b"\xa1\xff",
            # Carries no access code, so re-sending cannot trip the panel's
            # wrong-code tamper alarm - keep the generous budget. read_settings()
            # relies on this to leave elevated mode again.
            max_retries=10,
        )
        await self._connection.add_command(command)
        return command

    async def queue_settings_command(self) -> JablotronCommand:
        # if self.system_status in self.STATUS_ELEVATED:
        command = JablotronCommand(
            name="Get settings",
            code=b"\x8a",
            accepted_prefix=b"\xa1\xff",
            # Carries no access code either, and the panel acks only about one
            # keypress in six - with the low default this would routinely exhaust
            # its budget unacknowledged.
            max_retries=10,
            complete_prefix=b"\xe6\x04",
            max_records=300,
        )
        await self._connection.add_command(command)
        return command

    async def send_settings_command(self) -> bool:
        return await (await self.queue_settings_command()).wait_for_confirmation()

    async def send_detail_command(self, keypad_holdoff: bool = False) -> None:
        await self._connection.add_command(
            JablotronCommand(
                name="Details",
                code=b"\x8e",
                accepted_prefix=b"\xa4\xff",
                keypad_holdoff=keypad_holdoff,
                # #153: each press shows the next status-list item (answered A0); only the
                # press that ends the list is answered A4. 10 retries = up to 11 presses, so
                # a list of 11 or more items is never finished in one query.
                # Safe to raise here, and only here: unlike the arm/disarm sequences this
                # command carries no access code, so re-sending it cannot trip the panel's
                # wrong-code tamper alarm.
                max_retries=10,
            )
        )

    async def enter_elevated_mode(self, code: str) -> bool:
        # mode service/maintenance depends on pin send after this
        if JablotronState.is_elevated_state(self._last_state):
            # do nothing already on elevated mode
            pass
        elif JablotronState.is_disarmed_state(self._last_state):
            await self.send_keypress_sequence("*0" + code, b"\xa1", b"\xb8\xff")
        elif self._last_state == JablotronState.BYPASS:
            await self.send_return_mode_command()
        elif self._last_state == None:
            LOGGER.warning(f"Trying to enter elevated mode but not reliable status yet")
            return False
        else:
            LOGGER.error(f"Trying to enter elevated mode but state is {self._last_state:x}")
            return False
        return True

    async def return_mode(self) -> None:
        if self._last_state == None:
            await self.send_return_mode_command()
        elif not JablotronState.is_disarmed_state(self._last_state):
            await self.send_return_mode_command()
        else:
            LOGGER.warning(f"Trying to enter normal mode but state is {self.last_state}")

    async def read_settings(self) -> bool:
        if await self.enter_elevated_mode(self._master_code):
            result = await self.send_settings_command()
            # Wait until the panel has acknowledged Esc. The config flow shuts the
            # connection down right after read_settings(); without waiting, the queued
            # Esc was never sent and the panel stayed in master/maintenance mode.
            command = await self.send_return_mode_command()
            try:
                if not await asyncio.wait_for(command.wait_for_confirmation(), timeout=30):
                    LOGGER.warning("Panel did not confirm leaving maintenance mode; press # on the keypad")
            except asyncio.TimeoutError:
                LOGGER.warning("Timed out leaving maintenance mode; press # on the keypad")
            return result
        return False

    async def send_keypress_sequence(
        self,
        key_sequence: str,
        accepted_prefix: Union[bytes, tuple],
        complete_prefix: bytes = None,
        *,
        max_retries: int = 2,
        purpose: str = None,
        from_setup: bool = False,
        abort: Callable[[], bool] = None,
        step_prefix: Union[bytes, tuple] = b"\xa0\xff",
        answer_records: int = 10,
        after_status: bool = False,
    ) -> JablotronCommand:
        if self.setup_active and not from_setup:
            raise JablotronException("The alarm panel is being configured. Try again when it is finished.")

        value = b""

        if JablotronSettings.HIDE_KEY_PRESS:
            name = "*HIDDEN*"
        else:
            name = str

        for i in range(0, len(key_sequence)):
            cmd = key_sequence[i]
            value = value + JablotronKeyPress.get_key_command(cmd)

        if isinstance(accepted_prefix, bytes):
            accepted_prefix = (accepted_prefix,)

        command = JablotronCommand(
            name=f"key sequence {name}",
            code=value,
            accepted_prefix=tuple(prefix + b"\xff" for prefix in accepted_prefix),
            complete_prefix=complete_prefix,
            max_retries=max_retries,
            purpose=purpose,
            abort=abort,
            step_prefix=step_prefix,
            answer_records=answer_records,
            after_status=after_status,
        )
        await self._connection.add_command(command)
        return command

    async def _stop_with_home_assistant(self, _event) -> None:
        try:
            if self.before_stop is not None:
                await self.before_stop()
        finally:
            await self.shutdown()

    async def shutdown(self) -> None:
        self._connection.shutdown()
        self._stop.set()
        if self._unsub_stop_listener is not None:
            self._unsub_stop_listener()
            self._unsub_stop_listener = None
        # Close the port first: a port that is just being opened is closed by reconnect() itself.
        await self._connection.disconnect()
        # The loops only look at _stop between two waits (one of them has no timeout), so end them here.
        tasks, self._tasks = self._tasks, []
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def arm(self, code: str, zone: str = None) -> None:
        if zone is None:
            # the bare code toggles set/unset (#181)
            await self.send_keypress_sequence(code, b"\xa1", purpose=JablotronCommand.PURPOSE_SET)
        else:
            # These can only set, so repeating them is harmless. It may even be needed: with "auto-bypass
            # user approval" on, the panel waits for a '*' while a detector is triggered.
            await self.send_keypress_sequence({"A": "*2", "B": "*3", "C": "*1"}[zone] + code, b"\xa1")

    async def disarm(self, code: str, zone: str = None, *, max_retries: int = 2) -> None:
        # #181: the panel answers unsetting with two beeps (A2), or with three (A3) while it has a fault
        # (e.g. a discharged battery) or an alarm in memory.
        await self.send_keypress_sequence(
            code, (b"\xa2", b"\xa3"), max_retries=max_retries, purpose=JablotronCommand.PURPOSE_UNSET
        )
        if JablotronState.is_alarm_state(self._last_state):
            # confirm alarm
            await self.send_detail_command()

    async def processing_loop(self) -> None:
        previous_record = None
        while not self._stop.is_set():
            await self._connection._messages.wait()
            try:
                while (records := self._connection.get_record()) != []:
                    self._connection._log_detail(f"Received {len(records)} records")
                    for record in records:
                        if record != previous_record:
                            previous_record = record
                            try:
                                await self._process_message(record)
                            except Exception as ex:
                                # Go on with the next record. Only the type is logged: the text of
                                # an exception may contain bus data (codes, key presses).
                                LOGGER.error(
                                    f"Unexpected {type(ex).__name__} processing record; raw payload omitted"
                                )
                            await asyncio.sleep(0)  # sleep on every message processed to not block event loop

                self._connection._messages.clear()  # once all messages are processed, clear flag

            except Exception as ex:
                LOGGER.error(f"Unexpected {type(ex).__name__} in processing loop; raw payload omitted")

    # this is just for console testing
    async def status_loop(self) -> None:
        await asyncio.sleep(60)
        while not self._stop.is_set():
            LOGGER.info(f"{self}")
            await asyncio.sleep(60)
            # self.send_key_press(self._master_code, b'\xa1')


if __name__ == "__main__":

    cu = JA80CentralUnit(
        None,
        {CONFIGURATION_SERIAL_PORT: "/dev/hidraw0", CONFIGURATION_PASSWORD: "1234"},
    )
    loop = asyncio.get_event_loop()
    background_tasks = set()
    background_tasks.add(loop.create_task(cu.processing_loop()))
    background_tasks.add(loop.create_task(cu.status_loop()))
    background_tasks.add(loop.create_task(cu.read_settings()))
    # loop.create_task(cu.status_loop())
    from concurrent.futures import ThreadPoolExecutor

    io_pool_exc = ThreadPoolExecutor(max_workers=1)
    loop.run_in_executor(io_pool_exc, cu._connection.read_send_packet_loop)
    loop.run_forever()

import asyncio
from homeassistant.components.alarm_control_panel import (
    DOMAIN as PLATFORM_ALARM_CONTROL_PANEL,
)
from homeassistant.components.binary_sensor import DOMAIN as PLATFORM_BINARY_SENSOR
from homeassistant.components.sensor import DOMAIN as PLATFORM_SENSOR
from homeassistant.components.button import DOMAIN as PLATFORM_BUTTON
from homeassistant.components.event import DOMAIN as PLATFORM_EVENT
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, config_validation as cv

# from . import hub
from .const import (
    CONFIGURATION_KEYPAD_TEXTS,
    DOMAIN,
    DATA_JABLOTRON,
    DATA_OPTIONS_UPDATE_UNSUBSCRIBER,
    DATA_PANEL_SETUP,
    NAME,
    CABLE_MODEL,
    MANUFACTURER,
    CABLE_MODELS,
)
from .jablotron import JA80CentralUnit

# List of platforms to support. There should be a matching .py file for each,
# eg <cover.py> and <sensor.py>
PLATFORMS = [
    PLATFORM_ALARM_CONTROL_PANEL,
    PLATFORM_BINARY_SENSOR,
    PLATFORM_SENSOR,
    PLATFORM_BUTTON,
    PLATFORM_EVENT,
]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: dict):
    # Ensure our name space for storing objects is a known type. A dict is
    # common/preferred as it allows a separate instance of your class for each
    # instance that has been created in the UI.
    hass.data.setdefault(DOMAIN, {})

    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    from .user_code_api import async_setup_user_codes
    from .frontend import async_setup_frontend, async_setup_panel
    from .programming.api import async_setup_api
    from .programming.session import PanelSetup
    from .programming.warning import ModeWarning

    await async_setup_frontend(hass)
    await async_setup_user_codes(hass)
    async_setup_api(hass)
    # Store an instance of the "connecting" class that does the work of speaking
    # with your actual devices.
    # hass.data[DOMAIN][entry.entry_id] = hub.Hub(hass, entry.data["host"])

    # This creates each HA object for each platform your device requires.
    # It's done by calling the `async_setup_entry` function in each platform module.

    from .credentials import async_prepare_entry, decoded_config, CredentialError
    from .user_codes import DATA_USER_CODES, UserCodeError
    from homeassistant.exceptions import ConfigEntryNotReady

    manager = hass.data[DOMAIN][DATA_USER_CODES]
    try:
        data = await async_prepare_entry(hass, entry, entry.options, manager)
        config = await hass.async_add_executor_job(decoded_config, data, entry.entry_id)
        if data != dict(entry.data):
            hass.config_entries.async_update_entry(entry, data=data)
    except (CredentialError, UserCodeError, OSError):
        raise ConfigEntryNotReady(
            "Could not safely load or migrate codes. Check the encryption key and code storage."
        ) from None
    cu = JA80CentralUnit(hass, config, entry.options)
    warning = ModeWarning(hass, entry.entry_id)
    cu.panel_state_listener = warning.panel_state  # before the first status arrives
    try:
        await cu.initialize()
    except asyncio.TimeoutError:
        # Home Assistant tries again later, e.g. once the cable or the remote serial port is back.
        raise ConfigEntryNotReady(f"No status received from the control panel at {cu.serial_port}") from None

    setup = PanelSetup(cu, on_stuck=warning.show)
    sent_texts = config.get(CONFIGURATION_KEYPAD_TEXTS)
    if sent_texts is not None:
        setup.sent_texts = {int(number): text for number, text in sent_texts.items()}
    cu.before_stop = setup.close

    device_registry = dr.async_get(hass)
    device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, cu.serial_port)},
        name="Cable",
        model=CABLE_MODELS[entry.data[CABLE_MODEL]],
        manufacturer=MANUFACTURER,
    )

    hass.data[DOMAIN][entry.entry_id] = {
        DATA_JABLOTRON: cu,
        DATA_PANEL_SETUP: setup,
        DATA_OPTIONS_UPDATE_UNSUBSCRIBER: entry.add_update_listener(options_update_listener),
    }

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    await async_setup_panel(hass)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry):
    # This is called when an entry/configured device is to be removed. The class
    # needs to unload itself, and remove callbacks. See the classes for further
    # details
    # Without this, setting the entry up again (a reload) fails with "has already been setup".
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        return False
    from .frontend import async_remove_panel

    runtime = hass.data[DOMAIN][entry.entry_id]
    runtime[DATA_OPTIONS_UPDATE_UNSUBSCRIBER]()
    # The connection is still needed to take the panel out of maintenance mode.
    await runtime[DATA_PANEL_SETUP].close()
    await runtime[DATA_JABLOTRON].shutdown()
    hass.data[DOMAIN].pop(entry.entry_id)
    if not any(isinstance(item, dict) and DATA_JABLOTRON in item for item in hass.data[DOMAIN].values()):
        async_remove_panel(hass)
    return True


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    from .programming.warning import ModeWarning

    ModeWarning(hass, entry.entry_id).clear()


async def options_update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
    cu = hass.data[DOMAIN][entry.entry_id][DATA_JABLOTRON]
    cu.update_options(entry.options)

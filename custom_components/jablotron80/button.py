from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.components.button import ButtonEntity
from homeassistant.const import EntityCategory
from homeassistant.util import dt as dt_util
from .jablotron import JA80CentralUnit, JablotronButton
from .jablotronHA import JablotronEntity
from typing import Optional
from .const import DATA_JABLOTRON, DATA_PANEL_SETUP, DOMAIN
from .errors import JablotronException
from .programming.session import PanelSetup, SetupError


import logging

LOGGER = logging.getLogger(__package__)


async def async_setup_entry(hass: HomeAssistant, config_entry: ConfigEntry, async_add_entities) -> None:
    runtime = hass.data[DOMAIN][config_entry.entry_id]
    cu = runtime[DATA_JABLOTRON]  # type: JA80CentralUnit
    async_add_entities(
        [
            JablotronQueryButtonEntity(cu.query, cu),
            JablotronSetClockButtonEntity(cu, runtime[DATA_PANEL_SETUP]),
        ],
        True,
    )


class JablotronQueryButtonEntity(JablotronEntity, ButtonEntity):

    def __init__(self, button: JablotronButton, cu: JA80CentralUnit) -> None:
        super().__init__(cu, button)

    async def async_press(self) -> None:
        """Request detector details even when automatic queries are disabled."""
        await self._cu._send_device_query(manual=True)


class JablotronSetClockButtonEntity(JablotronEntity, ButtonEntity):
    """The only part of the panel's setup that automations can use. It can set nothing but the current time."""

    _attr_name = "Set panel clock"
    _attr_icon = "mdi:clock-check-outline"
    _attr_entity_category = EntityCategory.CONFIG
    # Pressing it takes the panel into maintenance mode, so the user has to decide to have it.
    _attr_entity_registry_enabled_default = False
    _names_object = False

    def __init__(self, cu: JA80CentralUnit, setup: PanelSetup) -> None:
        super().__init__(cu, cu.central_device)
        self._setup = setup

    @property
    def name(self) -> str:
        return self._attr_name

    @property
    def unique_id(self) -> str:
        return f"{DOMAIN}.{self._cu.serial_port}.set_clock"

    @property
    def extra_state_attributes(self) -> None:
        return None

    async def async_added_to_hass(self) -> None:
        """The base class would give this button's name to the control panel."""

    async def async_will_remove_from_hass(self) -> None:
        pass

    async def async_press(self) -> None:
        try:
            applied = await self._setup.set_clock(dt_util.now)
        except SetupError as err:
            raise JablotronException(str(err)) from None
        if applied.problem is not None:
            raise JablotronException(str(applied.problem))
        if applied.results["clock"] != "saved":
            raise JablotronException("The panel did not take over the time.")

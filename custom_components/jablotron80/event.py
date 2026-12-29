from homeassistant.components.event import EventEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import DATA_JABLOTRON, DOMAIN
from .jablotron import JA80CentralUnit, JablotronKeypadContact
from .jablotronHA import JablotronEntity

EVENT_OPENED = "opened"


async def async_setup_entry(hass: HomeAssistant, config_entry: ConfigEntry, async_add_entities) -> None:
    cu = hass.data[DOMAIN][config_entry.entry_id][DATA_JABLOTRON]  # type: JA80CentralUnit
    async_add_entities([JablotronKeypadContactEntity(cu.keypad_contact, cu)])


class JablotronKeypadContactEntity(JablotronEntity, EventEntity):
    """Fires when the contact wired to the IN input of a keypad opens."""

    _attr_event_types = [EVENT_OPENED]
    _attr_icon = "mdi:door-open"
    # Most systems have nothing wired to this input.
    _attr_entity_registry_enabled_default = False

    def __init__(self, contact: JablotronKeypadContact, cu: JA80CentralUnit) -> None:
        super().__init__(cu, contact)
        self._openings = contact.openings

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self._object.remove_callback(self.async_write_ha_state)
        self._object.register_callback(self._contact_updated)

    async def async_will_remove_from_hass(self) -> None:
        self._object.remove_callback(self._contact_updated)

    def _contact_updated(self) -> None:
        # Also called when only the availability changed, which must not look like an opening.
        if self._openings != self._object.openings:
            self._openings = self._object.openings
            self._trigger_event(EVENT_OPENED)
        self.async_write_ha_state()

"""Tell the user when the panel was left in service or maintenance mode."""

from homeassistant.components import persistent_notification
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir

from ..const import DOMAIN
from ..jablotron import JablotronState

TITLE = "Alarm panel is in service or maintenance mode"
MESSAGE = (
    "The alarm does not protect the house in this mode. "
    "Press # on the keypad until the normal display returns."
)


class ModeWarning:

    def __init__(self, hass: HomeAssistant, entry_id: str) -> None:
        self._hass = hass
        self._notification_id = f"{DOMAIN}_mode_{entry_id}"
        self._issue_id = f"panel_in_mode_{entry_id}"
        self._shown = False
        self._started = False

    def show(self) -> None:
        if self._shown:
            return
        self._shown = True
        persistent_notification.async_create(
            self._hass, MESSAGE, title=TITLE, notification_id=self._notification_id
        )
        ir.async_create_issue(
            self._hass,
            DOMAIN,
            self._issue_id,
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key="panel_in_mode",
        )

    def panel_state(self, state: int) -> None:
        """Called with every status of the panel."""
        elevated = bool(JablotronState.is_elevated_state(state))
        if not elevated:
            self.close()
        elif not self._started:
            # Home Assistant may have stopped during a session. Later on, an installer may enter the mode at
            # the keypad, which needs no warning.
            self.show()
        self._started = True

    def close(self) -> None:
        if not self._shown:
            return
        self._shown = False
        persistent_notification.async_dismiss(self._hass, self._notification_id)
        ir.async_delete_issue(self._hass, DOMAIN, self._issue_id)

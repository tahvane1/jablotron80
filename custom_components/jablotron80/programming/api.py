"""WebSocket commands of the setup page. For administrators only; an answer never contains a PIN."""

import logging

import voluptuous as vol

from homeassistant.components import websocket_api

from ..const import CONFIGURATION_SERIAL_PORT, DATA_JABLOTRON, DATA_PANEL_SETUP, DOMAIN
from .session import SetupError
from .view import describe

LOGGER = logging.getLogger(__package__)
_DATA_READY = "setup_api_ready"


def _panels(hass):
    """Loaded entries with their runtime data."""
    data = hass.data.get(DOMAIN, {})
    return {
        entry.entry_id: (entry, data[entry.entry_id])
        for entry in hass.config_entries.async_entries(DOMAIN)
        if isinstance(data.get(entry.entry_id), dict) and DATA_PANEL_SETUP in data[entry.entry_id]
    }


def _titles(panels):
    """Every installation is called the same unless the user renamed it, so tell those apart by the port."""
    titles = [entry.title for entry, _ in panels.values()]
    return [
        {
            "entry_id": entry_id,
            "title": (
                f"{entry.title} ({entry.data[CONFIGURATION_SERIAL_PORT]})"
                if titles.count(entry.title) > 1
                else entry.title
            ),
        }
        for entry_id, (entry, _) in panels.items()
    ]


def _snapshot(runtime):
    snapshot = runtime[DATA_PANEL_SETUP].snapshot
    return None if snapshot is None else describe(runtime[DATA_JABLOTRON], snapshot)


def _not_found(connection, msg):
    connection.send_error(msg["id"], "not_found", "This alarm panel is not loaded.")


@websocket_api.websocket_command(
    {vol.Required("type"): "jablotron80/setup/get", vol.Optional("entry_id"): str}
)
@websocket_api.require_admin
@websocket_api.async_response
async def ws_get(hass, connection, msg):
    panels = _panels(hass)
    entry_id = msg.get("entry_id", next(iter(panels), None))
    if entry_id is not None and entry_id not in panels:
        _not_found(connection, msg)
        return
    runtime = panels[entry_id][1] if entry_id is not None else None
    connection.send_result(
        msg["id"],
        {
            "panels": _titles(panels),
            "entry_id": entry_id,
            "busy": runtime is not None and runtime[DATA_PANEL_SETUP].busy,
            "snapshot": None if runtime is None else _snapshot(runtime),
        },
    )


@websocket_api.websocket_command(
    {vol.Required("type"): "jablotron80/setup/read", vol.Required("entry_id"): str}
)
@websocket_api.require_admin
@websocket_api.async_response
async def ws_read(hass, connection, msg):
    panel = _panels(hass).get(msg["entry_id"])
    if panel is None:
        _not_found(connection, msg)
        return
    runtime = panel[1]
    try:
        await runtime[DATA_PANEL_SETUP].read()
        result = {"snapshot": _snapshot(runtime)}
    except SetupError as err:
        connection.send_error(msg["id"], err.code, str(err))
        return
    except Exception as err:
        # Only the type: the text may contain bus data.
        LOGGER.error(f"Unexpected {type(err).__name__} while reading the panel's settings")
        connection.send_error(msg["id"], "operation_failed", "Reading failed.")
        return
    connection.send_result(msg["id"], result)


def async_setup_api(hass) -> None:
    data = hass.data.setdefault(DOMAIN, {})
    if data.get(_DATA_READY):
        return
    data[_DATA_READY] = True
    websocket_api.async_register_command(hass, ws_get)
    websocket_api.async_register_command(hass, ws_read)

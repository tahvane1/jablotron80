"""WebSocket commands of the setup page. For administrators only; an answer never contains a PIN."""

import logging

import voluptuous as vol

from homeassistant.components import websocket_api
from homeassistant.util import dt as dt_util

from ..const import CONFIGURATION_SERIAL_PORT, DATA_JABLOTRON, DATA_KEEP_PANEL, DATA_PANEL_SETUP, DOMAIN
from .devices import DEVICE_TYPES, changed_config, configured_devices, forget_devices, panel_devices
from .registry import schedule_choices
from .session import ApplyResult, SetupError
from .snapshot import MAX_POSITION, SCHEDULE_SLOTS, ScheduleSlot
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
    if snapshot is None:
        return None
    described = describe(runtime[DATA_JABLOTRON], snapshot)
    described["clock_minutes_off"] = None
    if snapshot.clock is not None:
        local = dt_util.as_local(snapshot.read_at).replace(tzinfo=None)
        described["clock_minutes_off"] = round((snapshot.clock - local).total_seconds() / 60)
    return described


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
    async def read(runtime):
        await runtime[DATA_PANEL_SETUP].read()
        return {"snapshot": _snapshot(runtime)}

    await _run(hass, connection, msg, read)


async def _run(hass, connection, msg, work):
    panel = _panels(hass).get(msg["entry_id"])
    if panel is None:
        _not_found(connection, msg)
        return
    runtime = panel[1]
    try:
        result = await work(runtime)
    except SetupError as err:
        connection.send_error(msg["id"], err.code, str(err))
        return
    except Exception as err:
        # Only the type: the text may contain bus data.
        LOGGER.error(f"Unexpected {type(err).__name__} while using the panel's settings")
        connection.send_error(
            msg["id"], "operation_failed", "This did not work. The log shows the type of the error."
        )
        return
    connection.send_result(msg["id"], result)


def _applied(runtime, applied: ApplyResult):
    return {
        "results": applied.results,
        "problem": None if applied.problem is None else str(applied.problem),
        "snapshot": _snapshot(runtime),
    }


@websocket_api.websocket_command(
    {vol.Required("type"): "jablotron80/setup/set_clock", vol.Required("entry_id"): str}
)
@websocket_api.require_admin
@websocket_api.async_response
async def ws_set_clock(hass, connection, msg):
    async def set_clock(runtime):
        return _applied(runtime, await runtime[DATA_PANEL_SETUP].set_clock(dt_util.now))

    await _run(hass, connection, msg, set_clock)


_number = vol.All(int, vol.Range(min=0))
_SLOT = vol.Schema(
    {
        vol.Required("slot"): vol.All(_number, vol.Range(max=SCHEDULE_SLOTS - 1)),
        vol.Required("action"): _number,
        vol.Required("hour"): vol.All(_number, vol.Range(max=23)),
        vol.Required("minute"): vol.All(_number, vol.Range(max=59)),
    }
)


@websocket_api.websocket_command(
    {
        vol.Required("type"): "jablotron80/setup/set_schedule",
        vol.Required("entry_id"): str,
        vol.Required("read_at"): str,
        vol.Required("slots"): vol.All([_SLOT], vol.Length(min=1, max=SCHEDULE_SLOTS)),
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def ws_set_schedule(hass, connection, msg):
    async def set_schedule(runtime):
        setup = runtime[DATA_PANEL_SETUP]
        choices = schedule_choices(setup.snapshot and setup.snapshot.settings.get("66"))
        if any(item["action"] not in choices for item in msg["slots"]):
            raise SetupError("not_offered")
        slots = {
            item["slot"]: ScheduleSlot(item["action"], item["hour"], item["minute"]) for item in msg["slots"]
        }
        return _applied(runtime, await setup.set_schedule(slots, msg["read_at"]))

    await _run(hass, connection, msg, set_schedule)


_DEVICE = vol.Schema(
    {
        vol.Required("id"): vol.All(int, vol.Range(min=1, max=MAX_POSITION)),
        vol.Required("name"): vol.All(str, vol.Strip, vol.Length(min=1, max=100)),
        vol.Required("type"): vol.In(list(DEVICE_TYPES)),
    }
)


@websocket_api.websocket_command(
    {
        vol.Required("type"): "jablotron80/setup/set_devices",
        vol.Required("entry_id"): str,
        vol.Required("read_at"): str,
        vol.Required("devices"): vol.All([_DEVICE], vol.Length(max=MAX_POSITION)),
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def ws_set_devices(hass, connection, msg):
    """Choose which devices exist in Home Assistant. Nothing is sent to the panel."""

    async def set_devices(runtime):
        setup, cu, entry_id = runtime[DATA_PANEL_SETUP], runtime[DATA_JABLOTRON], msg["entry_id"]
        snapshot = setup.snapshot
        if setup.busy:
            raise SetupError("busy")
        if snapshot is None or snapshot.read_at.isoformat() != msg["read_at"]:
            raise SetupError("outdated")
        chosen = {item["id"]: {"name": item["name"], "type": item["type"]} for item in msg["devices"]}
        entry = hass.config_entries.async_get_entry(entry_id)
        before = configured_devices(entry.data)
        if set(chosen) - set(before) - {device.id for device in panel_devices(cu, snapshot)}:
            raise SetupError("no_such_device")
        hass.config_entries.async_update_entry(entry, data=changed_config(cu, snapshot, entry.data, chosen))
        data = hass.data[DOMAIN]
        data[DATA_KEEP_PANEL] = True  # or the page would close while somebody looks at it
        try:
            loaded = await hass.config_entries.async_reload(entry_id)
        finally:
            data.pop(DATA_KEEP_PANEL)
        forget_devices(hass, entry_id, set(before) - set(chosen))
        if not loaded or not isinstance(data.get(entry_id), dict):
            raise SetupError("reload_failed")
        # It is a new object since the reload, and the panel itself was not changed.
        data[entry_id][DATA_PANEL_SETUP].snapshot = snapshot
        return _applied(data[entry_id], ApplyResult({"devices": "saved"}))

    await _run(hass, connection, msg, set_devices)


def async_setup_api(hass) -> None:
    data = hass.data.setdefault(DOMAIN, {})
    if data.get(_DATA_READY):
        return
    data[_DATA_READY] = True
    websocket_api.async_register_command(hass, ws_get)
    websocket_api.async_register_command(hass, ws_read)
    websocket_api.async_register_command(hass, ws_set_clock)
    websocket_api.async_register_command(hass, ws_set_schedule)
    websocket_api.async_register_command(hass, ws_set_devices)

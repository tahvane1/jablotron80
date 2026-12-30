"""WebSocket commands of the setup page. For administrators only; an answer never contains a PIN."""

import logging
import re

import voluptuous as vol

from homeassistant.components import websocket_api
from homeassistant.components.http import HomeAssistantView
from homeassistant.util import dt as dt_util

from ..const import (
    CONFIGURATION_KEYPAD_TEXTS,
    CONFIGURATION_SERIAL_PORT,
    DATA_JABLOTRON,
    DATA_KEEP_PANEL,
    DATA_PANEL_SETUP,
    DEVICES,
    DOMAIN,
)
from ..credentials import CredentialError
from .changes import Change, ChangeNotPossible, enrol_change, reaction_change, setting_change
from .devices import (
    changed_config,
    configured_codes,
    configured_devices,
    default_code_name,
    forget_codes,
    forget_devices,
    forget_sections,
    given_names,
    panel_devices,
    refreshed_config,
    store_config,
)
from .registry import SETTINGS, SPLIT, schedule_choices
from .session import REMOVE_CODE, ApplyResult, Mode, SetupError
from .snapshot import MAX_POSITION, SCHEDULE_SLOTS, ScheduleSlot
from .texts import MAX_LENGTH, OTHER_TEXTS
from .view import describe, split_effects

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


def _snapshot(hass, runtime, entry_id: str):
    snapshot = runtime[DATA_PANEL_SETUP].snapshot
    if snapshot is None:
        return None
    described = describe(runtime[DATA_JABLOTRON], snapshot)
    for kind, names in given_names(hass, entry_id, runtime[DATA_JABLOTRON]).items():
        for item in described[kind]:
            item["name"] = names.get(item["id"], item["name"])
    described["split_effects"] = split_effects(described, snapshot)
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
            "snapshot": None if runtime is None else _snapshot(hass, runtime, entry_id),
            "texts": None if runtime is None else _texts(runtime),
        },
    )


@websocket_api.websocket_command(
    {vol.Required("type"): "jablotron80/setup/read", vol.Required("entry_id"): str}
)
@websocket_api.require_admin
@websocket_api.async_response
async def ws_read(hass, connection, msg):
    async def read(runtime):
        await runtime[DATA_PANEL_SETUP].read(with_texts=True)
        await _remember(hass, runtime, msg["entry_id"])
        runtime = await _follow_split(hass, runtime, msg["entry_id"])
        return {"snapshot": _snapshot(hass, runtime, msg["entry_id"]), "texts": _texts(runtime)}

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


async def _remember(hass, runtime, entry_id: str) -> None:
    """Store what was read, so that it is still known after a restart."""
    cu, snapshot = runtime[DATA_JABLOTRON], runtime[DATA_PANEL_SETUP].snapshot
    sent_texts = runtime[DATA_PANEL_SETUP].sent_texts
    entry = hass.config_entries.async_get_entry(entry_id)
    if snapshot is not None and entry is not None:
        try:
            await store_config(
                hass, entry, lambda data: _with_sent_texts(refreshed_config(cu, snapshot, data), sent_texts)
            )
        except (CredentialError, OSError):
            LOGGER.warning("Could not store the panel's settings; check the encryption key")


def _with_sent_texts(config, sent_texts):
    config.pop(CONFIGURATION_KEYPAD_TEXTS, None)
    if sent_texts is not None:
        config[CONFIGURATION_KEYPAD_TEXTS] = {str(number): text for number, text in sent_texts.items()}
    return config


async def _applied(hass, runtime, entry_id: str, applied: ApplyResult):
    await _remember(hass, runtime, entry_id)
    split = f"setting:{SPLIT}" in applied.results
    try:
        new = await _follow_split(hass, runtime, entry_id)
        if split and new is not runtime:
            applied.results["choice"] = "saved"
        runtime = new
    except Exception as err:
        # Whatever happened here, the answer must tell what became of the changes in the panel.
        LOGGER.warning(f"The alarm entities do not match the system split yet ({type(err).__name__})")
        if split:
            applied.results["choice"] = "not_saved"
        applied.problem = applied.problem or SetupError("reload_failed")
    return _answer(hass, runtime, entry_id, applied)


async def _follow_split(hass, runtime, entry_id: str):
    """The alarm entities depend on the system split. If it changed, here or at a keypad, start again."""
    cu, setup = runtime[DATA_JABLOTRON], runtime[DATA_PANEL_SETUP]
    if cu.mode == setup.loaded_mode or hass.config_entries.async_get_entry(entry_id) is None:
        return runtime
    runtime = await _store_choice(hass, runtime, entry_id)
    forget_sections(hass, runtime[DATA_JABLOTRON])
    return runtime


def _answer(hass, runtime, entry_id: str, applied: ApplyResult):
    return {
        "results": applied.results,
        "problem": None if applied.problem is None else str(applied.problem),
        "snapshot": _snapshot(hass, runtime, entry_id),
    }


@websocket_api.websocket_command(
    {vol.Required("type"): "jablotron80/setup/set_clock", vol.Required("entry_id"): str}
)
@websocket_api.require_admin
@websocket_api.async_response
async def ws_set_clock(hass, connection, msg):
    async def set_clock(runtime):
        applied = await runtime[DATA_PANEL_SETUP].set_clock(dt_util.now)
        return await _applied(hass, runtime, msg["entry_id"], applied)

    await _run(hass, connection, msg, set_clock)


@websocket_api.websocket_command(
    {vol.Required("type"): "jablotron80/setup/read_texts", vol.Required("entry_id"): str}
)
@websocket_api.require_admin
@websocket_api.async_response
async def ws_read_texts(hass, connection, msg):
    async def read_texts(runtime):
        try:
            await runtime[DATA_PANEL_SETUP].read_texts()
        finally:
            await _remember(hass, runtime, msg["entry_id"])
        return {"texts": _texts(runtime)}

    await _run(hass, connection, msg, read_texts)


_TEXT = vol.Schema(
    {
        vol.Required("id"): vol.All(int, vol.Range(min=0, max=799)),
        vol.Required("text"): vol.All(str, vol.Length(max=200)),
    }
)


@websocket_api.websocket_command(
    {
        vol.Required("type"): "jablotron80/setup/set_texts",
        vol.Required("entry_id"): str,
        vol.Required("read_at"): str,
        vol.Required("texts"): vol.All([_TEXT], vol.Length(min=1, max=800)),
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def ws_set_texts(hass, connection, msg):
    async def set_texts(runtime):
        new = {item["id"]: item["text"] for item in msg["texts"]}
        applied = await runtime[DATA_PANEL_SETUP].write_texts(new, msg["read_at"])
        return {**await _applied(hass, runtime, msg["entry_id"], applied), "texts": _texts(runtime)}

    await _run(hass, connection, msg, set_texts)


def _texts(runtime):
    texts = runtime[DATA_PANEL_SETUP].texts
    return texts and {
        "read_at": texts.read_at.isoformat(),
        "max_length": MAX_LENGTH,
        "blind": texts.blind,
        "texts": [
            {"id": number, "text": text, "about": OTHER_TEXTS.get(number)}
            for number, text in sorted(texts.texts.items())
        ],
        "unrecognised": texts.unrecognised,
        "missing": texts.missing,
    }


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
        applied = await setup.set_schedule(slots, msg["read_at"])
        return await _applied(hass, runtime, msg["entry_id"], applied)

    await _run(hass, connection, msg, set_schedule)


_POSITION = vol.All(int, vol.Range(min=1, max=MAX_POSITION))
_CHANGE = vol.Any(
    {
        vol.Required("kind"): "setting",
        vol.Required("id"): vol.In(list(SETTINGS)),
        vol.Required("value"): _number,
    },
    {
        vol.Required("kind"): vol.In(["device", "code"]),
        vol.Required("id"): _POSITION,
        vol.Required("reaction"): _number,
        vol.Required("section"): _number,
    },
    {vol.Required("kind"): "enrol", vol.Required("id"): _POSITION, vol.Required("production_code"): str},
)


def _change(base, item) -> Change:
    if item["kind"] == "setting":
        return setting_change(base, item["id"], item["value"])
    if item["kind"] == "enrol":
        return enrol_change(base, item["id"], item["production_code"])
    return reaction_change(item["kind"], item["id"], item["reaction"], item["section"])


@websocket_api.websocket_command(
    {
        vol.Required("type"): "jablotron80/setup/change",
        vol.Required("entry_id"): str,
        vol.Required("read_at"): str,
        vol.Required("changes"): vol.All([_CHANGE], vol.Length(min=1, max=100)),
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def ws_change(hass, connection, msg):
    """Change settings, reactions, sections or wireless devices, in service mode."""

    async def change(runtime):
        setup = runtime[DATA_PANEL_SETUP]
        if setup.snapshot is None:
            raise SetupError("outdated")
        if len(msg["changes"]) > 1 and any(item["id"] == SPLIT for item in msg["changes"]):
            raise SetupError("split_alone")
        try:
            changes = {
                f"{item['kind']}:{item['id']}": _change(setup.snapshot, item) for item in msg["changes"]
            }
        except ChangeNotPossible:
            raise SetupError("not_possible") from None
        applied = await setup.change(changes, msg["read_at"], Mode.SERVICE)
        return await _applied(hass, runtime, msg["entry_id"], applied)

    await _run(hass, connection, msg, change)


_NAME = vol.All(str, vol.Strip, vol.Length(min=1, max=100))
_DEVICE = vol.Schema(
    {
        vol.Required("id"): _POSITION,
        vol.Required("name"): _NAME,
        vol.Required("type"): vol.In(list(DEVICES)),  # older versions stored "empty" ones too
    }
)
_CODE = vol.Schema({vol.Required("id"): _POSITION, vol.Required("name"): _NAME})


async def _store_choice(hass, runtime, entry_id: str, devices=None, codes=None):
    """Store which devices and codes Home Assistant has, and start the integration again. Returns its new data."""
    setup, cu = runtime[DATA_PANEL_SETUP], runtime[DATA_JABLOTRON]
    snapshot = setup.snapshot
    old_devices, old_codes = set(configured_devices(cu._config)), set(configured_codes(cu._config))
    entry = hass.config_entries.async_get_entry(entry_id)
    await store_config(hass, entry, lambda data: changed_config(cu, snapshot, data, devices, codes))
    data = hass.data[DOMAIN]
    data[DATA_KEEP_PANEL] = True  # or the page would close while somebody looks at it
    try:
        loaded = await hass.config_entries.async_reload(entry_id)
    finally:
        data.pop(DATA_KEEP_PANEL)
    if devices is not None:
        forget_devices(hass, entry_id, old_devices - set(devices))
    if codes is not None:
        forget_codes(hass, cu, {n for n in old_codes if 1 <= n <= MAX_POSITION} - set(codes))
    if not loaded or not isinstance(data.get(entry_id), dict):
        raise SetupError("reload_failed")
    # It is a new object since the reload, and the panel itself was not changed.
    new = data[entry_id][DATA_PANEL_SETUP]
    new.snapshot, new.texts, new.sent_texts = snapshot, setup.texts, setup.sent_texts
    return data[entry_id]


def _chosen(items):
    if items is None:
        return None
    return {item["id"]: {key: value for key, value in item.items() if key != "id"} for item in items}


@websocket_api.websocket_command(
    {
        vol.Required("type"): "jablotron80/setup/choose",
        vol.Required("entry_id"): str,
        vol.Required("read_at"): str,
        vol.Optional("devices"): vol.All([_DEVICE], vol.Length(max=MAX_POSITION)),
        vol.Optional("codes"): vol.All([_CODE], vol.Length(max=MAX_POSITION)),
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def ws_choose(hass, connection, msg):
    """Choose which devices and codes exist in Home Assistant. Nothing is sent to the panel."""

    async def choose(runtime):
        setup, cu, entry_id = runtime[DATA_PANEL_SETUP], runtime[DATA_JABLOTRON], msg["entry_id"]
        snapshot = setup.snapshot
        if setup.busy:
            raise SetupError("busy")
        if snapshot is None or snapshot.read_at.isoformat() != msg["read_at"]:
            raise SetupError("outdated")
        devices, codes = _chosen(msg.get("devices")), _chosen(msg.get("codes"))
        old_devices, old_codes = set(configured_devices(cu._config)), set(configured_codes(cu._config))
        known_devices = old_devices | {device.id for device in panel_devices(cu, snapshot)}
        known_codes = old_codes | {n for n, item in snapshot.codes.items() if item.has_code or item.has_card}
        if set(devices or ()) - known_devices or set(codes or ()) - known_codes:
            raise SetupError("no_such_device")
        runtime = await _store_choice(hass, runtime, entry_id, devices, codes)
        return _answer(hass, runtime, entry_id, ApplyResult({"choice": "saved"}))

    await _run(hass, connection, msg, choose)


class PanelCodeView(HomeAssistantView):
    """Set or remove a user's code in the panel. By POST, because WebSocket messages can end up in debug logs."""

    url = "/api/jablotron80/panel_code"
    name = "api:jablotron80:panel_code"
    requires_auth = True

    def __init__(self, hass) -> None:
        self._hass = hass

    async def post(self, request):
        if not request["hass_user"].is_admin:
            return self.json({"code": "unauthorized", "message": "Only for administrators."}, status_code=403)
        try:
            data = await request.json()
            result = await self._set(data)
        except SetupError as err:
            return self.json({"code": err.code, "message": str(err)}, status_code=400)
        except Exception as err:
            # Never format an exception that may contain the request.
            LOGGER.error(f"Unexpected {type(err).__name__} while changing a user code")
            return self.json({"code": "operation_failed", "message": "This did not work."}, status_code=500)
        return self.json(result)

    async def _set(self, data):
        """``code`` None removes the code and the card of the position."""
        if not isinstance(data, dict) or set(data) != {"entry_id", "id", "code", "read_at"}:
            raise SetupError("not_possible")
        entry_id, position, code = data["entry_id"], data["id"], data["code"]
        panel = _panels(self._hass).get(entry_id)
        if panel is None:
            raise SetupError("panel_unavailable")
        if type(position) is not int or not 1 <= position <= MAX_POSITION:
            raise SetupError("not_possible")
        runtime = panel[1]
        setup = runtime[DATA_PANEL_SETUP]
        if setup.snapshot is None:
            raise SetupError("outdated")  # the codes in use are known only after a reading
        if code is None:
            code = REMOVE_CODE
        elif not isinstance(code, str) or not re.fullmatch("[0-9]{4}", code) or code == REMOVE_CODE:
            raise SetupError("invalid_code")
        applied = await setup.set_user_code(position, code, data["read_at"])
        await _remember(self._hass, runtime, entry_id)
        if code == REMOVE_CODE and applied.results == {"code": "saved"}:
            runtime = await self._forget(runtime, entry_id, position, applied)
        return _answer(self._hass, runtime, entry_id, applied)

    async def _forget(self, runtime, entry_id: str, position: int, applied: ApplyResult):
        """The panel has removed the code, so Home Assistant does not need it any more either."""
        codes = {
            n: {"name": item.get("name") or default_code_name(n)}
            for n, item in configured_codes(runtime[DATA_JABLOTRON]._config).items()
            if 1 <= n <= MAX_POSITION
        }
        if position not in codes:
            return runtime
        del codes[position]
        applied.results["choice"] = "not_saved"
        try:
            if runtime[DATA_PANEL_SETUP].busy:
                raise SetupError("busy")
            runtime = await _store_choice(self._hass, runtime, entry_id, codes=codes)
            applied.results["choice"] = "saved"
        except Exception as err:
            # Whatever happened here, the answer must tell that the panel was changed.
            LOGGER.warning(f"A removed code could not be taken out of Home Assistant ({type(err).__name__})")
            stored = isinstance(err, SetupError) and err.code == "reload_failed"
            if stored:
                applied.results["choice"] = "saved"
            applied.problem = applied.problem or (err if stored else SetupError("still_in_ha"))
        return runtime


def async_setup_api(hass) -> None:
    data = hass.data.setdefault(DOMAIN, {})
    if data.get(_DATA_READY):
        return
    data[_DATA_READY] = True
    websocket_api.async_register_command(hass, ws_get)
    websocket_api.async_register_command(hass, ws_read)
    websocket_api.async_register_command(hass, ws_set_clock)
    websocket_api.async_register_command(hass, ws_set_schedule)
    websocket_api.async_register_command(hass, ws_change)
    websocket_api.async_register_command(hass, ws_choose)
    websocket_api.async_register_command(hass, ws_read_texts)
    websocket_api.async_register_command(hass, ws_set_texts)
    hass.http.register_view(PanelCodeView(hass))

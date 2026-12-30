"""The administrator's WebSocket commands of the setup page, its registration, and the wiring in the entry."""

import asyncio
import importlib
import json
from pathlib import Path
import logging
import sys
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import voluptuous as vol

import custom_components.jablotron80 as integration
from custom_components.jablotron80.const import (
    DATA_JABLOTRON,
    DATA_OPTIONS_UPDATE_UNSUBSCRIBER,
    DATA_PANEL_SETUP,
    DOMAIN,
)
from custom_components.jablotron80.jablotronHA import JablotronEntity
from custom_components.jablotron80.programming.registry import SETTINGS
import custom_components.jablotron80.programming.session as session
from custom_components.jablotron80.programming.session import PanelSetup, SetupError
from custom_components.jablotron80.programming.view import describe
from setup_panel_sim import DEFAULT_DUMP, DISARMED, MAINTENANCE, SimulatedPanel, build_unit, rec, running_unit
from test_setup_snapshot import fed


@pytest.fixture(autouse=True)
def short_waits(monkeypatch):
    monkeypatch.setattr(session, "QUIET_TIME", 0.05)
    monkeypatch.setattr(session, "CODE_PAUSE", 0.05)


@pytest.fixture
def api(monkeypatch):
    ws = ModuleType("homeassistant.components.websocket_api")

    def websocket_command(schema):
        def wrap(function):
            function.schema = vol.Schema({vol.Required("id"): int, **schema})
            return function

        return wrap

    def require_admin(function):
        function.admin = True
        return function

    ws.websocket_command, ws.require_admin = websocket_command, require_admin
    ws.async_response = lambda function: function
    ws.registered = []
    ws.async_register_command = lambda hass, function: ws.registered.append(function)
    monkeypatch.setitem(sys.modules, ws.__name__, ws)
    http = ModuleType("homeassistant.components.http")
    http.StaticPathConfig = lambda *args: args
    http.HomeAssistantView = type("HomeAssistantView", (), {"json": lambda self, data, status_code=200: (status_code, data)})
    monkeypatch.setitem(sys.modules, http.__name__, http)
    monkeypatch.setattr(sys.modules["homeassistant.components"], "websocket_api", ws, raising=False)
    name = "custom_components.jablotron80.programming.api"
    monkeypatch.delitem(sys.modules, name, raising=False)
    module = importlib.import_module(name)
    module.stub = ws
    # the registries of Home Assistant do not exist here
    monkeypatch.setattr(module, "given_names", lambda *args: {"devices": {}, "codes": {}})
    return module


class Connection:
    def __init__(self):
        self.result = self.error = None

    def send_result(self, id_, result):
        json.dumps(result)
        self.result = result

    def send_error(self, id_, code, message):
        self.error = (code, message)


def _hass(**setups):
    views = []
    entries = [
        SimpleNamespace(entry_id=entry_id, title=f"Title {entry_id}", data={"serial_port": f"/dev/{entry_id}"})
        for entry_id in setups
    ]
    return SimpleNamespace(
        data={DOMAIN: {"user_codes": object(), **{k: v for k, v in setups.items() if v is not None}}},
        config_entries=SimpleNamespace(
            async_entries=lambda domain: entries if domain == DOMAIN else [], async_get_entry=lambda entry_id: None
        ),
        http=SimpleNamespace(register_view=lambda view: views.append(view)),
        views=views,
    )


def _call(function, hass, **message):
    connection = Connection()
    message = function.schema({"id": 1, **message})
    asyncio.run(function(hass, connection, message))
    return connection


def _runtime(read=None, snapshot=None, busy=False):
    setup = SimpleNamespace(read=read, snapshot=snapshot, busy=busy, texts=None, sent_texts=None)
    return {DATA_JABLOTRON: build_unit(), DATA_PANEL_SETUP: setup}


def test_both_commands_require_admin_and_are_registered_once(api):
    hass = _hass()
    api.async_setup_api(hass)
    api.async_setup_api(hass)
    assert api.stub.registered == [api.ws_get, api.ws_read, api.ws_set_clock, api.ws_set_schedule, api.ws_change, api.ws_choose, api.ws_read_texts, api.ws_set_texts]
    assert all(function.admin for function in api.stub.registered)


def test_get_before_the_first_read_has_no_snapshot(api):
    answer = _call(api.ws_get, _hass(a=_runtime(), b=_runtime(busy=True)), type="jablotron80/setup/get").result
    assert answer == {
        "panels": [{"entry_id": "a", "title": "Title a"}, {"entry_id": "b", "title": "Title b"}],
        "entry_id": "a",
        "busy": False,
        "snapshot": None,
        "texts": None,
    }
    second = _call(api.ws_get, _hass(a=_runtime(), b=_runtime(busy=True)), type="jablotron80/setup/get", entry_id="b")
    assert second.result["entry_id"] == "b" and second.result["busy"] is True


def test_installations_with_the_same_name_show_their_serial_port(api):
    hass = _hass(a=_runtime(), b=_runtime(), c=_runtime())
    entries = hass.config_entries.async_entries(DOMAIN)
    entries[0].title = entries[1].title = "Jablotron 80"
    panels = _call(api.ws_get, hass, type="jablotron80/setup/get").result["panels"]
    assert [panel["title"] for panel in panels] == ["Jablotron 80 (/dev/a)", "Jablotron 80 (/dev/b)", "Title c"]


def test_get_without_a_loaded_panel(api):
    answer = _call(api.ws_get, _hass(a=None), type="jablotron80/setup/get").result
    assert answer == {"panels": [], "entry_id": None, "busy": False, "snapshot": None, "texts": None}


def test_read_returns_described_values_without_pins(api):
    async def scenario():
        panel = SimulatedPanel()
        async with running_unit(panel) as unit:
            hass = _hass(a={DATA_JABLOTRON: unit, DATA_PANEL_SETUP: PanelSetup(unit, lambda: None)})
            connection = Connection()
            await api.ws_read(hass, connection, {"id": 1, "type": "jablotron80/setup/read", "entry_id": "a"})
            await api.ws_get(hass, second := Connection(), {"id": 2, "type": "jablotron80/setup/get"})
            return connection.result, second.result

    read, get = asyncio.run(scenario())
    snapshot = read["snapshot"]
    assert get["snapshot"] == snapshot
    assert snapshot["settings"][0] == {
        "record": "20",
        "group": "Delays and alarm",
        "name": "Exit delay",
        "about": "Time to leave after arming, before delayed detectors can cause an alarm.",
        "value": 3,
        "text": "30 s",
        "note": None,
        "value_about": None,
        "choices": [
            {"value": n, "text": f"{n * 10} s", "about": None, "warning": None} for n in range(1, 10)
        ],
    }
    assert snapshot["wired_inputs"] == 4
    assert snapshot["schedule"][2] == {"slot": 2, "value": 1, "action": "Arm all", "time": "22:30"}
    assert len(snapshot["schedule"]) == 10 and snapshot["schedule"][0]["value"] == 0
    assert [item["value"] for item in snapshot["schedule_choices"]] == [0, 1, 2]
    assert snapshot["clock"] == "2020-11-14T20:10" and snapshot["clock_minutes_off"] < -1000000
    assert [device["id"] for device in snapshot["devices"]] == [1, 2, 3, 4, 5]
    assert snapshot["devices"][4]["serial"] == "04743821" and snapshot["devices"][4]["model"] == "JA-81F"
    (code,) = snapshot["codes"]
    assert (code["id"], code["has_code"], code["has_card"], code["reaction"]) == (7, True, False, "Natural")
    assert not [pin for pin in ("4321", "1234", "8080") if pin in json.dumps(read)]


def test_not_received_is_null_and_unknown_keeps_its_number():
    empty_address = rec(0xE6, 6, 0, 0, 1, 15, 15, 0, 0, 0, 0)
    described = describe(build_unit(), fed(rec(0xE6, 3, 0, 7), empty_address, rec(0xE6, 6, 1, 0, 1, 0x0B, 7)))
    values = {item["record"]: (item["value"], item["text"]) for item in described["settings"]}
    assert list(values) == list(SETTINGS)
    assert values["30"] == (7, None) and values["20"] == (None, None)
    assert described["wired_inputs"] is None and described["read_at"] is None
    assert described["devices"][0]["reaction"] == "Unknown (11)" and described["devices"][0]["section"] == "Unknown (7)"


def test_arming_without_a_code_explains_the_option_it_overrides():
    unit = build_unit()

    def note(value):
        described = describe(unit, fed(rec(0xE6, 3, 0, value)))
        assert not any(item["note"] for item in described["settings"] if item["record"] != "30")
        return next(item["note"] for item in described["settings"] if item["record"] == "30")

    for options in (None, {}, {"require_code_to_arm": True}):
        unit._options = options
        assert "Require code to arm" in note(1)
        assert note(0) == "Home Assistant asks for a code too."
        assert note(7) is None
    unit._options = {"require_code_to_arm": False}
    assert note(1) is None
    assert "enters the stored master code" in note(0)


def test_code_options_say_that_they_are_only_for_home_assistant():
    base = Path("custom_components/jablotron80")
    for file in (base / "strings.json", *sorted((base / "translations").glob("*.json"))):
        about = json.loads(file.read_text(encoding="utf-8"))["options"]["step"]["init"]["data_description"]
        for option in ("require_code_to_arm", "require_code_to_disarm"):
            assert "Home Assistant" in about[option].split(".")[0].split(";")[0], (file.name, option)


def test_only_the_control_panel_device_opens_the_page():
    unit = build_unit()
    panel = JablotronEntity(unit, unit.central_device).device_info
    assert panel["configuration_url"] == "homeassistant://jablotron80-setup"
    assert "configuration_url" not in JablotronEntity(unit, unit.get_device(5)).device_info


def _without(*prefixes):
    return fed(*(record for record in DEFAULT_DUMP if not record.startswith(prefixes)))


def test_lost_records_are_reported_instead_of_looking_empty():
    complete = describe(build_unit(), fed(*DEFAULT_DUMP))
    assert complete["missing"] == {"schedule": [], "devices": [], "codes": []}
    lost = describe(
        build_unit(),
        _without(
            bytes([0xE6, 6, 0, 0, 5]),
            bytes([0xE6, 6, 0, 0, 2]),
            bytes([0xE6, 6, 3, 0, 7]),
            bytes([0xE6, 6, 4, 2]),
        ),
    )
    assert lost["missing"] == {"schedule": [2], "devices": [2, 5], "codes": [7]}
    assert [item["id"] for item in lost["devices"]] == [1, 3, 4], "nobody knows whether 2 is wired"
    assert lost["codes"] == [] and 2 not in [item["slot"] for item in lost["schedule"]]


def test_wireless_device_at_a_wired_address_is_not_called_wired():
    unit = build_unit()
    unit.get_device(2).model = "wired"
    described = describe(unit, fed(rec(0xE6, 6, 0, 0, 2, 4, 8, 6, 2, 8, 0xD), rec(0xE6, 6, 0, 0, 1, 15, 15, 0, 0, 0, 0)))
    assert [(item["id"], item["model"]) for item in described["devices"]] == [(1, "wired"), (2, "JA-81F")]


def test_describe_creates_no_devices_or_codes():
    unit = build_unit()
    before = (dict(unit._devices), dict(unit._codes))
    describe(unit, fed(*DEFAULT_DUMP))
    assert (dict(unit._devices), dict(unit._codes)) == before


def test_setup_error_reaches_the_page_with_its_code(api):
    hass = _hass(a=_runtime(read=AsyncMock(side_effect=SetupError("not_disarmed"))))
    error = _call(api.ws_read, hass, type="jablotron80/setup/read", entry_id="a").error
    assert error[0] == "not_disarmed" and "Disarm" in error[1]


def test_unexpected_error_is_not_shown_or_logged_in_full(api, caplog):
    caplog.set_level(logging.DEBUG)
    hass = _hass(a=_runtime(read=AsyncMock(side_effect=RuntimeError("keys *01234"))))
    error = _call(api.ws_read, hass, type="jablotron80/setup/read", entry_id="a").error
    assert error[0] == "operation_failed"
    assert "1234" not in caplog.text and "RuntimeError" in caplog.text


@pytest.mark.parametrize(
    "split, action, text", [(0, 5, "Disarm all"), (1, 4, "Arm A and B"), (2, 4, "Arm B"), (2, 5, "Disarm A")]
)
def test_schedule_action_depends_on_the_system_split(split, action, text):
    described = describe(build_unit(), fed(rec(0xE6, 6, 6, split), rec(0xE6, 6, 4, 0, action, 2, 2, 3, 0)))
    assert described["schedule"][0]["action"] == text


def test_no_actions_are_offered_while_the_split_is_unknown():
    assert describe(build_unit(), fed(rec(0xE6, 6, 4, 0, 1, 2, 2, 3, 0)))["schedule_choices"] == []


def test_set_clock_and_schedule_over_the_api(api):
    async def scenario():
        panel = SimulatedPanel()
        async with running_unit(panel) as unit:
            hass = _hass(a={DATA_JABLOTRON: unit, DATA_PANEL_SETUP: PanelSetup(unit, lambda: None)})

            async def call(function, **message):
                await function(hass, connection := Connection(), {"id": 1, "entry_id": "a", **message})
                return connection

            clock = (await call(api.ws_set_clock)).result
            assert clock["results"] == {"clock": "saved"} and clock["problem"] is None
            assert abs(clock["snapshot"]["clock_minutes_off"]) <= 1
            slot = {"slot": 4, "action": 2, "hour": 6, "minute": 5}
            stale = await call(api.ws_set_schedule, read_at="2020-01-01T00:00:00+00:00", slots=[slot])
            assert stale.error[0] == "outdated"
            read_at = clock["snapshot"]["read_at"]
            wrong = await call(api.ws_set_schedule, read_at=read_at, slots=[{**slot, "action": 3}])
            assert wrong.error[0] == "not_offered", "the simulated system is not split"
            done = (await call(api.ws_set_schedule, read_at=read_at, slots=[slot])).result
            assert done["results"] == {"4": "saved"}
            assert done["snapshot"]["schedule"][4]["time"] == "06:05"
            assert [keys[0] for keys in panel.programmed] == ["4", "6"] and panel.programmed[1] == "64420605"

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "change", [{"slot": 10}, {"slot": -1}, {"action": -1}, {"hour": 24}, {"minute": 60}, {"minute": "5"}, {"x": 1}]
)
def test_impossible_slots_are_rejected_before_anything_is_sent(api, change):
    slot = {"slot": 4, "action": 2, "hour": 6, "minute": 5, **change}
    message = {"id": 1, "type": "jablotron80/setup/set_schedule", "entry_id": "a", "read_at": "x"}
    with pytest.raises(vol.Invalid):
        api.ws_set_schedule.schema({**message, "slots": [slot]})
    with pytest.raises(vol.Invalid):
        api.ws_set_schedule.schema({**message, "slots": []})


def test_unknown_entry(api):
    for function, name in ((api.ws_read, "read"), (api.ws_get, "get")):
        for entry_id in ("other", "user_codes"):
            call = _call(function, _hass(a=_runtime()), type=f"jablotron80/setup/{name}", entry_id=entry_id)
            assert call.error[0] == "not_found" and call.result is None


@pytest.fixture
def frontend(monkeypatch):
    http = ModuleType("homeassistant.components.http")
    http.StaticPathConfig = lambda *args: args
    custom = ModuleType("homeassistant.components.panel_custom")
    custom.async_register_panel = AsyncMock()
    ui = ModuleType("homeassistant.components.frontend")
    ui.removed = []
    ui.async_remove_panel = lambda hass, path: ui.removed.append(path)
    loader = ModuleType("homeassistant.loader")
    loader.async_get_integration = AsyncMock(return_value=SimpleNamespace(version="1.2"))
    for module in (http, custom, ui, loader):
        monkeypatch.setitem(sys.modules, module.__name__, module)
        parent = "homeassistant.components" if ".components." in module.__name__ else "homeassistant"
        monkeypatch.setattr(sys.modules[parent], module.__name__.rsplit(".", 1)[1], module, raising=False)
    name = "custom_components.jablotron80.frontend"
    monkeypatch.delitem(sys.modules, name, raising=False)
    module = importlib.import_module(name)
    module.register, module.removed = custom.async_register_panel, ui.removed
    return module


def test_page_registered_once_and_removed_once(frontend):
    hass = SimpleNamespace(data={})

    async def scenario():
        frontend.async_remove_panel(hass)
        await asyncio.gather(frontend.async_setup_panel(hass), frontend.async_setup_panel(hass))
        frontend.async_remove_panel(hass)
        frontend.async_remove_panel(hass)
        await frontend.async_setup_panel(hass)

    asyncio.run(scenario())
    assert frontend.register.await_count == 2 and frontend.removed == ["jablotron80-setup"]
    options = frontend.register.await_args.kwargs
    assert options["require_admin"] is True and options["embed_iframe"] is False
    assert options["frontend_url_path"] == "jablotron80-setup"
    assert "sidebar_title" not in options, "opened from the device and from the options, not from the sidebar"
    assert "config_panel_domain" not in options, "this would replace the integration's options"
    assert options["webcomponent_name"] == "jablotron-setup-panel"
    assert options["module_url"] == "/jablotron80/frontend/jablotron-setup-panel.js?v=1.2"


def _unload(frontend, others):
    order = []

    class Hass:
        data = {DOMAIN: {"user_codes": object(), "frontend_ready": True, "setup_panel_ready": True, **others}}

        @property
        def config_entries(self):
            return self

        async def async_unload_platforms(self, entry, platforms):
            order.append("platforms")
            return True

    def part(name, method, awaited=False):
        call = AsyncMock(side_effect=lambda: order.append(name)) if awaited else lambda: order.append(name)
        return SimpleNamespace(**{method: call})

    hass = Hass()
    hass.data[DOMAIN]["a"] = {
        DATA_JABLOTRON: part("unit", "shutdown", True),
        DATA_PANEL_SETUP: part("setup", "close", True),
        DATA_OPTIONS_UPDATE_UNSUBSCRIBER: lambda: None,
    }
    assert asyncio.run(integration.async_unload_entry(hass, SimpleNamespace(entry_id="a"))) is True
    return order


def test_unload_ends_the_session_first_and_keeps_a_warning(frontend):
    assert _unload(frontend, {}) == ["platforms", "setup", "unit"]
    assert frontend.removed == ["jablotron80-setup"]


def test_page_stays_while_another_panel_is_loaded(frontend):
    _unload(frontend, {"b": {DATA_JABLOTRON: object()}})
    assert frontend.removed == []


def test_unload_during_a_read_leaves_the_mode(frontend):
    async def scenario():
        panel = SimulatedPanel(dump=[])
        async with running_unit(panel) as unit:
            setup = PanelSetup(unit, lambda: None)
            reading = asyncio.create_task(setup.read())
            while panel.state != MAINTENANCE:
                await asyncio.sleep(0.01)
            await setup.close()
            assert panel.state == DISARMED
            await asyncio.gather(reading, return_exceptions=True)

    asyncio.run(scenario())

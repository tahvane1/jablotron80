"""The panel tells how many wired inputs it has; the user chooses which devices Home Assistant gets."""

import asyncio
import sys
from types import ModuleType, SimpleNamespace

import pytest

from custom_components.jablotron80.const import DATA_JABLOTRON, DATA_PANEL_SETUP, DOMAIN
from custom_components.jablotron80.programming.devices import changed_config, panel_devices
from custom_components.jablotron80.programming.session import ApplyResult, PanelSetup
from custom_components.jablotron80.programming.view import describe
from setup_panel_sim import DEFAULT_DUMP, build_unit, rec
from test_setup_api import Connection, api, frontend  # noqa: F401
from test_setup_snapshot import fed
from test_silent_panel import USER_INPUT, config_flow  # noqa: F401

EMPTY = [15, 15, 0, 0, 0, 0]


def _address(position, serial=EMPTY):
    return rec(0xE6, 6, 0, position // 10, position % 10, *serial)


def _read(unit, *records):
    for record in records:
        unit._process_settings(record, "")


def _dump(wired):
    return [
        rec(0xE6, 2, 9, wired // 10, wired % 10) if r[:3] == bytes([0xE6, 2, 9]) else r for r in DEFAULT_DUMP
    ]


@pytest.mark.parametrize("wired", [0, 4, 14])
@pytest.mark.parametrize("count_last", [False, True])
def test_wired_inputs_are_counted_by_the_panel_in_any_order(wired, count_last):
    unit = build_unit()
    count = rec(0xE6, 2, 9, wired // 10, wired % 10)
    addresses = [_address(n) for n in range(1, 51)]
    _read(unit, *([*addresses, count] if count_last else [count, *addresses]))
    assert [device.id for device in unit.devices] == list(range(1, wired + 1))


def test_wireless_device_at_a_wired_address_keeps_its_model_and_serial_number():
    unit = build_unit()
    _read(unit, rec(0xE6, 2, 9, 0, 4), _address(2, [4, 8, 6, 2, 8, 0xD]))
    device = unit.get_device(2)
    assert (device.model, device.serial_number, device.manufacturer) == ("JA-81F", "04743821", "Jablotron")
    _read(unit, _address(2))
    assert (device.model, device.serial_number, device.manufacturer) == ("wired", None, None)


def test_adding_the_integration_does_not_ask_for_the_number(config_flow, monkeypatch):  # noqa: F811
    import custom_components.jablotron80.config_flow as module

    class Unit:
        def __init__(self, *_):
            self.unit = build_unit()

        async def initialize(self):
            pass

        shutdown = initialize

        async def read_settings(self):
            _read(self.unit, *_dump(6), rec(0xE6, 6, 1, 0, 3, 0, 3))  # input 3 is switched off
            return True

        def __getattr__(self, name):
            return getattr(self.unit, name)

    monkeypatch.setattr(module, "JA80CentralUnit", Unit)
    config_flow.async_show_form = lambda **form: form
    config_flow.async_create_entry = lambda **entry: entry

    async def scenario():
        first = await config_flow.async_step_user()
        assert "number_of_wired_devices" not in str(first["data_schema"].schema)
        devices = await config_flow.async_step_user(USER_INPUT)
        defaults = devices["data_schema"]({})
        assert len(defaults) == 12 and defaults["device_005_type"] == "Keypad"
        assert defaults["device_003_type"] == "Empty" and defaults["device_004_type"] == "Other"
        codes = await config_flow.async_step_devices({**defaults, "device_006_type": "Empty"})
        return await config_flow.async_step_codes(codes["data_schema"]({}))

    data = asyncio.run(scenario())["data"]
    assert data["number_of_wired_devices"] == 6
    assert sorted(data["devices"]) == [1, 2, 4, 5]
    assert data["devices"][5]["serial_number"] == "04743821"


def test_page_data_shows_which_devices_home_assistant_has():
    unit = build_unit()
    old = {"serial_number": None, "reaction": "Natural", "zone": 1, "model": "wired", "manufacturer": None}
    unit._config["devices"] = {
        "1": {**old, "name": "Hall", "type": "motion_detector"},
        "30": {**old, "name": "Gone", "type": "other"},
    }
    unit.get_device(1).name, unit.get_device(30).name = "Hall", "Gone"
    devices = {item["id"]: item for item in describe(unit, fed(*_dump(6)))["devices"]}
    assert list(devices) == [1, 2, 3, 4, 5, 6, 30]
    assert (devices[1]["in_ha"], devices[1]["name"], devices[1]["type"]) == (True, "Hall", "motion_detector")
    assert (devices[6]["in_ha"], devices[6]["name"], devices[6]["type"]) == (False, "wired device 6", "other")
    assert devices[5]["model"] == "JA-81F" and devices[5]["type"] == "keypad"
    assert (devices[30]["in_ha"], devices[30]["in_panel"]) == (True, False)


def test_changed_config_keeps_the_rest_and_a_device_that_got_lost():
    unit = build_unit()
    lost = {
        "serial_number": "1",
        "reaction": "Fire alarm",
        "zone": 2,
        "model": "JA-80S",
        "manufacturer": "Jablotron",
    }
    config = {"password": "1234", "devices": {"7": {**lost, "name": "Smoke", "type": "smoke_detector"}}}
    snapshot = fed(*_dump(6))
    data = changed_config(unit, snapshot, config, {n: {"name": f"D{n}", "type": "other"} for n in (6, 7)})
    assert data["password"] == "1234" and data["number_of_wired_devices"] == 6
    assert data["devices"]["7"] == {**lost, "name": "D7", "type": "other"}
    # unsplit system: everything belongs to one section
    assert data["devices"]["6"] == {
        "name": "D6", "type": "other", "model": "wired", "serial_number": None,
        "reaction": "Natural", "zone": 3, "manufacturer": None,
    }  # fmt: skip
    assert list(config["devices"]) == ["7"]
    assert len(panel_devices(unit, snapshot)) == 6


@pytest.fixture
def loaded(api, frontend, monkeypatch):  # noqa: F811
    """A loaded entry whose reload replaces the runtime data, as Home Assistant does."""
    unit = build_unit()
    snapshot = fed(*_dump(6))
    from datetime import datetime, timezone

    snapshot.read_at = datetime.now(timezone.utc)

    def runtime():
        return {DATA_JABLOTRON: unit, DATA_PANEL_SETUP: PanelSetup(unit, lambda: None)}

    entry = SimpleNamespace(
        entry_id="a",
        title="House",
        data={"password": "1234", "devices": {"1": {"name": "Hall", "type": "other"}}},
    )
    hass = SimpleNamespace(data={DOMAIN: {"a": runtime(), "setup_panel_ready": True}}, removed=[], loads=True)

    class Entries:
        def async_entries(self, _):
            return [entry]

        def async_get_entry(self, _):
            return entry

        def async_update_entry(self, entry, data):
            entry.data = data
            unit._config = data

        async def async_reload(self, entry_id):
            frontend.async_remove_panel(hass)
            assert frontend.removed == [], "the page stays open"
            hass.data[DOMAIN].pop(entry_id)
            if hass.loads:
                hass.data[DOMAIN][entry_id] = runtime()
            return hass.loads

    async def run_now(function, *args):
        return function(*args)

    hass.async_add_executor_job, entry.options, unit._config = run_now, {}, entry.data
    hass.config_entries = Entries()
    hass.data[DOMAIN]["a"][DATA_PANEL_SETUP].snapshot = snapshot
    monkeypatch.setattr(
        api, "forget_devices", lambda _hass, entry_id, positions: hass.removed.append((entry_id, positions))
    )
    monkeypatch.setattr(api, "forget_codes", lambda _hass, _cu, positions: hass.removed.append(positions))
    hass.entry, hass.snapshot = entry, snapshot

    def call(**message):
        message = {
            "id": 1,
            "type": "jablotron80/setup/choose",
            "entry_id": "a",
            "read_at": snapshot.read_at.isoformat(),
            **message,
        }
        connection = Connection()
        asyncio.run(api.ws_choose(hass, connection, api.ws_choose.schema(message)))
        return connection

    hass.call = call
    return hass


def test_choosing_devices_reloads_and_keeps_the_reading(loaded):
    answer = loaded.call(devices=[{"id": 6, "name": " Gate ", "type": "other"}])
    assert answer.error is None and answer.result["results"] == {"choice": "saved"}
    assert {item["id"]: item["in_ha"] for item in answer.result["snapshot"]["devices"]}[6] is True
    assert list(loaded.entry.data["devices"]) == ["6"] and loaded.entry.data["devices"]["6"]["name"] == "Gate"
    assert loaded.removed == [("a", {1})] and "setup_panel_keep" not in loaded.data[DOMAIN]


def test_unknown_address_or_old_reading_changes_nothing(loaded):
    before = loaded.entry.data
    assert loaded.call(devices=[{"id": 9, "name": "x", "type": "other"}]).error[0] == "no_such_device"
    assert loaded.call(devices=[], read_at="2026-01-01T00:00:00+00:00").error[0] == "outdated"
    assert loaded.entry.data is before and loaded.removed == []


def test_code_that_was_added_at_the_keypad_can_be_chosen(loaded):
    unit = loaded.data[DOMAIN]["a"][DATA_JABLOTRON]
    _read(unit, *_dump(6))
    listed = {item["id"]: item for item in describe(unit, loaded.snapshot)["codes"]}
    assert (listed[7]["in_ha"], listed[7]["name"]) == (False, "code 7 user")
    answer = loaded.call(codes=[{"id": 7, "name": "Anna"}])
    assert answer.error is None and "4321" not in str(answer.result)
    stored = loaded.entry.data["codes"]
    assert (stored["7"]["name"], stored["7"]["code1"], stored["7"]["reaction"]) == ("Anna", "4321", "Natural")
    assert list(loaded.entry.data["devices"]) == ["1"], "the devices stay as they are"
    loaded.call(codes=[])
    assert loaded.entry.data["codes"] == {} and loaded.removed[-1] == {7}
    assert loaded.call(codes=[{"id": 8, "name": "x"}]).error[0] == "no_such_device"


def _remove_code(api, loaded, outcome="saved", code=None):  # noqa: F811
    """Anna (7) and the wired devices are in Home Assistant; the panel answers with ``outcome``."""
    unit = loaded.data[DOMAIN]["a"][DATA_JABLOTRON]
    _read(unit, *_dump(6))
    loaded.call(codes=[{"id": 7, "name": "Anna"}])
    loaded.removed.clear()
    setup = loaded.data[DOMAIN]["a"][DATA_PANEL_SETUP]

    async def set_user_code(position, code, read_at):
        return ApplyResult({"code": outcome})

    setup.set_user_code = set_user_code

    async def body():
        return {"entry_id": "a", "id": 7, "code": code, "read_at": loaded.snapshot.read_at.isoformat()}

    class Request(dict):
        json = staticmethod(body)

    request = Request(hass_user=SimpleNamespace(is_admin=True))
    return asyncio.run(api.PanelCodeView(loaded).post(request))[1]


def test_removed_code_leaves_home_assistant_too(api, loaded):  # noqa: F811
    result = _remove_code(api, loaded)
    assert result["results"] == {"code": "saved", "choice": "saved"} and result["problem"] is None
    assert loaded.entry.data["codes"] == {} and loaded.removed == [{7}]
    assert list(loaded.entry.data["devices"]) == ["1"] and result["snapshot"] is not None


@pytest.mark.parametrize("outcome, code", [("not_saved", None), ("unknown", None), ("saved", "7391")])
def test_code_stays_in_home_assistant_unless_the_panel_removed_it(api, loaded, outcome, code):  # noqa: F811
    assert _remove_code(api, loaded, outcome, code)["results"] == {"code": outcome}
    assert list(loaded.entry.data["codes"]) == ["7"] and loaded.removed == []


@pytest.mark.parametrize("error, choice, text", [
    (OSError("secret"), "not_saved", "removed from the panel, but not"), (None, "saved", "did not start again"),
])  # fmt: skip
def test_trouble_in_home_assistant_does_not_hide_that_the_panel_removed_the_code(
    api, loaded, monkeypatch, error, choice, text  # noqa: F811
):
    original = api.store_config

    async def store(*args):
        if loaded.removed == [] and loaded.failing:
            raise error
        return await original(*args)

    loaded.failing = False
    monkeypatch.setattr(api, "store_config", store)
    remembered = api._remember

    async def remember(*args):
        await remembered(*args)
        loaded.failing, loaded.loads = error is not None, error is not None

    monkeypatch.setattr(api, "_remember", remember)
    result = _remove_code(api, loaded)
    assert result["results"] == {"code": "saved", "choice": choice} and text in result["problem"]


def test_device_that_an_older_version_stored_as_empty_can_stay(loaded):
    assert loaded.call(devices=[{"id": 1, "name": "Hall", "type": "empty"}]).error is None
    assert loaded.entry.data["devices"]["1"]["type"] == "empty"


def test_failed_reload_is_reported(loaded):
    loaded.loads = False
    assert loaded.call(devices=[]).error[0] == "reload_failed"
    assert "setup_panel_keep" not in loaded.data[DOMAIN]


def test_page_shows_the_names_given_in_home_assistant(loaded, api, monkeypatch):  # noqa: F811
    from custom_components.jablotron80.programming.devices import given_names

    unit = loaded.data[DOMAIN]["a"][DATA_JABLOTRON]
    _read(unit, *_dump(6))
    loaded.call(
        devices=[{"id": n, "name": f"wired device {n}", "type": "other"} for n in (1, 2, 3)],
        codes=[{"id": 7, "name": "code 7 user"}],
    )
    dr, er = ModuleType("homeassistant.helpers.device_registry"), ModuleType(
        "homeassistant.helpers.entity_registry"
    )
    names = {"JablotronDevice.1": "", "JablotronDevice.2": "Hall sensor", "JablotronCode.7": "Anna"}
    names["JablotronDevice.1.battery"] = "Battery"
    dr.async_get = er.async_get = lambda hass: SimpleNamespace(
        async_get_entity_id=lambda _platform, _domain, unique_id: next(
            (key for key in names if unique_id.endswith(f".{key}")), None
        ),
        async_get=lambda key: SimpleNamespace(name=names[key]),
    )
    dr.async_entries_for_config_entry = lambda registry, entry_id: [
        SimpleNamespace(identifiers={(DOMAIN, 1)}, name_by_user="Smoke detector"),
        SimpleNamespace(identifiers={(DOMAIN, 3)}, name_by_user=None),
        SimpleNamespace(identifiers={(DOMAIN, "/dev/x")}, name_by_user="Cable"),
        SimpleNamespace(identifiers={(DOMAIN, 0)}, name_by_user="Panel"),
    ]
    for name, module in (("device_registry", dr), ("entity_registry", er)):
        monkeypatch.setitem(sys.modules, module.__name__, module)
        monkeypatch.setattr(sys.modules["homeassistant.helpers"], name, module, raising=False)
    monkeypatch.setattr(api, "given_names", given_names)
    connection = Connection()
    asyncio.run(api.ws_get(loaded, connection, {"id": 1, "type": "x"}))
    page = connection.result["snapshot"]
    assert [item["name"] for item in page["devices"]][:4] == [
        "Smoke detector", "Hall sensor", "wired device 3", "wired device 4",
    ]  # fmt: skip
    assert [item["name"] for item in page["codes"]] == ["Anna"]


@pytest.mark.parametrize("mode, gone", [
    ("Split", []), ("Partial", ["alarm_control_panel 1"]), ("Unsplit", ["alarm_control_panel 1", "sensor zone.1", "sensor zone.2"]),
])  # fmt: skip
def test_entities_of_missing_sections_are_removed(monkeypatch, mode, gone):
    from custom_components.jablotron80.programming.devices import forget_sections

    unit, removed = build_unit(), []
    unit.mode = mode
    er = ModuleType("homeassistant.helpers.entity_registry")
    prefix = f"{DOMAIN}.{unit.serial_port}."
    er.async_get = lambda hass: SimpleNamespace(
        async_get_entity_id=lambda platform, _domain, unique_id: f"{platform} {unique_id.removeprefix(prefix)}",
        async_remove=removed.append,
    )
    monkeypatch.setitem(sys.modules, er.__name__, er)
    monkeypatch.setattr(sys.modules["homeassistant.helpers"], "entity_registry", er, raising=False)
    forget_sections(None, unit)
    assert removed == gone


@pytest.mark.parametrize("single_owner", [False, True])
def test_forgetting_a_device_spares_the_others(monkeypatch, single_owner):
    dr, er = ModuleType("homeassistant.helpers.device_registry"), ModuleType(
        "homeassistant.helpers.entity_registry"
    )
    devices = [
        SimpleNamespace(id="one", identifiers={(DOMAIN, 1)}, config_entries={"a"}),
        SimpleNamespace(id="shared", identifiers={(DOMAIN, 2)}, config_entries={"a", "b"}),
        SimpleNamespace(id="kept", identifiers={(DOMAIN, 3)}, config_entries={"a"}),
    ]
    if single_owner:  # Home Assistant 2026.10 and later
        devices[1].config_entries = {"a"}
        for device in devices:
            device.config_entry_id = "a"
    entities = [
        SimpleNamespace(entity_id=f"{device.id}_{entry}", device=device.id, config_entry_id=entry)
        for device in devices
        for entry in device.config_entries
    ]
    gone = []
    dr.async_get = lambda hass: SimpleNamespace(async_remove_device=gone.append)
    dr.async_entries_for_config_entry = lambda registry, entry_id: devices
    er.async_get = lambda hass: SimpleNamespace(async_remove=gone.append)
    er.async_entries_for_device = lambda registry, device_id, include_disabled_entities: [
        e for e in entities if e.device == device_id
    ]
    helpers = sys.modules["homeassistant.helpers"]
    for name, module in (("device_registry", dr), ("entity_registry", er)):
        monkeypatch.setitem(sys.modules, module.__name__, module)
        monkeypatch.setattr(helpers, name, module, raising=False)
    from custom_components.jablotron80.programming.devices import forget_devices

    forget_devices(None, "a", {1, 2})
    assert gone == ["one_a", "one", "shared_a"] + (["shared"] if single_owner else [])

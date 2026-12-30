"""Changing settings, reactions, wireless devices and user codes in the panel."""

import asyncio
import json
import logging
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

import custom_components.jablotron80.jablotron as jablotron
import custom_components.jablotron80.programming.session as session
from custom_components.jablotron80.const import DATA_JABLOTRON, DATA_PANEL_SETUP
from custom_components.jablotron80.programming.devices import refreshed_config
from custom_components.jablotron80.programming.registry import SETTINGS, setting_choices
from custom_components.jablotron80.programming.session import PanelSetup
from custom_components.jablotron80.programming.view import describe, split_effects
from setup_panel_sim import DEFAULT_DUMP, DISARMED, SERVICE, SimulatedPanel, build_unit, rec, running_unit
from test_setup_api import Connection, _hass, api, short_waits  # noqa: F401
from test_setup_session import _fails, _until  # noqa: F401
from test_setup_snapshot import fed

SERVICE_KEYS = [0x8F, 0x80, 0x88, 0x80, 0x88, 0x80]


def _scenario(api, panel, scenario):  # noqa: F811
    async def main():
        async with running_unit(panel) as unit:
            stuck = []
            setup = PanelSetup(unit, lambda: stuck.append(True))
            hass = _hass(a={DATA_JABLOTRON: unit, DATA_PANEL_SETUP: setup})

            async def change(*changes, read_at=None):
                message = {
                    "id": 1,
                    "type": "jablotron80/setup/change",
                    "entry_id": "a",
                    "read_at": read_at or setup.snapshot.read_at.isoformat(),
                    "changes": list(changes),
                }
                connection = Connection()
                await api.ws_change(hass, connection, api.ws_change.schema(message))
                return connection.error[0] if connection.error else connection.result

            async def post(admin=True, **data):
                class Request(dict):
                    async def json(self):
                        return data

                if data:
                    data.setdefault("read_at", setup.snapshot.read_at.isoformat())
                request = Request(hass_user=SimpleNamespace(is_admin=admin))
                return await api.PanelCodeView(hass).post(request)

            await setup.read()
            panel.writes.clear()
            await scenario(SimpleNamespace(unit=unit, setup=setup, hass=hass, change=change, post=post))
            assert stuck == [] and panel.state == DISARMED

    asyncio.run(asyncio.wait_for(main(), 30))


def _setting(record, value):
    return {"kind": "setting", "id": record, "value": value}


def test_settings_are_changed_in_service_mode_and_read_back(api):  # noqa: F811
    panel = SimulatedPanel()

    async def scenario(t):
        result = await t.change(_setting("20", 5), _setting("30", 0), _setting("696", 0))
        assert result["results"] == {"setting:20": "saved", "setting:30": "saved", "setting:696": "saved"}
        assert panel.programmed == ["205", "300", "6960"] and panel.writes[:6] == SERVICE_KEYS
        values = {item["record"]: item for item in result["snapshot"]["settings"]}
        assert values["20"]["text"] == "50 s" and values["30"]["value"] == 0
        assert t.unit.is_code_required_for_arm() is True, "Home Assistant follows at once"

    _scenario(api, panel, scenario)


def test_every_offered_value_survives_the_round_trip(api):  # noqa: F811
    # One at a time would take minutes; the sequence alone decides what is stored.
    panel = SimulatedPanel()
    panel.state = SERVICE
    base = fed(*DEFAULT_DUMP)
    for record in SETTINGS:
        for value in setting_choices(record, base.settings):
            assert panel._program(f"{record}{value}") == [b"\xa1\xff"]
            assert fed(*panel.dump).settings == {**fed(*panel.dump).settings, record: value}


def test_dangerous_settings_are_never_offered():
    settings = fed(*DEFAULT_DUMP).settings
    for record in ("686", "687", "697"):
        assert setting_choices(record, settings) == {}
    assert list(setting_choices("28", settings)) == [1], "the reset jumper can only be switched on"
    assert setting_choices("23", {}) == {
        7: "Switched on and off",
        8: "2-second pulse",
    }, "the split is unknown"
    assert 0 not in setting_choices("20", settings)


@pytest.mark.parametrize(
    "change",
    [
        _setting("66", 3),
        _setting("697", 1),
        _setting("28", 0),
        _setting("20", 0),
        _setting("30", 5),
        {"kind": "device", "id": 5, "reaction": 10, "section": 1},
        {"kind": "device", "id": 5, "reaction": 1, "section": 4},
        {"kind": "enrol", "id": 5, "production_code": "04743822"},  # occupied
        {"kind": "enrol", "id": 6, "production_code": "04743821"},  # already at address 5
        {"kind": "enrol", "id": 6, "production_code": "00000000"},  # nothing to remove
        {"kind": "enrol", "id": 6, "production_code": "1234567"},
        {"kind": "enrol", "id": 6, "production_code": "1234567x"},
    ],
)
def test_impossible_values_are_refused_before_anything_is_sent(api, change):  # noqa: F811
    panel = SimulatedPanel()

    async def scenario(t):
        assert await t.change(change) == "not_possible" and panel.writes == []

    _scenario(api, panel, scenario)


def test_system_split_is_changed_alone(api):  # noqa: F811
    panel = SimulatedPanel()

    async def scenario(t):
        assert await t.change(_setting("66", 1), _setting("20", 5)) == "split_alone" and panel.writes == []
        assert (await t.change(_setting("66", 1)))["results"] == {"setting:66": "saved"}
        assert panel.programmed == ["661"] and t.unit.mode == "Partial"

    _scenario(api, panel, scenario)


def _split_restart(t, api, monkeypatch, works=True):  # noqa: F811
    """What Home Assistant does when the integration starts again."""
    calls = []

    async def store_choice(hass, runtime, entry_id):
        calls.append(runtime[DATA_JABLOTRON].mode)
        if not works:
            raise session.SetupError("reload_failed")
        setup = PanelSetup(t.unit, lambda: None)
        setup.snapshot = t.setup.snapshot
        return {DATA_JABLOTRON: t.unit, DATA_PANEL_SETUP: setup}

    t.hass.config_entries.async_get_entry = lambda entry_id: object()
    monkeypatch.setattr(api, "_store_choice", store_choice)
    monkeypatch.setattr(api, "_remember", AsyncMock())
    monkeypatch.setattr(api, "forget_sections", lambda hass, cu: calls.append("forgotten"))
    return calls


def test_home_assistant_follows_the_system_split(api, monkeypatch):  # noqa: F811
    async def scenario(t):
        calls = _split_restart(t, api, monkeypatch)
        assert (await t.change(_setting("20", 5)))["results"] == {"setting:20": "saved"} and calls == []
        answer = await t.change(_setting("66", 2))
        assert answer["results"] == {"setting:66": "saved", "choice": "saved"} and answer["problem"] is None
        assert calls == ["Split", "forgotten"]

    _scenario(api, SimulatedPanel(), scenario)


def test_failed_restart_does_not_hide_that_the_split_was_changed(api, monkeypatch):  # noqa: F811
    async def scenario(t):
        _split_restart(t, api, monkeypatch, works=False)
        answer = await t.change(_setting("66", 2))
        assert answer["results"] == {"setting:66": "saved", "choice": "not_saved"}
        assert "did not start again" in answer["problem"]

    _scenario(api, SimulatedPanel(), scenario)


def test_split_that_was_not_saved_restarts_nothing(api, monkeypatch):  # noqa: F811
    async def scenario(t):
        calls = _split_restart(t, api, monkeypatch)
        t.unit._connection._connection.refuse_writes = True
        assert (await t.change(_setting("66", 2)))["results"] == {"setting:66": "not_saved"} and calls == []

    _scenario(api, SimulatedPanel(), scenario)


def test_split_that_was_changed_at_a_keypad_is_followed_after_reading(api, monkeypatch):  # noqa: F811
    panel = SimulatedPanel()

    async def scenario(t):
        calls = _split_restart(t, api, monkeypatch)
        panel.state = SERVICE
        assert panel._program("661") == [b"\xa1\xff"]
        panel.state = DISARMED
        connection = Connection()
        await api.ws_read(t.hass, connection, {"id": 1, "type": "x", "entry_id": "a"})
        assert connection.error is None and calls == ["Partial", "forgotten"]

    _scenario(api, panel, scenario)


def test_page_lists_what_another_split_changes():
    unit = build_unit()
    unit._config = {
        "devices": {
            "5": {"name": "Hall", "type": "key_fob", "model": "RC-86", "serial_number": "1"},
            "6": {"name": "Pad", "type": "keypad", "model": "JA-81F", "serial_number": "2"},
        }
    }
    unit.get_device(5).name, unit.get_device(6).name = "Hall", "Pad"
    dump = [
        *DEFAULT_DUMP,
        rec(0xE6, 6, 6, 1),
        *(rec(0xE6, 6, 0, 0, n, 0, 8, 1, 2, 3, n) for n in (5, 6, 7)),
        rec(0xE6, 6, 1, 0, 1, 1, 3),
        rec(0xE6, 6, 1, 0, 2, 3, 3),  # fire: always active
        *(rec(0xE6, 6, 1, 0, n, 1, 1) for n in (5, 6, 7)),
        rec(0xE6, 6, 2, 0, 7, 1, 2),
        rec(0xE6, 6, 4, 2, 4, 2, 2, 3, 0),
        rec(0xE6, 2, 3, 1),
    ]
    snapshot = fed(*dump)
    data = describe(unit, snapshot)
    effects = split_effects(data, snapshot)
    assert set(effects) == {0, 2}
    split = "\n".join(effects[2])
    assert "1 (wired device 1)" in split and "armed only with ABC → armed only while A and B are both armed" in split
    assert "5 (Hall): arms A, or A and B; does not disarm → controls only section A" in split
    assert "2 (" not in split and "Pad" not in split, "fire and keypads do not depend on it"
    assert "Users 7 (code 7 user): controls everything → controls only section B" in split
    assert "Schedule at 22:30: Arm A and B → Arm B" in split
    assert "Any section armed → Alarm in B" in split and "two alarms" in effects[2][-1]
    unsplit = "\n".join(effects[0])
    assert "Schedule at 22:30: Arm A and B → not possible" in unsplit and "Users" not in unsplit
    assert split_effects(data, fed()) == {}


def test_reactions_of_devices_and_codes(api):  # noqa: F811
    panel = SimulatedPanel()

    async def scenario(t):
        result = await t.change(
            {"kind": "device", "id": 5, "reaction": 6, "section": 1},
            {"kind": "code", "id": 7, "reaction": 8, "section": 3},
        )
        assert set(result["results"].values()) == {"saved"} and panel.programmed == ["610561", "620783"]
        device = next(item for item in result["snapshot"]["devices"] if item["id"] == 5)
        assert (device["reaction"], device["section"]) == ("Instant", "A")
        assert result["snapshot"]["codes"][0]["section"] == "PGX and PGY"

    _scenario(api, panel, scenario)


def test_wireless_device_is_enrolled_and_removed(api):  # noqa: F811
    panel = SimulatedPanel()

    async def scenario(t):
        result = await t.change({"kind": "enrol", "id": 9, "production_code": "01234567"})
        assert result["results"] == {"enrol:9": "saved"}
        assert [item["serial"] for item in result["snapshot"]["devices"] if item["id"] == 9] == ["01234567"]
        result = await t.change({"kind": "enrol", "id": 9, "production_code": "00000000"})
        assert result["results"] == {"enrol:9": "saved"} and panel.programmed == [
            "600901234567",
            "600900000000",
        ]
        assert 9 not in [item["id"] for item in result["snapshot"]["devices"]]

    _scenario(api, panel, scenario)


def test_wrong_service_code_is_sent_once(api):  # noqa: F811
    panel = SimulatedPanel(service="9999")

    async def scenario(t):
        assert await t.change(_setting("20", 5)) == "service_refused"
        assert panel.writes == SERVICE_KEYS + [0x8E] and panel.programmed == []

    _scenario(api, panel, scenario)


def test_service_mode_that_needs_both_codes_or_an_unknown_code(api):  # noqa: F811
    panel = SimulatedPanel()

    async def scenario(t):
        t.setup.snapshot.settings["697"] = 1
        assert await t.change(_setting("20", 5)) == "service_needs_both"
        t.setup.snapshot.settings["697"] = 0
        t.unit._codes[0].code2 = None
        assert await t.change(_setting("20", 5)) == "no_service_code"
        assert panel.writes == []

    _scenario(api, panel, scenario)


def test_user_code_is_set_replaced_and_removed(api, caplog):  # noqa: F811
    panel = SimulatedPanel()
    caplog.set_level(logging.DEBUG)

    async def scenario(t):
        status, result = await t.post(entry_id="a", id=8, code="7391")
        assert status == 200 and result["results"] == {"code": "saved"}
        assert [item["id"] for item in result["snapshot"]["codes"]] == [7, 8] and "7391" not in json.dumps(
            result
        )
        assert t.unit._codes[8].code1 == "7391"
        assert (await t.post(entry_id="a", id=8, code="7392"))[1]["results"] == {"code": "saved"}
        status, result = await t.post(entry_id="a", id=8, code=None)
        assert result["results"] == {"code": "saved"} and [i["id"] for i in result["snapshot"]["codes"]] == [
            7
        ]
        assert t.unit._codes[8].code1 is None, "the code can be used again"
        assert panel.programmed == ["*61234087391", "*61234087392", "*61234080000"]
        assert "7391" not in caplog.text

    _scenario(api, panel, scenario)


@pytest.mark.parametrize(
    "code, error",
    [("4321", "code_in_use"), ("1234", "code_in_use"), ("8080", "code_in_use"), ("0000", "invalid_code"),
     ("12", "invalid_code"), (7391, "invalid_code"), ("٣٣٣٣", "invalid_code")],
)  # fmt: skip
def test_bad_user_codes_are_refused_before_anything_is_sent(api, code, error):  # noqa: F811
    panel = SimulatedPanel()

    async def scenario(t):
        status, answer = await t.post(entry_id="a", id=8, code=code)
        assert (
            status == 400
            and answer["code"] == error
            and str(code) not in answer["message"].replace("0000", "")
        )
        assert panel.writes == []

    if code == "0000":
        error = "invalid_code"
    _scenario(api, panel, scenario)


def test_user_codes_are_for_administrators(api):  # noqa: F811
    panel = SimulatedPanel()

    async def scenario(t):
        assert (await t.post(admin=False, entry_id="a", id=8, code="7391"))[0] == 403
        for data in (
            {},
            {"entry_id": "a", "id": 0, "code": None},
            {"entry_id": "a", "id": True, "code": None},
        ):
            assert (await t.post(**data))[0] == 400
        assert (await t.post(entry_id="b", id=8, code=None))[1]["code"] == "panel_unavailable"
        assert panel.writes == []

    _scenario(api, panel, scenario)


def test_removing_a_code_when_the_last_answer_is_a_step_too(api):  # noqa: F811
    panel = SimulatedPanel()
    panel.code_done = b"\xa5\xff"

    async def scenario(t):
        _, result = await t.post(entry_id="a", id=7, code=None)
        assert result["results"] == {"code": "saved"} and result["problem"] is None
        assert panel.programmed == ["*61234070000"] and result["snapshot"]["codes"] == []

    _scenario(api, panel, scenario)


def test_failed_reading_after_a_code_does_not_blame_the_master_code(api, monkeypatch):  # noqa: F811
    monkeypatch.setattr(session, "MODE_TIMEOUT", 0.3)
    panel = SimulatedPanel()
    original = panel._user_code

    def user_code(keys):
        panel.refuse = len(keys) == 10
        return original(keys)

    panel._user_code = user_code

    async def scenario(t):
        _, result = await t.post(entry_id="a", id=7, code=None)
        assert result["results"] == {"code": "unknown"}
        assert "master code is right" in result["problem"] and "Check the master" not in result["problem"]

    _scenario(api, panel, scenario)


def test_code_is_not_typed_into_the_burst_after_leaving_a_mode(api, monkeypatch):  # noqa: F811
    monkeypatch.setattr(session, "CODE_PAUSE", 0.4)
    panel = SimulatedPanel()
    original, left = panel._answer, [0.0]

    def answer(key):
        was = panel.state
        if was == DISARMED and time.monotonic() - left[0] < 0.3:
            return []  # seen with a JA-80K: a key or its answer got lost
        result = original(key)
        if was != DISARMED and panel.state == DISARMED:
            left[0] = time.monotonic()
        return result

    panel._answer = answer

    async def scenario(t):
        await asyncio.sleep(0.35)
        assert (await t.post(entry_id="a", id=7, code=None))[1]["results"] == {"code": "saved"}
        assert panel.programmed == ["*61234070000"]

    _scenario(api, panel, scenario)


def test_answer_behind_other_records_is_found(api):  # noqa: F811
    panel = SimulatedPanel()
    original = panel._user_code
    panel._user_code = lambda keys: [rec(0xE8, 0x0E)] * 15 + original(keys)

    async def scenario(t):
        assert (await t.post(entry_id="a", id=7, code=None))[1]["results"] == {"code": "saved"}

    _scenario(api, panel, scenario)


def test_unanswered_key_of_a_code_is_explained(api):  # noqa: F811
    panel = SimulatedPanel()
    original = panel._user_code
    panel._user_code = lambda keys: [] if len(keys) == 9 else original(keys)

    async def scenario(t):
        _, result = await t.post(entry_id="a", id=7, code=None)
        assert result["results"] == {"code": "not_saved"} and "did not answer every key" in result["problem"]
        assert panel.programmed == [], "nothing is typed twice"

    _scenario(api, panel, scenario)


def test_keys_do_not_collide_with_the_messages_of_the_panel(api):  # noqa: F811
    panel = SimulatedPanel()

    async def scenario(t):
        panel.collisions = True
        assert (await t.post(entry_id="a", id=7, code=None))[1]["results"] == {"code": "saved"}
        assert (await t.change(_setting("20", 5)))["results"] == {"setting:20": "saved"}

    _scenario(api, panel, scenario)


def test_refused_user_code_is_not_saved_and_the_typed_keys_are_cleared(api):  # noqa: F811
    panel = SimulatedPanel(refuse_writes=True)

    async def scenario(t):
        assert (await t.post(entry_id="a", id=8, code="7391"))[1]["results"] == {"code": "not_saved"}
        assert panel.typed == b"" and panel.programmed == ["*61234087391"]

    _scenario(api, panel, scenario)


def test_log_tells_how_the_panel_answered(api, caplog):  # noqa: F811
    panel = SimulatedPanel(refuse_writes=True)

    async def scenario(t):
        assert (await t.change(_setting("20", 5)))["results"] == {"setting:20": "not_saved"}
        assert "did not confirm key 3 of 3; answers: a4" in caplog.text

    _scenario(api, panel, scenario)


def test_what_was_read_is_stored_for_the_next_start():
    unit = build_unit()
    for record in [*DEFAULT_DUMP, rec(0xE6, 6, 6, 1), rec(0xE6, 3, 0, 0)]:
        unit._process_settings(record, "")
    old = {
        "name": "N",
        "reaction": "Fire alarm",
        "zone": 1,
        "type": "other",
        "model": "wired",
        "serial_number": None,
        "manufacturer": None,
    }
    config = {
        "password": "1234",
        "settings": {"device_require_code_to_arm": False, "device_system_mode": "x"},
        "devices": {1: old, "40": {**old, "name": "Gone"}},
        "codes": {"0": {"name": "Master", "reaction": None, "code1": "1234", "code2": "8080"},
                  "7": {"name": "Anna", "reaction": "Off", "code1": "1111", "code2": None}},
    }  # fmt: skip
    snapshot = fed(*DEFAULT_DUMP, rec(0xE6, 6, 6, 1), rec(0xE6, 3, 0, 0))
    new = refreshed_config(unit, snapshot, config)
    assert new["settings"] == {"device_require_code_to_arm": True, "device_system_mode": unit.mode}
    assert new["devices"]["1"]["reaction"] == "Natural" and new["devices"]["1"]["name"] == "N"
    assert new["devices"]["40"] == {**old, "name": "Gone"}
    assert new["codes"]["0"] == config["codes"]["0"]
    assert new["codes"]["7"] == {"name": "Anna", "reaction": "Natural", "code1": "4321", "code2": None}


def test_keypad_texts_are_read_group_by_group(api, caplog):  # noqa: F811
    panel = SimulatedPanel()

    async def scenario(t):
        connection = Connection()
        await api.ws_read_texts(t.hass, connection, {"id": 1, "type": "x", "entry_id": "a"})
        texts = {item["id"]: item["text"] for item in connection.result["texts"]["texts"]}
        assert texts == {1: "KITCHEN", 2: "HALL\\xc8", 307: "ANNA", 720: "HOME"}
        assert panel.writes.count(0xEC) == 8 and connection.result["texts"]["unrecognised"] == []
        assert t.unit._connection.record_listener is None

    _scenario(api, panel, scenario)
    assert "Traceback" not in caplog.text and not [
        r for r in caplog.records if r.levelname in ("WARNING", "ERROR")
    ]


def test_panel_without_texts_leaves_the_mode(api, monkeypatch):  # noqa: F811
    monkeypatch.setattr(session, "TEXT_TIMEOUT", 0.2)
    panel = SimulatedPanel()
    original = panel.write
    panel.write = lambda data: panel.writes.append(data[0]) if len(data) > 1 else original(data)

    async def scenario(t):
        with pytest.raises(session.SetupError) as error:
            await t.setup.read_texts()
        assert error.value.code == "no_texts" and panel.writes.count(0xEC) == 8

    _scenario(api, panel, scenario)


def _lose(panel, *prefix):
    panel.dump = [record for record in panel.dump if not record.startswith(bytes(prefix))]


def test_lost_reaction_does_not_damage_the_stored_device():
    unit = build_unit()
    dump = [rec(0xE6, 6, 6, 1), *DEFAULT_DUMP]
    dump = [
        r for r in dump if not r.startswith(bytes([0xE6, 6, 1, 0, 5])) and r[:4] != bytes([0xE6, 6, 6, 0])
    ]
    for record in dump:
        unit._process_settings(record, "")
    stored = {
        "name": "N",
        "type": "keypad",
        "reaction": "Instant",
        "zone": 1,
        "model": "",
        "serial_number": "",
        "manufacturer": "",
    }
    new = refreshed_config(unit, fed(*dump), {"devices": {"5": stored}})["devices"]["5"]
    assert (new["reaction"], new["zone"], new["serial_number"]) == ("Instant", 1, "04743821")


def test_entry_without_a_zone_still_loads_and_a_strange_section_does_not_break_the_page():
    config = {
        **build_unit()._config,
        "settings": {"device_system_mode": "Partial", "device_require_code_to_arm": True},
    }
    config["devices"] = {
        "5": {
            "name": "N",
            "type": "other",
            "reaction": None,
            "zone": "None",
            "model": "",
            "serial_number": "",
            "manufacturer": "",
        }
    }
    unit = jablotron.JA80CentralUnit(hass=None, config=config, options=None)
    assert unit.get_device(5).zone is None
    describe(unit, fed(*DEFAULT_DUMP, rec(0xE6, 6, 1, 0, 5, 1, 7)))


def test_configured_code_that_got_lost_stays_on_the_page():
    unit = build_unit()
    unit._config["codes"] = {"7": {"name": "Anna", "reaction": "Natural", "code1": "4321", "code2": None}}
    lost = [r for r in DEFAULT_DUMP if r[:2] != bytes([0xE6, 6]) or r[2] not in (2, 3)]
    (code,) = describe(unit, fed(*lost))["codes"]
    assert (code["id"], code["in_ha"], code["has_code"]) == (7, True, None)


def test_code_whose_record_got_lost_is_not_overwritten(api):  # noqa: F811
    panel = SimulatedPanel()

    async def scenario(t):
        _lose(panel, 0xE6, 6, 3, 0, 7)
        await t.setup.read()
        panel.writes.clear()
        for position in (7, 8):  # for 8 nobody knows whether the code is free
            assert (await t.post(entry_id="a", id=position, code="7391"))[1]["code"] == "read_incomplete"
        assert panel.writes == []

    _scenario(api, panel, scenario)


@pytest.mark.parametrize("position", [8, 9])
def test_code_that_was_added_at_the_keypad_meanwhile_is_respected(api, position):  # noqa: F811
    # at the same position, or the same code at another one
    panel = SimulatedPanel()

    async def scenario(t):
        panel._user_code("1234087391")
        panel.programmed.clear()
        assert (await t.post(entry_id="a", id=position, code="7391"))[1]["code"] == "changed_meanwhile"
        assert panel.programmed == []
        assert (await t.post(entry_id="a", id=10, code="5555", read_at="old"))[1]["code"] == "outdated"

    _scenario(api, panel, scenario)


def test_wrong_master_code_is_sent_once_for_a_user_code(api):  # noqa: F811
    panel = SimulatedPanel()

    async def scenario(t):
        panel.enter_keys, panel.master = panel.enter_keys[:-1] + b"\x89", "1239"
        assert (await t.post(entry_id="a", id=8, code="7391"))[1]["code"] == "mode_refused"
        assert [key for key in panel.writes if key <= 0x89] == [0x80, 0x81, 0x82, 0x83, 0x84]

    _scenario(api, panel, scenario)


def test_enrolling_needs_every_address(api):  # noqa: F811
    # The panel would move a device that is enrolled at another address already.
    panel = SimulatedPanel()

    async def scenario(t):
        panel.state = SERVICE
        panel._program("601201234567")
        panel.state, panel.programmed = DISARMED, []
        new = {"kind": "enrol", "id": 9, "production_code": "01234567"}
        assert await t.change(new) == "changed_meanwhile" and panel.programmed == []
        _lose(panel, 0xE6, 6, 0, 1, 2)
        await t.setup.read()
        assert await t.change(new) == "not_possible"

    _scenario(api, panel, scenario)


@pytest.mark.parametrize("event", ["key", "mode"])
def test_typing_stops_when_somebody_uses_a_keypad_or_the_mode_ends(api, monkeypatch, event):  # noqa: F811
    monkeypatch.setattr(jablotron, "KEYPAD_HOLDOFF_SECONDS", 0.3)
    panel = SimulatedPanel()

    async def scenario(t):
        original, before = panel._program, {}

        def program(keys):
            if keys == "6109":
                before["writes"] = len(panel.writes)
                if event == "key":
                    panel.queue.append(b"\x87\xff")
                else:
                    panel.state, panel.typed = DISARMED, b""
                    panel.queue.extend([rec(0xED, DISARMED, 0, 0, 1, 0, 0, 0)] * 3)
            return original(keys)

        panel._program = program
        answer = await t.change({"kind": "device", "id": 9, "reaction": 6, "section": 1})
        assert answer["results"] == {"device:9": "not_saved"} and panel.programmed == []
        assert panel.writes[before["writes"]] == 0x8E, "no other digit was typed"
        if event == "key":
            assert "keypad" in answer["problem"]

    _scenario(api, panel, scenario)


def test_values_that_changed_by_accident_are_reported(api):  # noqa: F811
    panel = SimulatedPanel()

    async def scenario(t):
        original = panel._program

        def program(keys):
            answer = original(keys)
            if keys == "205":
                panel._replace(rec(0xE6, 3, 8, 0), 3)
            return answer

        panel._program = program
        answer = await t.change(_setting("20", 5))
        assert answer["results"] == {"setting:20": "saved"} and "Wireless sirens" in answer["problem"]

    _scenario(api, panel, scenario)


def test_missing_group_of_texts_is_reported(api, monkeypatch):  # noqa: F811
    monkeypatch.setattr(session, "TEXT_TIMEOUT", 0.2)
    panel = SimulatedPanel()
    original = panel.write
    panel.write = lambda data: (
        original(data) if len(data) == 1 or data[3] != 3 else panel.writes.append(data[0])
    )

    async def scenario(t):
        assert (await t.setup.read_texts()).missing == [3]
        assert api._texts({DATA_PANEL_SETUP: t.setup})["missing"] == [3]

    _scenario(api, panel, scenario)

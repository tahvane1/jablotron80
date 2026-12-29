"""No status frame from the panel when an entry is set up or added.

The setup used to fail for good (no retry until a restart), and the port and the background tasks of the
failed attempt were left behind. The same happened when adding the integration.
"""

import asyncio
import importlib
import os
import sys
import threading
import types

import pytest

import custom_components.jablotron80 as integration
import custom_components.jablotron80.jablotron as jablotron
from custom_components.jablotron80.const import (
    CABLE_MODEL,
    CABLE_MODEL_JA80T,
    CABLE_MODEL_JA82T,
    CONFIGURATION_NUMBER_OF_WIRED_DEVICES,
    CONFIGURATION_PASSWORD,
    CONFIGURATION_SERIAL_PORT,
    DOMAIN,
)

CONFIG = {
    CABLE_MODEL: CABLE_MODEL_JA80T,
    CONFIGURATION_SERIAL_PORT: "/dev/null",
    CONFIGURATION_PASSWORD: "1234",
}


class SilentPort:
    """Only heartbeats, never a status frame."""

    def __init__(self):
        self.closed = False

    def read_until(self, terminator=b"\xff"):
        jablotron.time.sleep(0.001)
        return b"\xc6\xff"

    def flush(self):
        pass

    def close(self):
        self.closed = True


@pytest.fixture
def ports(monkeypatch):
    opened = []

    async def connect(self):
        self._connection = SilentPort()
        opened.append(self._connection)

    monkeypatch.setattr(jablotron.JablotronConnectionSerial, "connect", connect)
    monkeypatch.setattr(jablotron.JA80CentralUnit, "INITIAL_STATE_TIMEOUT_SECONDS", 0.05)
    return opened


def _run(coroutine_function):
    """Run it and return (result, tasks left behind)."""

    async def scenario():
        before = asyncio.all_tasks()
        result = await coroutine_function()
        return result, asyncio.all_tasks() - before

    return asyncio.run(scenario())


def test_failed_initialize_cleans_up(ports):
    async def initialize():
        with pytest.raises(asyncio.TimeoutError):
            await jablotron.JA80CentralUnit(None, CONFIG, {}).initialize()

    _, tasks_left = _run(initialize)
    assert [port.closed for port in ports] == [True]
    assert not tasks_left


def test_cancelled_initialize_cleans_up(ports, monkeypatch):
    monkeypatch.setattr(jablotron.JA80CentralUnit, "INITIAL_STATE_TIMEOUT_SECONDS", 60)

    async def initialize():
        task = asyncio.create_task(jablotron.JA80CentralUnit(None, CONFIG, {}).initialize())
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    _, tasks_left = _run(initialize)
    assert [port.closed for port in ports] == [True]
    assert not tasks_left


def test_setup_entry_asks_home_assistant_to_retry(ports, monkeypatch):
    class ConfigEntryNotReady(Exception):
        pass

    warnings_closed = []

    class ModeWarning:
        def __init__(self, hass, entry_id):
            pass

        def panel_state(self, state):
            pass

        def close(self):
            warnings_closed.append(True)

    async def nothing(*_):
        pass

    async def prepare(hass, entry, options, manager):
        return dict(entry.data)

    async def run_now(function, *args):
        return function(*args)

    package = "custom_components.jablotron80"
    for name, content in {
        f"{package}.user_code_api": {"async_setup_user_codes": nothing},
        f"{package}.frontend": {"async_setup_frontend": nothing, "async_setup_panel": nothing},
        f"{package}.programming.api": {"async_setup_api": lambda hass: None},
        f"{package}.programming.warning": {"ModeWarning": ModeWarning},
        f"{package}.credentials": {
            "async_prepare_entry": prepare,
            "decoded_config": lambda data, _: data,
            "CredentialError": type("CredentialError", (Exception,), {}),
        },
        f"{package}.user_codes": {
            "DATA_USER_CODES": "codes",
            "UserCodeError": type("UserCodeError", (Exception,), {}),
        },
    }.items():
        module = types.ModuleType(name)
        module.__dict__.update(content)
        monkeypatch.setitem(sys.modules, name, module)
    monkeypatch.setattr(
        sys.modules["homeassistant.exceptions"], "ConfigEntryNotReady", ConfigEntryNotReady, raising=False
    )
    listeners = []

    def listen(_event, callback):
        listeners.append(callback)
        return lambda: listeners.remove(callback)

    hass = types.SimpleNamespace(
        data={DOMAIN: {"codes": None}},
        bus=types.SimpleNamespace(async_listen=listen),
        async_add_executor_job=run_now,
    )
    entry = types.SimpleNamespace(data=CONFIG, options={}, entry_id="entry")

    async def set_up():
        with pytest.raises(ConfigEntryNotReady):
            await integration.async_setup_entry(hass, entry)

    _, tasks_left = _run(set_up)
    assert [port.closed for port in ports] == [True]
    assert not tasks_left and not listeners
    assert "entry" not in hass.data[DOMAIN]
    assert warnings_closed == [True]


@pytest.fixture
def config_flow(monkeypatch):
    core = sys.modules["homeassistant.core"]
    config_entries = sys.modules["homeassistant.config_entries"]

    class ConfigFlow:
        def __init_subclass__(cls, **_):
            pass

        async def async_set_unique_id(self, _):
            pass

        def _abort_if_unique_id_configured(self):
            pass

        def async_abort(self, *, reason):
            return {"type": "abort", "reason": reason}

    data_entry_flow = types.ModuleType("homeassistant.data_entry_flow")
    data_entry_flow.AbortFlow = Exception
    monkeypatch.setattr(config_entries, "ConfigFlow", ConfigFlow, raising=False)
    monkeypatch.setattr(config_entries, "OptionsFlow", object, raising=False)
    monkeypatch.setattr(core, "callback", lambda function: function, raising=False)
    monkeypatch.setitem(sys.modules, data_entry_flow.__name__, data_entry_flow)
    name = "custom_components.jablotron80.config_flow"
    monkeypatch.delitem(sys.modules, name, raising=False)
    module = importlib.import_module(name)
    yield module.Jablotron80ConfigFlow()
    sys.modules.pop(name, None)


USER_INPUT = {
    CABLE_MODEL: "JA-80T",
    CONFIGURATION_SERIAL_PORT: "/dev/null",
    CONFIGURATION_PASSWORD: "1234",
    CONFIGURATION_NUMBER_OF_WIRED_DEVICES: 4,
}


def test_config_flow_reports_a_silent_panel(ports, config_flow):
    result, tasks_left = _run(lambda: config_flow.async_step_user(USER_INPUT))
    assert result == {"type": "abort", "reason": "cannot_connect"}
    assert [port.closed for port in ports] == [True]
    assert not tasks_left


def test_config_flow_closes_the_port_when_reading_the_settings_fails(ports, config_flow, monkeypatch):
    async def fail(self):
        raise RuntimeError("unexpected")

    async def initialize(self):
        await self._connection.connect()

    monkeypatch.setattr(jablotron.JA80CentralUnit, "read_settings", fail)
    monkeypatch.setattr(jablotron.JA80CentralUnit, "initialize", initialize)

    async def add():
        with pytest.raises(RuntimeError):
            await config_flow.async_step_user(USER_INPUT)

    _run(add)
    assert [port.closed for port in ports] == [True]


def test_silent_usb_cable_does_not_keep_a_thread_blocked(tmp_path, monkeypatch):
    # Closing a device does not wake up a read() that is waiting in another thread. With the setup being
    # retried, every attempt would leave one more blocked thread in Home Assistant's pool.
    fifo = str(tmp_path / "hidraw")
    os.mkfifo(fifo)
    monkeypatch.setattr(jablotron, "HID_READ_TIMEOUT_SECONDS", 0.05)
    monkeypatch.setattr(jablotron.JA80CentralUnit, "INITIAL_STATE_TIMEOUT_SECONDS", 0.1)
    reader_done = threading.Event()

    async def scenario():
        unit = jablotron.JA80CentralUnit(None, {**CONFIG, CABLE_MODEL: CABLE_MODEL_JA82T}, {})

        async def connect():
            unit._connection._connection = open(fifo, "r+b", 0)

        unit._connection.connect = connect
        with pytest.raises(asyncio.TimeoutError):
            await unit.initialize()

    def run():
        asyncio.run(scenario())  # waits for the threads of its executor
        reader_done.set()

    threading.Thread(target=run, daemon=True).start()
    if not reader_done.wait(5):
        with open(fifo, "wb", 0) as wake_up:  # let the blocked thread go, or pytest cannot exit
            wake_up.write(b"\x00")
        pytest.fail("the reader thread is still blocked")

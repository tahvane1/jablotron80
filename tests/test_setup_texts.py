"""Changing the texts of the keypads."""

import time

import pytest

import custom_components.jablotron80.programming.session as session
from custom_components.jablotron80.programming.texts import KeypadTexts, TextNotPossible, encode, write_frame
from setup_panel_sim import DISARMED, SimulatedPanel, rec
from test_setup_api import Connection, api, short_waits  # noqa: F401
from test_setup_values import SERVICE_KEYS, _scenario


def test_frame_of_a_text():
    assert write_frame(5, b"KITCHEN") == bytes.fromhex("EC 60 05 4B 49 54 43 48 45 4E 00 21 FF")
    assert write_frame(720, b"HOME") == bytes.fromhex("EC 67 14 48 4F 4D 45 00 4F FF")


def test_characters_and_length():
    assert encode("Hall 1", "") == b"Hall 1"
    assert encode("HALL\\xc8", "") == b"HALL\xc8"  # as it was shown after reading
    assert encode("A" * 16, "") and encode("A" * 20, "B" * 20)  # as long as the old one is surely possible
    for text, old in (("", "A"), ("  ", "A"), ("ŽLUTÝ", "A"), ("A" * 17, "A"), ("A\nB", "A"), ("A\\xff", "A"), ("A\\x00", "A")):
        with pytest.raises(TextNotPossible):
            encode(text, old)


def test_own_frames_are_no_answers():
    texts = KeypadTexts()
    for frame in (write_frame(5, b"KITCHEN"), rec(0xEC, 0x40, 0x0C, 3)):
        texts.feed(frame)
    assert (texts.received, texts.texts, texts.unrecognised, texts.ended) == (0, {}, [], False)


async def _read(t, api):  # noqa: F811
    await t.setup.read_texts()
    return t.setup.texts.read_at.isoformat()


async def _write(t, api, read_at, texts):  # noqa: F811
    connection = Connection()
    message = {
        "id": 1,
        "type": "jablotron80/setup/set_texts",
        "entry_id": "a",
        "read_at": read_at,
        "texts": [{"id": number, "text": text} for number, text in texts.items()],
    }
    await api.ws_set_texts(t.hass, connection, message)
    return connection


@pytest.mark.parametrize("echo", [False, True])
def test_texts_are_written_in_service_mode_and_checked(api, echo, caplog):  # noqa: F811
    panel = SimulatedPanel()
    panel.echo_frames = echo

    async def scenario(t):
        read_at = await _read(t, api)
        start = len(panel.writes)
        answer = (await _write(t, api, read_at, {1: "COOK", 720: "Villa 7"})).result
        assert answer["results"] == {"1": "saved", "720": "saved"} and answer["problem"] is None
        assert panel.written_texts == [1, 720] and panel.state == DISARMED
        keys = [key for key in panel.writes[start:] if key != 0xEC]
        assert keys == [*SERVICE_KEYS, 0x8E]
        shown = {item["id"]: item["text"] for item in answer["texts"]["texts"]}
        assert shown == {1: "COOK", 2: "HALL\\xc8", 307: "ANNA", 720: "Villa 7"}
        assert answer["texts"]["read_at"] != read_at
        assert t.unit._connection.record_listener is None

    _scenario(api, panel, scenario)
    assert not [r for r in caplog.records if r.levelname in ("WARNING", "ERROR")]


@pytest.mark.parametrize(
    "texts, code",
    [({1: ""}, "text_not_possible"), ({3: "NEW"}, "text_not_possible"), ({1: "A" * 17}, "text_not_possible")],
)
def test_impossible_texts_are_not_sent(api, texts, code):  # noqa: F811
    panel = SimulatedPanel()

    async def scenario(t):
        read_at = await _read(t, api)
        before = len(panel.writes)
        connection = await _write(t, api, read_at, texts)
        assert connection.error[0] == code and len(panel.writes) == before

    _scenario(api, panel, scenario)


def test_outdated_page_and_changed_panel(api):  # noqa: F811
    panel = SimulatedPanel()

    async def scenario(t):
        read_at = await _read(t, api)
        assert (await _write(t, api, "yesterday", {1: "COOK"})).error[0] == "outdated"
        panel.texts[0] = (1, b"STAIRS")
        assert (await _write(t, api, read_at, {1: "COOK"})).error[0] == "changed_meanwhile"
        assert panel.written_texts == [] and panel.state == DISARMED
        # the page gets the new values, and the next try works
        assert t.setup.texts.texts[1] == "STAIRS" and t.setup.texts.texts[307] == "ANNA"
        answer = (await _write(t, api, t.setup.texts.read_at.isoformat(), {1: "COOK"})).result
        assert answer["results"] == {"1": "saved"}

    _scenario(api, panel, scenario)


def test_refused_text_stops_the_rest(api, caplog):  # noqa: F811
    panel = SimulatedPanel()
    panel.text_answers = {2: 4}

    async def scenario(t):
        answer = (await _write(t, api, await _read(t, api), {1: "COOK", 2: "HALL", 720: "VILLA"})).result
        assert answer["results"] == {"1": "saved", "2": "not_saved", "720": "not_sent"}
        assert "refused" in answer["problem"] and panel.state == DISARMED

    _scenario(api, panel, scenario)
    assert "text 2" in caplog.text and "04" in caplog.text


def test_missing_answer_is_checked_by_reading(api, monkeypatch):  # noqa: F811
    monkeypatch.setattr(session, "TEXT_ANSWER_TIMEOUT", 0.2)
    panel = SimulatedPanel()
    panel.text_answers = {1: None}

    async def scenario(t):
        answer = (await _write(t, api, await _read(t, api), {1: "COOK", 720: "VILLA"})).result
        assert answer["results"] == {"1": "not_saved", "720": "not_sent"}
        assert "did not confirm" in answer["problem"]

    _scenario(api, panel, scenario)


def test_other_changed_texts_are_named(api):  # noqa: F811
    panel = SimulatedPanel()

    def reset_others(number):
        panel.texts = [(n, text if n == number else b"DEVICE") for n, text in panel.texts]

    panel.on_text = reset_others

    async def scenario(t):
        answer = (await _write(t, api, await _read(t, api), {1: "COOK"})).result
        assert answer["results"] == {"1": "saved"} and "2, 307, 720" in answer["problem"]

    _scenario(api, panel, scenario)


def test_key_press_of_somebody_else_stops_the_writing(api):  # noqa: F811
    panel = SimulatedPanel()

    async def scenario(t):
        read_at = await _read(t, api)

        def press(number):
            t.unit._connection._last_keypad_activity = time.monotonic() - 100

        panel.on_text = press
        answer = (await _write(t, api, read_at, {1: "COOK", 720: "VILLA"})).result
        assert answer["results"] == {"1": "saved", "720": "not_sent"} and "keypad" in answer["problem"]
        assert panel.written_texts == [1] and panel.state == DISARMED

    _scenario(api, panel, scenario)


def test_key_press_instead_of_an_answer_is_named(api, monkeypatch):  # noqa: F811
    monkeypatch.setattr(session, "TEXT_ANSWER_TIMEOUT", 0.3)
    panel = SimulatedPanel()
    panel.text_answers = {1: None}

    async def scenario(t):
        read_at = await _read(t, api)
        panel.on_text = lambda number: setattr(t.unit._connection, "_last_keypad_activity", time.monotonic() - 100)
        answer = (await _write(t, api, read_at, {1: "COOK", 720: "VILLA"})).result
        assert answer["results"] == {"1": "not_saved", "720": "not_sent"} and "keypad" in answer["problem"]

    _scenario(api, panel, scenario)


def test_texts_that_arrive_no_more_are_unknown(api, monkeypatch):  # noqa: F811
    monkeypatch.setattr(session, "TEXT_TIMEOUT", 0.2)
    panel = SimulatedPanel()

    async def scenario(t):
        read_at = await _read(t, api)
        original = panel.write
        panel.on_text = lambda number: setattr(
            panel, "write", lambda data: original(data) if len(data) == 1 else panel.writes.append(data[0])
        )
        answer = (await _write(t, api, read_at, {1: "COOK"})).result
        assert answer["results"] == {"1": "unknown"} and "did not send" in answer["problem"]
        assert panel.state == DISARMED

    _scenario(api, panel, scenario)

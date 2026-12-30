"""Changing the texts of the keypads."""

import time

import pytest

import custom_components.jablotron80.programming.session as session
from custom_components.jablotron80.programming.texts import KeypadTexts, TextNotPossible, decode, encode, write_frame
from setup_panel_sim import DISARMED, SimulatedPanel, rec
from test_setup_api import Connection, api, short_waits  # noqa: F401
from test_setup_values import SERVICE_KEYS, _scenario


def test_frame_of_a_text():
    assert write_frame(5, b"KITCHEN") == bytes.fromhex("EC 60 05 4B 49 54 43 48 45 4E 00 21 FF")
    assert write_frame(720, b"HOME") == bytes.fromhex("EC 67 14 48 4F 4D 45 00 4F FF")


def test_characters_and_length():
    assert encode("Hall 1", "") == b"Hall 1"
    assert encode("A" * 16, "") and encode("A" * 20, "B" * 20)  # as long as the old one is surely possible
    for text, old in (("", "A"), ("  ", "A"), ("Я" * 17, "A"), ("🏠", "A"), ("Ā", "A"), ("A" * 17, "A"), ("A\nB", "A"), ("A\\xff", "A"), ("A\\x00", "A")):
        with pytest.raises(TextNotPossible):
            encode(text, old)


@pytest.mark.parametrize(
    "text, data",
    [
        ("ДОМ", "18 08 14 18 08 1E 18 08 1C"),  # U+0414, U+041E, U+041C
        ("Код я", "18 08 1A 18 08 3E 18 08 34 20 18 08 4F"),
        ("ŽLUTÝ", "12 7D 4C 55 54 11 5D"),
        ("ΚΩΔ", "17 1A 17 29 17 14"),
        ("5 €", "35 20 18 41 2C"),
    ],
)
def test_other_letters(text, data):
    assert encode(text, "") == bytes.fromhex(data)
    assert decode(bytes.fromhex(data) + b"\0") == text
    texts = KeypadTexts()
    texts.feed(rec(0xEC, 0x27, 20, *bytes.fromhex(data), 0))
    assert texts.texts == {720: text}


def test_length_counts_letters_and_accents_can_be_apart():
    assert len(encode("Я" * 16, "")) == 48
    assert encode("И\u0306", "") == encode("Й", "")


def test_bytes_that_are_no_text():
    assert decode(b"HALL\xc8") == "HALL\\xc8"
    assert decode(b"A\x18\x08") == "A\\x18\\x08" and decode(b"A\x12") == "A\\x12" and decode(b"\x10\x41B") == "\\x10AB"
    assert decode(b"\x12\x00B") == "ĀB"  # a zero inside a letter does not end the text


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
        answer = (await _write(t, api, read_at, {1: "КУХНЯ", 720: "Villa 7"})).result
        assert answer["results"] == {"1": "saved", "720": "saved"} and answer["problem"] is None
        assert panel.written_texts == [1, 720] and panel.state == DISARMED
        keys = [key for key in panel.writes[start:] if key != 0xEC]
        assert keys == [*SERVICE_KEYS, 0x8E]
        shown = {item["id"]: item["text"] for item in answer["texts"]["texts"]}
        assert shown == {1: "КУХНЯ", 2: "HALL\\xc8", 307: "ANNA", 720: "Villa 7"}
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
        assert answer["results"] == {"1": "unknown"} and "No device sent" in answer["problem"]
        assert panel.state == DISARMED

    _scenario(api, panel, scenario)


def _silent(panel, first=10**6):
    """The panel does not answer the first requests for texts."""
    original, frames = panel.write, []

    def write(data):
        if len(data) == 1:
            return original(data)
        panel.writes.append(data[0])
        frames.append(bytes(data))
        if data[0] == 0xE8:
            panel.queue.append(rec(0xE5, 0x0B, 0x12, 0x34, 0, 0))
        elif len(frames) > first:
            original(data)

    panel.write = write
    return frames


def test_lost_request_is_repeated(api, monkeypatch):  # noqa: F811
    monkeypatch.setattr(session, "TEXT_TIMEOUT", 0.2)
    panel = SimulatedPanel()
    _silent(panel, first=2)

    async def scenario(t):
        assert (await t.setup.read_texts()).texts[1] == "KITCHEN"
        assert t.setup.texts.missing == [] and not t.setup.texts.blind

    _scenario(api, panel, scenario)


def test_texts_of_a_silent_panel_go_to_the_keypads(api, monkeypatch, caplog):  # noqa: F811
    monkeypatch.setattr(session, "TEXT_TIMEOUT", 0.2)
    monkeypatch.setattr(session, "KEYPAD_QUIET", 0.1)
    panel = SimulatedPanel()
    frames = _silent(panel)

    async def scenario(t):
        with pytest.raises(session.SetupError) as error:
            await t.setup.read_texts()
        assert error.value.code == "no_texts" and panel.state == DISARMED
        connection = Connection()
        await api.ws_get(t.hass, connection, {"id": 1, "type": "x"})
        texts = connection.result["texts"]
        assert texts["blind"] and {5, 307, 526, 720} <= {item["id"] for item in texts["texts"]}
        assert all(item["text"] == "" for item in texts["texts"])
        frames.clear()
        start = len(panel.writes)
        answer = (await _write(t, api, texts["read_at"], {5: "КУХНЯ", 720: "HOME"})).result
        assert answer["results"] == {"5": "sent", "720": "sent"} and answer["problem"] is None
        kitchen, home = write_frame(5, encode("КУХНЯ", "")), write_frame(720, b"HOME")
        assert frames == [bytes.fromhex("E80D22FF"), kitchen, kitchen, home, home]
        assert [key for key in panel.writes[start:] if key < 0x90] == [*SERVICE_KEYS, 0x8E]
        shown = {item["id"]: item["text"] for item in answer["texts"]["texts"]}
        assert shown[5] == "КУХНЯ" and shown[526] == ""

    _scenario(api, panel, scenario)
    assert "No keypad texts in maintenance mode" in caplog.text and "0b 12 34" in caplog.text
    assert "No keypad texts in service mode" in caplog.text and "Send keypad text not" not in caplog.text


async def _read_page(t, api):  # noqa: F811
    connection = Connection()
    await api.ws_read(t.hass, connection, {"id": 1, "type": "x", "entry_id": "a"})
    assert connection.error is None and connection.result["snapshot"]["settings"]
    return connection.result["texts"]


@pytest.fixture
def stored(api, monkeypatch):  # noqa: F811
    """The data of the entry."""
    data = {"password": "1234"}

    async def store_config(hass, entry, change):
        new = change(dict(data))
        data.clear()
        data.update(new)

    monkeypatch.setattr(api, "store_config", store_config)
    return data


def _with_entry(t):
    t.hass.config_entries.async_get_entry = lambda entry_id: object()


def test_first_reading_finds_out_that_the_panel_is_silent(api, stored, monkeypatch):  # noqa: F811
    monkeypatch.setattr(session, "TEXT_TIMEOUT", 0.1)
    monkeypatch.setattr(session, "KEYPAD_QUIET", 0.1)
    panel = SimulatedPanel()
    frames = _silent(panel)

    async def scenario(t):
        _with_entry(t)
        texts = await _read_page(t, api)
        assert texts["blind"] and all(item["text"] == "" for item in texts["texts"])
        assert stored["keypad_texts"] == {} and SERVICE_KEYS[2] not in panel.writes[:3], "without service mode"
        await _write(t, api, texts["read_at"], {720: "ДОМ"})
        assert stored["keypad_texts"] == {"720": "ДОМ"}

        # after a restart
        t.setup.texts, t.setup.snapshot = None, None
        frames.clear()
        texts = await _read_page(t, api)
        assert frames == [], "not asked again"
        assert {item["id"]: item["text"] for item in texts["texts"]}[720] == "ДОМ"

        # the panel answers after all
        del panel.write
        answer = Connection()
        await api.ws_read_texts(t.hass, answer, {"id": 1, "type": "x", "entry_id": "a"})
        assert not answer.result["texts"]["blind"] and "keypad_texts" not in stored

    _scenario(api, panel, scenario)


@pytest.mark.parametrize("kinds, asked", [
    ([0x12], False), ([0x0F, 0x12], False), ([], True), ([0x12, 0x0C], True), ([0x0D], True), ([0x11], True),
])  # fmt: skip
@pytest.mark.parametrize("unasked", [False, True])
def test_only_a_communicator_is_asked_for_texts(api, stored, monkeypatch, kinds, asked, unasked):  # noqa: F811
    """The devices tell who they are when the panel enters the mode, or only after a question."""
    monkeypatch.setattr(session, "TEXT_TIMEOUT", 0.1)
    panel = SimulatedPanel()
    original, frames = panel.write, []
    identities = [rec(0xE5, kind, 0x21, 0x18, 0x01) for kind in kinds]
    if unasked:
        panel.dump = [*identities, *panel.dump]

    def write(data):
        if len(data) > 1:
            frames.append(bytes(data))
        original(data)
        if data == bytes.fromhex("E80D22FF"):
            panel.queue.extend(identities)

    panel.write = write

    async def scenario(t):
        _with_entry(t)
        texts = await _read_page(t, api)
        assert any(frame[0] == 0xEC for frame in frames) is asked and texts["blind"] is not asked
        assert ("keypad_texts" in stored) is not asked
        # the button asks in any case
        await api.ws_read_texts(t.hass, Connection(), {"id": 1, "type": "x", "entry_id": "a"})
        assert any(frame[0] == 0xEC for frame in frames) and not t.setup.texts.blind

    _scenario(api, panel, scenario)


def test_first_reading_brings_the_texts_of_the_panel(api, stored):  # noqa: F811
    panel = SimulatedPanel()

    async def scenario(t):
        _with_entry(t)
        texts = await _read_page(t, api)
        assert {item["id"]: item["text"] for item in texts["texts"]}[1] == "KITCHEN" and not texts["blind"]
        assert panel.writes.count(0xEC) == 8 and "keypad_texts" not in stored
        await _read_page(t, api)
        assert panel.writes.count(0xEC) == 8, "only the first time"

    _scenario(api, panel, scenario)


def test_leaving_the_mode_at_a_keypad_does_not_make_the_panel_silent(api, stored, monkeypatch):  # noqa: F811
    monkeypatch.setattr(session, "TEXT_TIMEOUT", 0.1)
    monkeypatch.setattr(session, "LEAVE_TIMEOUT", 0.3)
    panel = SimulatedPanel()
    _silent(panel)
    silent = panel.write

    def write(data):
        silent(data)
        if len(data) > 1:
            panel.state = DISARMED

    panel.write = write

    async def scenario(t):
        _with_entry(t)
        assert await _read_page(t, api) is None and "keypad_texts" not in stored

    _scenario(api, panel, scenario)


def test_keys_are_never_counted():
    texts = KeypadTexts()
    for record in (b"\x81\xff", b"\xa1\xff", b""):
        texts.feed(record)
    assert dict(texts.others) == {"a1": 1}

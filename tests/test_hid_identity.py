"""Unit tests for resolving the JA-82T HID node by USB ID (hid_identity.py).

The resolver reads ``/sys/class/hidraw/hidrawN/device/uevent`` and matches the
``HID_ID=<bus>:<vendor>:<product>`` line against USB 16d6:0007. These tests feed
it a fake tree, including malformed and foreign entries, because sysfs content is
input the integration does not control.
"""

import shutil
import threading
from unittest.mock import Mock

import pytest

import custom_components.jablotron80.jablotron as jablotron
from custom_components.jablotron80 import hid_identity
from custom_components.jablotron80.const import CABLE_MODEL_JA82T

JA82T = "DRIVER=hid-generic\nHID_ID=0003:000016D6:00000007\nHID_NAME=JA-82T\n"
QEMU_TABLET = "DRIVER=hid-generic\nHID_ID=0003:00000627:00000001\nHID_NAME=QEMU QEMU USB Tablet\n"


@pytest.fixture
def sysfs(tmp_path, monkeypatch):
    root = tmp_path / "class_hidraw"
    root.mkdir()
    monkeypatch.setattr(hid_identity, "SYSFS_HIDRAW_ROOT", str(root))
    monkeypatch.setattr(hid_identity, "DEV_ROOT", "/dev")

    def layout(**nodes):
        for child in root.iterdir():
            shutil.rmtree(child)
        for name, uevent in nodes.items():
            device = root / name / "device"
            device.mkdir(parents=True)
            (device / "uevent").write_text(uevent, encoding="latin-1", newline="")

    layout.root = root
    return layout


def test_matches_usb_id_not_number(sysfs):
    sysfs(hidraw0=JA82T, hidraw1=QEMU_TABLET)
    assert hid_identity.find_ja82t_nodes() == ["/dev/hidraw0"]
    assert hid_identity.resolve_ja82t_node("/dev/hidraw1") == ("/dev/hidraw0", ["/dev/hidraw0"])


def test_configured_node_wins_when_it_is_the_cable(sysfs):
    sysfs(hidraw0=QEMU_TABLET, hidraw1=JA82T)
    assert hid_identity.resolve_ja82t_node("/dev/hidraw1") == ("/dev/hidraw1", ["/dev/hidraw1"])


def test_qemu_tablet_is_never_chosen(sysfs):
    sysfs(hidraw1=QEMU_TABLET)
    assert hid_identity.resolve_ja82t_node("/dev/hidraw1") == (None, [])


def test_no_hidraw_devices(sysfs):
    """The class directory is readable but empty: nothing to open."""
    sysfs()
    assert hid_identity.find_ja82t_nodes() == []
    assert hid_identity.resolve_ja82t_node("/dev/hidraw1") == (None, [])


def test_unreadable_sysfs_keeps_the_configured_path(sysfs, monkeypatch):
    """Without a readable class directory nothing can be identified, which is
    different from "read, and no cable": the configured path is used as before."""
    monkeypatch.setattr(hid_identity, "SYSFS_HIDRAW_ROOT", str(sysfs.root / "does-not-exist"))
    assert hid_identity.find_ja82t_nodes() is None
    assert hid_identity.resolve_ja82t_node("/dev/hidraw1") == ("/dev/hidraw1", None)


def test_two_cables_configured_one_among_them(sysfs):
    sysfs(hidraw0=JA82T, hidraw1=JA82T)
    node, found = hid_identity.resolve_ja82t_node("/dev/hidraw1")
    assert node == "/dev/hidraw1"
    assert found == ["/dev/hidraw0", "/dev/hidraw1"]


def test_two_cables_configured_neither_is_ambiguous(sysfs):
    sysfs(hidraw0=JA82T, hidraw2=JA82T, hidraw1=QEMU_TABLET)
    assert hid_identity.resolve_ja82t_node("/dev/hidraw1") == (None, ["/dev/hidraw0", "/dev/hidraw2"])


def test_configured_path_that_is_not_a_hidraw_node(sysfs):
    """A configured udev symlink is never a sysfs node name; one cable still resolves."""
    sysfs(hidraw3=JA82T)
    assert hid_identity.resolve_ja82t_node("/dev/jablotron") == ("/dev/hidraw3", ["/dev/hidraw3"])


@pytest.mark.parametrize(
    "uevent",
    [
        "HID_ID=0003:000016d6:00000007\n",  # lower-case hex
        "HID_ID=0003:000016D6:00000007\r\n",  # CRLF
        "  HID_ID=0003:000016D6:00000007  \n",  # surrounding whitespace
        "HID_NAME=JA-82T\nHID_ID=0003:000016D6:00000007",  # no trailing newline, not first line
    ],
)
def test_tolerated_spellings(sysfs, uevent):
    sysfs(hidraw0=uevent)
    assert hid_identity.find_ja82t_nodes() == ["/dev/hidraw0"]


@pytest.mark.parametrize(
    "uevent",
    [
        "",  # empty file
        "DRIVER=hid-generic\nHID_NAME=JA-82T\n",  # no HID_ID line
        "HID_ID=\n",  # empty value
        "HID_ID=0003:000016D6\n",  # missing field
        "HID_ID=0003:000016D6:00000007:0000\n",  # extra field
        "HID_ID=zzzz:000016D6:00000007\n",  # not hex
        "HID_ID=0005:000016D6:00000007\n",  # same IDs on Bluetooth, not USB
        "HID_ID=0003:000016D6:00000008\n",  # wrong product
        "HID_ID 0003:000016D6:00000007\n",  # no '='
        "\xffHID_ID=0003:000016D6:00000007\n",  # non-ASCII byte glued to the key
        # Spellings Python's int(x, 16) would accept, but the kernel never writes
        # ("%04X:%08X:%08X"); found in a manual probe, so the parser is strict.
        "HID_ID=+0003:+00016D6:+0000007\n",
        "HID_ID=0_03:0000_16D6:0000_007\n",
        "HID_ID=0x03:0x0016D6:0x000007\n",
        "HID_ID=3:16D6:7\n",  # unpadded
        "HID_ID=0003:000016D6:00000007\x00\n",  # trailing NUL
    ],
)
def test_foreign_or_malformed_uevent_is_ignored(sysfs, uevent):
    """Nothing about such an entry identifies the cable; it must not match, and
    it must not stop the real cable from being found."""
    sysfs(hidraw0=uevent, hidraw5=JA82T)
    assert hid_identity.find_ja82t_nodes() == ["/dev/hidraw5"]


def test_unreadable_uevent_is_ignored(sysfs):
    sysfs(hidraw5=JA82T)
    (sysfs.root / "hidraw0" / "device" / "uevent").mkdir(parents=True)  # a directory: open() fails
    assert hid_identity.find_ja82t_nodes() == ["/dev/hidraw5"]


def test_entry_without_device_link_is_ignored(sysfs):
    sysfs(hidraw5=JA82T)
    (sysfs.root / "hidraw0").mkdir()
    assert hid_identity.find_ja82t_nodes() == ["/dev/hidraw5"]


def test_non_hidraw_entries_are_ignored(sysfs):
    sysfs(hidraw5=JA82T, input7=JA82T)
    assert hid_identity.find_ja82t_nodes() == ["/dev/hidraw5"]


def test_resolution_runs_off_the_event_loop(event_loop_for_setters, sysfs, monkeypatch):
    """Reading sysfs is blocking file I/O. Home Assistant flags that on its event
    loop, so connect() must hand it to an executor thread."""
    sysfs(hidraw1=JA82T)
    threads = []
    real = hid_identity.resolve_ja82t_node

    def spy(configured):
        threads.append(threading.get_ident())
        return real(configured)

    monkeypatch.setattr(hid_identity, "resolve_ja82t_node", spy)
    monkeypatch.setattr(jablotron, "open", lambda *a, **k: Mock(), raising=False)
    conn = jablotron.JablotronConnection.factory(CABLE_MODEL_JA82T, "/dev/hidraw1")

    event_loop_for_setters.run_until_complete(conn.connect())

    assert len(threads) == 1
    assert threads[0] != threading.get_ident()

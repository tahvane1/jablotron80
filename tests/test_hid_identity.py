"""Unit tests for resolving the JA-82T HID node by USB ID (hid_identity.py).

The resolver reads ``/sys/class/hidraw/hidrawN/device/uevent`` and matches the
``HID_ID=<bus>:<vendor>:<product>`` line against USB 16d6:0007, then matches
paths to cables by device number (``/sys/class/hidraw/hidrawN/dev`` against the
node's st_rdev). These tests feed it a fake tree, including malformed and
foreign entries, because sysfs content is input the integration does not
control. Character devices cannot be created without root, so the device number
behind a path comes from a table here; ``node_device_number`` itself is tested
against real files and, on Linux, a real character device.
"""

import errno
import os
import shutil
import threading
from unittest.mock import Mock

import pytest

import custom_components.jablotron80.jablotron as jablotron
from custom_components.jablotron80 import hid_identity
from custom_components.jablotron80.const import CABLE_MODEL_JA82T

JA82T = "DRIVER=hid-generic\nHID_ID=0003:000016D6:00000007\nHID_NAME=JA-82T\n"
QEMU_TABLET = "DRIVER=hid-generic\nHID_ID=0003:00000627:00000001\nHID_NAME=QEMU QEMU USB Tablet\n"
HIDRAW_MAJOR = 243


class FakeHost:
    """A fake /sys/class/hidraw tree plus the device number behind each path."""

    def __init__(self, root, monkeypatch):
        self.root = root
        self.devices = {}
        monkeypatch.setattr(
            hid_identity, "node_device_number", lambda path: self.devices.get(path), raising=False
        )

    @staticmethod
    def number(name):
        return HIDRAW_MAJOR, int(name[len("hidraw") :])

    def __call__(self, **nodes):
        """Replace the tree. Every hidrawN gets dev 243:N and a node /dev/hidrawN."""
        for child in self.root.iterdir():
            shutil.rmtree(child)
        self.devices.clear()
        for name, uevent in nodes.items():
            device = self.root / name / "device"
            device.mkdir(parents=True)
            (device / "uevent").write_text(uevent, encoding="latin-1", newline="")
            if name.startswith("hidraw"):
                (self.root / name / "dev").write_text("%d:%d\n" % self.number(name))
                self.devices[f"/dev/{name}"] = self.number(name)

    def alias(self, path, name):
        """``path`` is the device of sysfs entry ``name``: a symlink, or a node a
        container got under another name."""
        self.devices[path] = self.number(name)

    def hide(self, name):
        """No node of that name here, as in a container that maps only some."""
        del self.devices[f"/dev/{name}"]


@pytest.fixture
def host(tmp_path, monkeypatch):
    root = tmp_path / "class_hidraw"
    root.mkdir()
    monkeypatch.setattr(hid_identity, "SYSFS_HIDRAW_ROOT", str(root))
    monkeypatch.setattr(hid_identity, "DEV_ROOT", "/dev")
    return FakeHost(root, monkeypatch)


def _found_names():
    return [node for node, _ in hid_identity.find_ja82t_nodes()]


def test_matches_usb_id_not_number(host):
    host(hidraw0=JA82T, hidraw1=QEMU_TABLET)
    assert hid_identity.find_ja82t_nodes() == [("/dev/hidraw0", (HIDRAW_MAJOR, 0))]
    assert hid_identity.resolve_ja82t_node("/dev/hidraw1") == ("/dev/hidraw0", ["/dev/hidraw0"])


def test_configured_node_wins_when_it_is_the_cable(host):
    host(hidraw0=QEMU_TABLET, hidraw1=JA82T)
    assert hid_identity.resolve_ja82t_node("/dev/hidraw1") == ("/dev/hidraw1", ["/dev/hidraw1"])


def test_qemu_tablet_is_never_chosen(host):
    host(hidraw1=QEMU_TABLET)
    assert hid_identity.resolve_ja82t_node("/dev/hidraw1") == (None, [])


def test_no_hidraw_devices(host):
    """The class directory is readable but empty: nothing to open."""
    host()
    assert hid_identity.find_ja82t_nodes() == []
    assert hid_identity.resolve_ja82t_node("/dev/hidraw1") == (None, [])


def test_unreadable_sysfs_keeps_the_configured_path(host, monkeypatch):
    """Without a readable class directory nothing can be identified, which is
    different from "read, and no cable": the configured path is used as before."""
    monkeypatch.setattr(hid_identity, "SYSFS_HIDRAW_ROOT", str(host.root / "does-not-exist"))
    assert hid_identity.find_ja82t_nodes() is None
    assert hid_identity.resolve_ja82t_node("/dev/hidraw1") == ("/dev/hidraw1", None)


def test_two_cables_configured_one_among_them(host):
    host(hidraw0=JA82T, hidraw1=JA82T)
    assert hid_identity.resolve_ja82t_node("/dev/hidraw1") == (
        "/dev/hidraw1",
        ["/dev/hidraw0", "/dev/hidraw1"],
    )


def test_two_cables_configured_neither_is_ambiguous(host):
    host(hidraw0=JA82T, hidraw2=JA82T, hidraw1=QEMU_TABLET)
    assert hid_identity.resolve_ja82t_node("/dev/hidraw1") == (None, ["/dev/hidraw0", "/dev/hidraw2"])


def test_symlink_to_the_cable_is_kept(host):
    """A udev symlink that points at the cable is the cable: it is opened as
    configured, not swapped for the kernel name."""
    host(hidraw3=JA82T)
    host.alias("/dev/jablotron", "hidraw3")
    assert hid_identity.resolve_ja82t_node("/dev/jablotron") == ("/dev/jablotron", ["/dev/hidraw3"])


def test_container_mapping_under_another_name_is_kept(host):
    """Docker ``--device /dev/hidraw3:/dev/hidraw0``: sysfs shows the host's
    hidraw3, the container has only /dev/hidraw0. Following the kernel name
    would open a node that does not exist here."""
    host(hidraw3=JA82T)
    host.hide("hidraw3")
    host.alias("/dev/hidraw0", "hidraw3")
    assert hid_identity.resolve_ja82t_node("/dev/hidraw0") == ("/dev/hidraw0", ["/dev/hidraw3"])


def test_container_mapping_gone_stale_is_not_opened(host):
    """The host renumbered: the container's /dev/hidraw0 is now the host's
    tablet, and the cable's node is not mapped in. Nothing here is the cable."""
    host(hidraw2=JA82T, hidraw3=QEMU_TABLET)
    host.hide("hidraw2")
    host.hide("hidraw3")
    host.alias("/dev/hidraw0", "hidraw3")
    assert hid_identity.resolve_ja82t_node("/dev/hidraw0") == (None, ["/dev/hidraw2"])


def test_node_with_the_cables_name_but_another_device_is_not_trusted(host):
    host(hidraw0=JA82T, hidraw1=QEMU_TABLET)
    host.devices["/dev/hidraw0"] = (HIDRAW_MAJOR, 9)
    assert hid_identity.resolve_ja82t_node("/dev/hidraw1") == (None, ["/dev/hidraw0"])


@pytest.mark.parametrize(
    "dev",
    [None, "", "243", "243:", ":0", "a:b", "243:0:1", "-1:0", "243:0x1", "243:1e3", "243 0", "243:0\x00"],
)
def test_unreadable_cable_device_number_keeps_the_configured_path(host, dev):
    """A cable whose device number cannot be read cannot be matched to any path,
    so nothing can be verified: the configured path is used as before."""
    host(hidraw1=JA82T)
    dev_file = host.root / "hidraw1" / "dev"
    if dev is None:
        dev_file.unlink()
    else:
        dev_file.write_text(dev, encoding="latin-1", newline="")
    assert hid_identity.resolve_ja82t_node("/dev/hidraw7") == ("/dev/hidraw7", None)


@pytest.mark.parametrize(
    "uevent",
    [
        "HID_ID=0003:000016d6:00000007\n",  # lower-case hex
        "HID_ID=0003:000016D6:00000007\r\n",  # CRLF
        "  HID_ID=0003:000016D6:00000007  \n",  # surrounding whitespace
        "HID_NAME=JA-82T\nHID_ID=0003:000016D6:00000007",  # no trailing newline, not first line
    ],
)
def test_tolerated_spellings(host, uevent):
    host(hidraw0=uevent)
    assert _found_names() == ["/dev/hidraw0"]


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
def test_foreign_or_malformed_uevent_is_ignored(host, uevent):
    """Nothing about such an entry identifies the cable; it must not match, and
    it must not stop the real cable from being found."""
    host(hidraw0=uevent, hidraw5=JA82T)
    assert _found_names() == ["/dev/hidraw5"]


def _uevent_is_a_directory(entry):
    """open() fails with something other than "not found", on every platform."""
    (entry / "device" / "uevent").unlink()
    (entry / "device" / "uevent").mkdir()


def _device_is_masked(entry):
    """As in a container that hides /sys/devices: the entry is listed, but what
    it links to is not there, so open() reports "not found"."""
    shutil.rmtree(entry / "device")


@pytest.mark.parametrize("lock", [_uevent_is_a_directory, _device_is_masked])
@pytest.mark.parametrize("locked", [["hidraw0", "hidraw1"], ["hidraw0"], ["hidraw1"]])
def test_listed_but_unreadable_entry_keeps_the_configured_path(host, lock, locked):
    """A device that is listed but cannot be read may or may not be the cable, so
    nothing can be ruled out: the configured path is used as before."""
    host(hidraw0=QEMU_TABLET, hidraw1=JA82T)
    for name in locked:
        lock(host.root / name)
    assert hid_identity.find_ja82t_nodes() is None
    assert hid_identity.resolve_ja82t_node("/dev/hidraw1") == ("/dev/hidraw1", None)


@pytest.mark.skipif(
    os.name != "posix" or os.geteuid() == 0, reason="needs POSIX permissions and a user they apply to"
)
@pytest.mark.parametrize(
    "target, mode",
    [
        ("hidraw1/device/uevent", 0o000),
        ("hidraw1/device", 0o000),
        ("hidraw1/dev", 0o000),
        (".", 0o444),  # entries can be listed, but nothing below can be reached
    ],
)
def test_denied_permission_keeps_the_configured_path(host, target, mode):
    """The same with real permissions instead of a stand-in."""
    host(hidraw0=QEMU_TABLET, hidraw1=JA82T)
    path = host.root / target
    before = path.stat().st_mode
    path.chmod(mode)
    try:
        assert sorted(os.listdir(host.root)) == ["hidraw0", "hidraw1"]
        assert hid_identity.resolve_ja82t_node("/dev/hidraw1") == ("/dev/hidraw1", None)
    finally:
        path.chmod(before)


@pytest.mark.parametrize("last_read", ["uevent", "dev"])
@pytest.mark.parametrize("error", [errno.ENOENT, errno.ENODEV])
def test_cable_unplugged_during_the_scan_does_not_open_the_tablet(host, monkeypatch, last_read, error):
    """The cable goes away after the directory was listed. That is not "cannot be
    read" but "not there": the configured node is the tablet and stays closed."""
    host(hidraw0=JA82T, hidraw1=QEMU_TABLET)
    unplugged = []

    def open_while_unplugging(path, *args, **kwargs):
        if os.path.basename(path) == last_read and "hidraw0" in path:
            shutil.rmtree(host.root / "hidraw0")
            unplugged.append(path)
            raise OSError(error, os.strerror(error), path)
        return open(path, *args, **kwargs)

    monkeypatch.setattr(hid_identity, "open", open_while_unplugging, raising=False)
    assert hid_identity.resolve_ja82t_node("/dev/hidraw1") == (None, [])
    assert len(unplugged) == 1  # it really happened during the scan


def test_non_hidraw_entries_are_ignored(host):
    host(hidraw5=JA82T, input7=JA82T)
    assert _found_names() == ["/dev/hidraw5"]


def test_node_device_number_rejects_what_is_not_a_character_device(tmp_path):
    regular = tmp_path / "regular"
    regular.write_text("x")
    assert hid_identity.node_device_number(str(regular)) is None
    assert hid_identity.node_device_number(str(tmp_path)) is None  # a directory
    assert hid_identity.node_device_number(str(tmp_path / "missing")) is None
    assert hid_identity.node_device_number("/dev/hidraw0\x00") is None  # os.stat raises ValueError


@pytest.mark.skipif(os.name != "posix" or not os.path.exists("/dev/null"), reason="needs a POSIX /dev/null")
def test_node_device_number_reads_a_real_character_device(tmp_path):
    """/dev/null is a character device everywhere on Linux; a symlink to it
    resolves to the same number, which is what makes a udev symlink match."""
    number = hid_identity.node_device_number("/dev/null")
    assert number == (os.major(os.stat("/dev/null").st_rdev), os.minor(os.stat("/dev/null").st_rdev))
    link = tmp_path / "null-link"
    link.symlink_to("/dev/null")
    assert hid_identity.node_device_number(str(link)) == number


def test_resolution_runs_off_the_event_loop(event_loop_for_setters, host, monkeypatch):
    """Reading sysfs is blocking file I/O. Home Assistant flags that on its event
    loop, so connect() must hand it to an executor thread."""
    host(hidraw1=JA82T)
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

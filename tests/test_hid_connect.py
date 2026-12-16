"""JA-82T HID node resolution through the real connection path.

The kernel numbers hidraw nodes in enumeration order. When the host or the VM
running Home Assistant restarts, the JA-82T cable (USB 16d6:0007) can come up as
a different ``/dev/hidrawN`` than the configured one - and the configured node
can then belong to another HID device, such as a VM's virtual QEMU tablet.

These tests drive the production ``JablotronConnectionHID.connect`` (and the
central unit built on it) against a fake ``/sys/class/hidraw`` tree. The ``open``
of the device node is replaced, to record which node would be opened, and so is
the lookup of the device number behind a path, since character devices cannot
be created without root.

They are written to run against unpatched 0.51 as well. There the renumbering
cases fail, because 0.51 opens the configured path verbatim - which is the
problem these tests exist to catch.
"""

import shutil
from unittest.mock import Mock

import pytest

import custom_components.jablotron80.jablotron as jablotron
from custom_components.jablotron80.jablotronHA import JablotronEntity
from custom_components.jablotron80.const import (
    CABLE_MODEL,
    CABLE_MODEL_JA82T,
    CONFIGURATION_PASSWORD,
    CONFIGURATION_SERIAL_PORT,
    DOMAIN,
)

CONFIGURED = "/dev/hidraw1"

JA82T_UEVENT = "DRIVER=hid-generic\nHID_ID=0003:000016D6:00000007\nHID_NAME=JA-82T\n"
QEMU_TABLET_UEVENT = "DRIVER=hid-generic\nHID_ID=0003:00000627:00000001\nHID_NAME=QEMU QEMU USB Tablet\n"

STARTUP_MESSAGE = b"\x00\x00\x01\x01"


class HidEnv:
    """A fake /sys/class/hidraw tree plus a recorder for opened device nodes."""

    def __init__(self, root):
        self.root = root
        self.opened = []
        self.handles = {}
        self.devices = {}

    def layout(self, **nodes):
        """Replace the tree, e.g. ``layout(hidraw0=JA82T_UEVENT, hidraw1=...)``.
        Every hidrawN gets device number 243:N and a node /dev/hidrawN."""
        for child in self.root.iterdir():
            shutil.rmtree(child)
        self.devices.clear()
        for name, uevent in nodes.items():
            device = self.root / name / "device"
            device.mkdir(parents=True)
            (device / "uevent").write_text(uevent)
            number = (243, int(name[len("hidraw") :]))
            (self.root / name / "dev").write_text("%d:%d\n" % number)
            self.devices[f"/dev/{name}"] = number

    def open(self, path, *args, **kwargs):
        self.opened.append(path)
        handle = Mock(name=path)
        self.handles[path] = handle
        return handle


@pytest.fixture
def hid_env(tmp_path, monkeypatch):
    root = tmp_path / "class_hidraw"
    root.mkdir()
    env = HidEnv(root)
    try:
        from custom_components.jablotron80 import hid_identity
    except ImportError:
        # Unpatched 0.51 has no resolver, so there is nothing to point at the tree.
        hid_identity = None
    if hid_identity is not None:
        monkeypatch.setattr(hid_identity, "SYSFS_HIDRAW_ROOT", str(root))
        monkeypatch.setattr(hid_identity, "DEV_ROOT", "/dev")
        # raising=False: earlier revisions of the resolver had no such lookup.
        monkeypatch.setattr(hid_identity, "node_device_number", env.devices.get, raising=False)
    monkeypatch.setattr(jablotron, "open", env.open, raising=False)
    return env


def _hid_connection():
    return jablotron.JablotronConnection.factory(CABLE_MODEL_JA82T, CONFIGURED)


def test_renumbered_cable_is_followed(event_loop_for_setters, hid_env):
    """After a restart the cable enumerated as hidraw0 and the configured hidraw1
    is now the QEMU tablet: the cable is opened, not the tablet."""
    hid_env.layout(hidraw0=JA82T_UEVENT, hidraw1=QEMU_TABLET_UEVENT)
    conn = _hid_connection()

    event_loop_for_setters.run_until_complete(conn.connect())

    assert hid_env.opened == ["/dev/hidraw0"]
    assert conn.is_connected()
    hid_env.handles["/dev/hidraw0"].write.assert_called_once_with(STARTUP_MESSAGE)


def test_tablet_alone_is_never_opened(event_loop_for_setters, hid_env):
    """With the cable absent, the configured node is the QEMU tablet. Nothing is
    opened; the connection stays down so the reconnect loop keeps trying."""
    hid_env.layout(hidraw1=QEMU_TABLET_UEVENT)
    conn = _hid_connection()

    event_loop_for_setters.run_until_complete(conn.connect())

    assert hid_env.opened == []
    assert not conn.is_connected()


def test_correct_configuration_behaves_as_before(event_loop_for_setters, hid_env):
    """When the configured node is the cable, exactly that node is opened."""
    hid_env.layout(hidraw0=QEMU_TABLET_UEVENT, hidraw1=JA82T_UEVENT)
    conn = _hid_connection()

    event_loop_for_setters.run_until_complete(conn.connect())

    assert hid_env.opened == [CONFIGURED]
    assert conn.is_connected()
    hid_env.handles[CONFIGURED].write.assert_called_once_with(STARTUP_MESSAGE)


def test_without_sysfs_the_configured_node_is_opened(event_loop_for_setters, hid_env, monkeypatch):
    """Where /sys/class/hidraw cannot be read, nothing can be identified; the
    configured node is opened exactly as before."""
    try:
        from custom_components.jablotron80 import hid_identity
    except ImportError:
        hid_identity = None
    if hid_identity is not None:
        monkeypatch.setattr(hid_identity, "SYSFS_HIDRAW_ROOT", str(hid_env.root / "does-not-exist"))
    conn = _hid_connection()

    event_loop_for_setters.run_until_complete(conn.connect())

    assert hid_env.opened == [CONFIGURED]
    assert conn.is_connected()


def test_with_unreadable_sysfs_entries_the_configured_node_is_opened(event_loop_for_setters, hid_env):
    """A sandbox that lists /sys/class/hidraw but hides the devices behind it:
    nothing can be identified, and the configured node is opened as before."""
    hid_env.layout(hidraw0=QEMU_TABLET_UEVENT, hidraw1=JA82T_UEVENT)
    for name in ("hidraw0", "hidraw1"):
        shutil.rmtree(hid_env.root / name / "device")
    conn = _hid_connection()

    event_loop_for_setters.run_until_complete(conn.connect())

    assert hid_env.opened == [CONFIGURED]
    assert conn.is_connected()


def test_container_mapping_under_another_name_is_opened(event_loop_for_setters, hid_env):
    """Docker ``--device /dev/hidraw3:/dev/hidraw1``: sysfs shows the host's
    hidraw3, the container has the cable only as the configured /dev/hidraw1.
    That node is opened; the host's name does not exist in the container."""
    hid_env.layout(hidraw3=JA82T_UEVENT)
    del hid_env.devices["/dev/hidraw3"]
    hid_env.devices[CONFIGURED] = (243, 3)
    conn = _hid_connection()

    event_loop_for_setters.run_until_complete(conn.connect())

    assert hid_env.opened == [CONFIGURED]
    assert conn.is_connected()


def test_reconnect_follows_renumbering(event_loop_for_setters, hid_env):
    """The cable re-enumerates while HA runs: the reconnect opens its new node."""
    hid_env.layout(hidraw0=QEMU_TABLET_UEVENT, hidraw1=JA82T_UEVENT)
    conn = _hid_connection()
    event_loop_for_setters.run_until_complete(conn.connect())

    hid_env.layout(hidraw1=QEMU_TABLET_UEVENT, hidraw2=JA82T_UEVENT)
    reconnected = event_loop_for_setters.run_until_complete(conn.reconnect())

    assert reconnected is True
    assert hid_env.opened == [CONFIGURED, "/dev/hidraw2"]
    hid_env.handles[CONFIGURED].close.assert_called_once_with()


def test_identity_stays_on_configured_path(event_loop_for_setters, hid_env):
    """Device and entity identities keep using the configured path, even while a
    different node is opened. Changing them would create new devices/entities."""
    hid_env.layout(hidraw0=JA82T_UEVENT, hidraw1=QEMU_TABLET_UEVENT)
    config = {
        CABLE_MODEL: CABLE_MODEL_JA82T,
        CONFIGURATION_SERIAL_PORT: CONFIGURED,
        CONFIGURATION_PASSWORD: "1234",
    }
    unit = jablotron.JA80CentralUnit(hass=None, config=config, options=None)

    event_loop_for_setters.run_until_complete(unit._connection.connect())

    # Precondition: another node really was opened, so the checks below are not vacuous.
    assert hid_env.opened == ["/dev/hidraw0"]

    assert unit.serial_port == CONFIGURED
    assert unit._connection.device == CONFIGURED

    unit._activate_source(6)
    device = unit.get_device(6)
    entity = JablotronEntity(unit, device)
    assert entity.unique_id == f"{DOMAIN}.{CONFIGURED}.{device.id_part}.{device._id}"
    assert JablotronEntity(unit, None).device_info["identifiers"] == {(DOMAIN, CONFIGURED)}

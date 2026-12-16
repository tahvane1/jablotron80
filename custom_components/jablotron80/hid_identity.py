"""Find the JA-82T cable's HID node by its USB ID instead of its hidraw number.

The kernel numbers hidraw nodes in enumeration order, so ``/dev/hidrawN`` can
change when the host or a VM restarts - for example when a virtual QEMU tablet
enumerates before the cable. The JA-82T has the stable USB ID 16d6:0007.

A path is matched to a cable by device number (major:minor), not by name, so a
symlink or a container that maps the device under another name still counts as
the cable, and a stale name does not.

Only the node that gets opened is resolved here. The configured path stays the
integration's identity: it is the config entry's unique_id and part of every
device identifier and entity unique_id (``JA80CentralUnit.serial_port``), so it
must not change when the node does.
"""

import os
import re
import stat
from typing import List, Optional, Tuple

JA82T_USB_VENDOR_ID = 0x16D6
JA82T_USB_PRODUCT_ID = 0x0007
_BUS_USB = 0x0003

# Read at call time, so tests can point them at a fake tree.
SYSFS_HIDRAW_ROOT = "/sys/class/hidraw"
DEV_ROOT = "/dev"

# The kernel writes HID_ID as "%04X:%08X:%08X". Match exactly that, so lenient
# int() spellings such as "+0003", "0_003" or "0x3" are not taken as an ID.
_HID_ID_VALUE = re.compile(r"([0-9A-Fa-f]{4}):([0-9A-Fa-f]{8}):([0-9A-Fa-f]{8})")
# A sysfs "dev" file holds "major:minor" in decimal.
_DEV_VALUE = re.compile(r"([0-9]{1,10}):([0-9]{1,10})")

DeviceNumber = Tuple[int, int]


def _hid_id(uevent_path: str) -> Optional[Tuple[int, int, int]]:
    """(bus, vendor, product) from a hidraw device's uevent file, or None if it
    holds no valid ID. Raises OSError when the file cannot be read."""
    with open(uevent_path, encoding="ascii", errors="replace") as uevent:
        for line in uevent:
            key, _, value = line.strip().partition("=")
            if key == "HID_ID":
                match = _HID_ID_VALUE.fullmatch(value)
                if match is None:
                    return None
                bus, vendor, product = match.groups()
                return int(bus, 16), int(vendor, 16), int(product, 16)
    return None


def _sysfs_device_number(dev_path: str) -> Optional[DeviceNumber]:
    """(major, minor) from a sysfs ``dev`` file, or None if it holds no valid
    number. Raises OSError when the file cannot be read."""
    with open(dev_path, encoding="ascii", errors="replace") as dev:
        match = _DEV_VALUE.fullmatch(dev.read().strip())
    if match is None:
        return None
    return int(match.group(1)), int(match.group(2))


def node_device_number(path: str) -> Optional[DeviceNumber]:
    """(major, minor) of the character device at ``path``, following symlinks.

    None when the path does not exist, cannot be examined or is not a character
    device. ValueError covers paths Python refuses outright, such as one with a
    NUL byte; the configured path is user input.
    """
    try:
        info = os.stat(path)
    except (OSError, ValueError):
        return None
    if not stat.S_ISCHR(info.st_mode):
        return None
    return os.major(info.st_rdev), os.minor(info.st_rdev)


def find_ja82t_nodes() -> Optional[List[Tuple[str, DeviceNumber]]]:
    """Every hidraw node whose device reports the JA-82T's USB ID, with its
    device number from sysfs.

    None when sysfs cannot be read completely: the hidraw class directory, a
    listed device's ID, or a cable's device number. Any device could then be the
    cable - distinct from an empty list, where all was read and none is.
    """
    wanted = (_BUS_USB, JA82T_USB_VENDOR_ID, JA82T_USB_PRODUCT_ID)
    cables = []
    unreadable = set()
    try:
        for name in sorted(os.listdir(SYSFS_HIDRAW_ROOT)):
            if not name.startswith("hidraw"):
                continue
            try:
                if _hid_id(os.path.join(SYSFS_HIDRAW_ROOT, name, "device", "uevent")) != wanted:
                    continue
                number = _sysfs_device_number(os.path.join(SYSFS_HIDRAW_ROOT, name, "dev"))
            except OSError:
                number = None
            if number is None:
                unreadable.add(name)
            else:
                cables.append((f"{DEV_ROOT}/{name}", number))
        # The error code does not tell a device unplugged during the scan from one
        # that is hidden here (both can be "not found"); still being listed does.
        if unreadable and unreadable.intersection(os.listdir(SYSFS_HIDRAW_ROOT)):
            return None
    except OSError:
        return None
    return cables


def resolve_ja82t_node(configured: str) -> Tuple[Optional[str], Optional[List[str]]]:
    """The path to open for the configured path, plus every JA-82T node in sysfs
    (None if sysfs cannot be read completely).

    The configured path wins whenever its device is a JA-82T - by its own name,
    through a symlink, or mapped under another name into a container - so a
    correct configuration behaves exactly as before. Otherwise a single JA-82T
    whose node is present here is followed to wherever it enumerated. With none
    or several there is no safe choice, and None is returned rather than opening
    some other HID device.

    Where sysfs cannot be read completely, nothing can be ruled out, and the
    configured path is used unchanged, as before this resolver existed.
    """
    cables = find_ja82t_nodes()
    if cables is None:
        return configured, None
    found = [node for node, _ in cables]
    if node_device_number(configured) in [number for _, number in cables]:
        return configured, found
    present = [node for node, number in cables if node_device_number(node) == number]
    if len(present) == 1:
        return present[0], found
    return None, found

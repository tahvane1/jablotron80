"""Find the JA-82T cable's HID node by its USB ID instead of its hidraw number.

The kernel numbers hidraw nodes in enumeration order, so ``/dev/hidrawN`` can
change when the host or a VM restarts - for example when a virtual QEMU tablet
enumerates before the cable. The JA-82T has the stable USB ID 16d6:0007.

Only the node that gets opened is resolved here. The configured path stays the
integration's identity: it is the config entry's unique_id and part of every
device identifier and entity unique_id (``JA80CentralUnit.serial_port``), so it
must not change when the node does.
"""

import os
import re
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


def _hid_id(uevent_path: str) -> Optional[Tuple[int, int, int]]:
    """(bus, vendor, product) from a hidraw device's uevent file, or None."""
    try:
        with open(uevent_path, encoding="ascii", errors="replace") as uevent:
            for line in uevent:
                key, _, value = line.strip().partition("=")
                if key == "HID_ID":
                    match = _HID_ID_VALUE.fullmatch(value)
                    if match is None:
                        return None
                    bus, vendor, product = match.groups()
                    return int(bus, 16), int(vendor, 16), int(product, 16)
    except OSError:
        return None
    return None


def find_ja82t_nodes() -> Optional[List[str]]:
    """Every hidraw node whose device reports the JA-82T's USB ID.

    None when the hidraw class directory cannot be read at all, so nothing can be
    identified - distinct from an empty list, where it was read and holds no cable.
    """
    try:
        names = os.listdir(SYSFS_HIDRAW_ROOT)
    except OSError:
        return None
    wanted = (_BUS_USB, JA82T_USB_VENDOR_ID, JA82T_USB_PRODUCT_ID)
    return [
        f"{DEV_ROOT}/{name}"
        for name in sorted(names)
        if name.startswith("hidraw")
        and _hid_id(os.path.join(SYSFS_HIDRAW_ROOT, name, "device", "uevent")) == wanted
    ]


def resolve_ja82t_node(configured: str) -> Tuple[Optional[str], Optional[List[str]]]:
    """The node to open for the configured path, plus every JA-82T node found.

    The configured node wins whenever it is a JA-82T, so a correct configuration
    behaves exactly as before. Otherwise a single JA-82T is followed to wherever
    it enumerated. With none or several there is no safe choice, and None is
    returned rather than opening some other HID device.

    Without a readable hidraw class directory nothing can be identified; then the
    configured path is used unchanged, as before this resolver existed.
    """
    nodes = find_ja82t_nodes()
    if nodes is None:
        return configured, None
    if configured in nodes:
        return configured, nodes
    if len(nodes) == 1:
        return nodes[0], nodes
    return None, nodes

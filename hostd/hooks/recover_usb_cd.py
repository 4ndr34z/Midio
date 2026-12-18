#!/usr/bin/env python3
"""Sikker VBUS-kaldstart av Raspberry Pi 4 USB-hub når et optisk USB/PATA CD-drev har frosset etter over-current."""

from __future__ import annotations

import fcntl
import os
import struct
import sys
import time
from pathlib import Path

_USBDEVFS_CONTROL = 0xC0185500


def _has_usb_storage_bridge() -> bool:
    usb_root = Path("/sys/bus/usb/devices")
    if not usb_root.is_dir():
        return False
    for entry in usb_root.iterdir():
        if ":" in entry.name:
            # Sjekk USB Mass Storage interface class (08)
            cls_file = entry / "bInterfaceClass"
            if cls_file.is_file():
                try:
                    if cls_file.read_text(encoding="utf-8").strip() == "08":
                        return True
                except OSError:
                    pass
    return False


def main() -> int:
    if os.geteuid() != 0:
        return 1
    if not _has_usb_storage_bridge():
        return 0

    hubs: list[tuple[str, tuple[int, ...]]] = []
    # Raspberry Pi 4 VIA Labs USB 2.0 hub (1-1) + companion USB 3.0 root hub (usb2) deler VBUS-bryter
    for sys_hub in ("/sys/bus/usb/devices/1-1", "/sys/bus/usb/devices/usb2"):
        p = Path(sys_hub)
        if (p / "busnum").is_file() and (p / "devnum").is_file():
            try:
                bus = int((p / "busnum").read_text(encoding="utf-8").strip())
                dev = int((p / "devnum").read_text(encoding="utf-8").strip())
                dev_node = f"/dev/bus/usb/{bus:03d}/{dev:03d}"
                if os.path.exists(dev_node):
                    hubs.append((dev_node, (1, 2, 3, 4)))
            except (OSError, ValueError):
                continue

    if not hubs:
        return 1

    fds: list[tuple[int, tuple[int, ...]]] = []
    for path, ports in hubs:
        try:
            fds.append((os.open(path, os.O_RDWR), ports))
        except OSError:
            pass

    if not fds:
        return 1

    for fd, ports in fds:
        for port in ports:
            try:
                fcntl.ioctl(fd, _USBDEVFS_CONTROL, struct.pack("BBHHHLP", 0x23, 0x01, 8, port, 0, 5000, 0))
            except OSError:
                pass

    time.sleep(2.8)

    for fd, ports in fds:
        for port in ports:
            try:
                fcntl.ioctl(fd, _USBDEVFS_CONTROL, struct.pack("BBHHHLP", 0x23, 0x03, 8, port, 0, 5000, 0))
            except OSError:
                pass
        try:
            os.close(fd)
        except OSError:
            pass

    for _ in range(18):
        time.sleep(0.35)
        if any(Path(c).exists() for c in ("/dev/sr0", "/dev/sr1", "/dev/sr2")):
            return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())

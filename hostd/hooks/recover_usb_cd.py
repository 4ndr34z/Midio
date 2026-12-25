#!/usr/bin/env python3
"""Sikker VBUS-kaldstart av Raspberry Pi 4 USB-hub når et optisk USB/PATA CD-drev har frosset etter over-current."""

from __future__ import annotations

import ctypes
import fcntl
import mmap
import os
import struct
import sys
import time
from pathlib import Path

_USBDEVFS_CONTROL = 0xC0185500


def _quiet_optical_speed(dev_path: str, rate_kb: int = 2077) -> None:
    """Låser optisk USB CD/DVD-drev til ~1.5x (2077 kB/s) rett etter VBUS-reset så 24x spin-up ikke gir ny over-current."""

    class _SgIoHdr(ctypes.Structure):
        _fields_ = [
            ("interface_id", ctypes.c_int),
            ("dxfer_direction", ctypes.c_int),
            ("cmd_len", ctypes.c_ubyte),
            ("mx_sb_len", ctypes.c_ubyte),
            ("iovec_count", ctypes.c_ushort),
            ("dxfer_len", ctypes.c_uint),
            ("dxferp", ctypes.c_void_p),
            ("cmdp", ctypes.c_void_p),
            ("sbp", ctypes.c_void_p),
            ("timeout", ctypes.c_uint),
            ("flags", ctypes.c_uint),
            ("pack_id", ctypes.c_int),
            ("usr_ptr", ctypes.c_void_p),
            ("status", ctypes.c_ubyte),
            ("masked_status", ctypes.c_ubyte),
            ("msg_status", ctypes.c_ubyte),
            ("sb_len_wr", ctypes.c_ubyte),
            ("host_status", ctypes.c_ushort),
            ("driver_status", ctypes.c_ushort),
            ("resid", ctypes.c_int),
            ("duration", ctypes.c_uint),
            ("info", ctypes.c_uint),
        ]

    fd = -1
    mm_buf: mmap.mmap | None = None
    c_desc = None
    try:
        fd = os.open(dev_path, os.O_RDONLY | os.O_NONBLOCK)
        hi_b = (rate_kb >> 8) & 0xFF
        lo_b = rate_kb & 0xFF
        cdb_spd = (ctypes.c_ubyte * 12)(0xBB, 0x00, hi_b, lo_b, 0xFF, 0xFF, 0, 0, 0, 0, 0, 0)
        sense_spd = (ctypes.c_ubyte * 32)()
        hdr_spd = _SgIoHdr()
        hdr_spd.interface_id = ord("S")
        hdr_spd.dxfer_direction = -1
        hdr_spd.cmd_len = 12
        hdr_spd.mx_sb_len = 32
        hdr_spd.cmdp = ctypes.addressof(cdb_spd)
        hdr_spd.sbp = ctypes.addressof(sense_spd)
        hdr_spd.timeout = 3000
        fcntl.ioctl(fd, 0x2285, hdr_spd)

        mm_buf = mmap.mmap(-1, 4096)
        mm_buf[:28] = b"\x00" * 28
        mm_buf[4:28] = struct.pack(">IIIIII", 0, 0x7FFFFFFF, rate_kb, 1000, rate_kb, 1000)
        c_desc = (ctypes.c_ubyte * 28).from_buffer(mm_buf)
        cdb = (ctypes.c_ubyte * 12)(0xB6, 0, 0, 0, 0, 0, 0, 0, 0, 0, 28, 0)
        sense = (ctypes.c_ubyte * 32)()
        hdr = _SgIoHdr()
        hdr.interface_id = ord("S")
        hdr.dxfer_direction = -2
        hdr.cmd_len = 12
        hdr.mx_sb_len = 32
        hdr.dxfer_len = 28
        hdr.dxferp = ctypes.addressof(c_desc)
        hdr.cmdp = ctypes.addressof(cdb)
        hdr.sbp = ctypes.addressof(sense)
        hdr.timeout = 3500
        fcntl.ioctl(fd, 0x2285, hdr)
    except OSError:
        pass
    finally:
        del c_desc
        if mm_buf is not None:
            try:
                mm_buf.close()
            except (OSError, BufferError):
                pass
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass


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
        for cand in ("/dev/sr0", "/dev/sr1", "/dev/sr2"):
            if Path(cand).exists():
                _quiet_optical_speed(cand, rate_kb=2077)
                return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())

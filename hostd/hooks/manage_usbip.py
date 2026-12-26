#!/usr/bin/env python3
"""Privilegert kjerne-, enhets- og Zero Trust brannmur-hook for Midio USB over Ethernet (USB/IP Klient & Tjener).

Kjøres som root:root (0755) via eksakt sudoers-regel fra midio-hostd:
  sudo -n /usr/bin/python3 /opt/midio/hostd/hooks/manage_usbip.py status
  sudo -n /usr/bin/python3 /opt/midio/hostd/hooks/manage_usbip.py list-remote   (JSON på stdin)
  sudo -n /usr/bin/python3 /opt/midio/hostd/hooks/manage_usbip.py apply-server  (JSON på stdin)
  sudo -n /usr/bin/python3 /opt/midio/hostd/hooks/manage_usbip.py attach        (JSON på stdin)
  sudo -n /usr/bin/python3 /opt/midio/hostd/hooks/manage_usbip.py detach        (JSON på stdin)
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
from typing import Any

USBIP_DEFAULT_PORT = 3240
USBIPD_PID_FILE = Path("/run/midio-usbipd.pid")
USBIPD_PORT_FILE = Path("/run/midio-usbipd.port")
NFT_TABLE_NAME = "midio_usbip"

_BUSID_RE = re.compile(r"^[0-9]{1,3}-[0-9]{1,3}(?:\.[0-9]{1,3}){0,6}$")
_HOST_RE = re.compile(r"^[a-zA-Z0-9](?:[a-zA-Z0-9.-]{0,251}[a-zA-Z0-9])?$")
_VID_PID_RE = re.compile(r"^[0-9a-fA-F]{4}:[0-9a-fA-F]{4}$")
_PARSABLE_EXPORT_RE = re.compile(r"busid=([0-9]+-[0-9.]+)#usbid=([0-9a-fA-F]{4}:[0-9a-fA-F]{4})#")
_HUMAN_EXPORT_RE = re.compile(r"^\s*([0-9]+-[0-9.]+)\s*:\s*(.+?)\s*\(([0-9a-fA-F]{4}:[0-9a-fA-F]{4})\)\s*$")
_PORT_HEADER_RE = re.compile(r"^Port\s+(\d+):\s*<([^>]+)>.*?\bat\s+(.+)$", re.IGNORECASE)
_PORT_REMOTE_URL_RE = re.compile(r"usbip://([^/:]+|\[:?[0-9a-fA-F:]+\]):(\d+)/([0-9]+-[0-9.]+)")

_KNOWN_SDR_IDS = frozenset({
    "0bda:2832",
    "0bda:2838",
    "1d50:604b",
    "1d50:6089",
    "1df7:2500",
    "1df7:3000",
    "0403:6001",
})
_INTERNAL_HUB_IDS = frozenset({
    "1d6b:0001",
    "1d6b:0002",
    "1d6b:0003",
    "2109:3431",
})
_CRITICAL_MOUNT_POINTS = frozenset({"/", "/boot", "/boot/firmware", "/var", "/opt", "/usr", "/home"})


def _find_sbin_tool(name: str) -> str:
    found = shutil.which(name)
    if found:
        return found
    for cand in (f"/usr/sbin/{name}", f"/sbin/{name}", f"/usr/bin/{name}", f"/bin/{name}"):
        if Path(cand).is_file():
            return cand
    return ""


USBIP_BIN = _find_sbin_tool("usbip")
USBIPD_BIN = _find_sbin_tool("usbipd")
MODPROBE_BIN = _find_sbin_tool("modprobe")
NFT_BIN = _find_sbin_tool("nft")
IP_BIN = _find_sbin_tool("ip")

_USB_IDS_CACHE: tuple[dict[str, str], dict[str, str]] | None = None


def _run(cmd: list[str], timeout: float = 12.0, input_text: str | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        input=input_text,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def _read_sysfs_str(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""


def _load_usb_ids_db() -> tuple[dict[str, str], dict[str, str]]:
    global _USB_IDS_CACHE
    if _USB_IDS_CACHE is not None:
        return _USB_IDS_CACHE
    vendors: dict[str, str] = {}
    products: dict[str, str] = {}
    for db_path in (Path("/usr/share/misc/usb.ids"), Path("/var/lib/usbutils/usb.ids"), Path("/usr/share/hwdata/usb.ids")):
        if not db_path.is_file():
            continue
        cur_vid = ""
        try:
            with db_path.open("r", encoding="utf-8", errors="ignore") as fh:
                for line in fh:
                    if not line or line.startswith("#"):
                        continue
                    if line.startswith("\t\t"):
                        continue
                    if line.startswith("\t") and cur_vid:
                        parts = line[1:].strip().split(None, 1)
                        if len(parts) == 2 and len(parts[0]) == 4:
                            products[f"{cur_vid}:{parts[0].lower()}"] = parts[1].strip()
                    elif not line[0].isspace():
                        parts = line.strip().split(None, 1)
                        if len(parts) == 2 and len(parts[0]) == 4 and all(c in "0123456789abcdefABCDEF" for c in parts[0]):
                            cur_vid = parts[0].lower()
                            vendors[cur_vid] = parts[1].strip()
                        else:
                            cur_vid = ""
            break
        except OSError:
            continue
    _USB_IDS_CACHE = (vendors, products)
    return _USB_IDS_CACHE


def _host_ipv6_enabled() -> bool:
    if not Path("/proc/net/if_inet6").is_file():
        return False
    dis = Path("/proc/sys/net/ipv6/conf/all/disable_ipv6")
    if dis.is_file() and _read_sysfs_str(dis) == "1":
        return False
    return True


def _get_local_host_ips() -> set[str]:
    ips: set[str] = {"127.0.0.1", "::1"}
    if IP_BIN:
        res = _run([IP_BIN, "-j", "addr", "show"], timeout=3.0)
        if res.returncode == 0 and res.stdout.strip():
            try:
                for iface in json.loads(res.stdout):
                    for ai in iface.get("addr_info") or []:
                        loc = str(ai.get("local") or "").strip()
                        if loc:
                            ips.add(loc.lower())
            except (ValueError, TypeError):
                pass
    return ips


def _get_protected_usb_realpaths() -> dict[str, str]:
    """Finner sysfs-rotstier for USB-enheter som bærer systemdisk eller aktiv nettverksforbindelse."""
    protected_roots: dict[str, str] = {}

    # 1. Beskytt USB-lagringsenheter som holder /, /boot, /var, /opt osv.
    try:
        mounts_txt = Path("/proc/mounts").read_text(encoding="utf-8", errors="ignore")
    except OSError:
        mounts_txt = ""
    for ln in mounts_txt.splitlines():
        parts = ln.split()
        if len(parts) < 2:
            continue
        dev_src, mnt_pt = parts[0], parts[1]
        if mnt_pt not in _CRITICAL_MOUNT_POINTS or not dev_src.startswith("/dev/"):
            continue
        blk_name = Path(dev_src).name
        sys_blk = Path("/sys/class/block") / blk_name
        if sys_blk.exists():
            try:
                protected_roots[os.path.realpath(sys_blk)] = f"System-/oppstartsdisk ({mnt_pt})"
            except OSError:
                pass

    # 2. Beskytt aktive USB-nettverkskort (standardrute, Hotspot ap0 eller aktiv IP-link)
    default_ifaces: set[str] = set()
    if IP_BIN:
        r_def = _run([IP_BIN, "route", "show", "default"], timeout=2.5)
        for tok_line in (r_def.stdout or "").splitlines():
            toks = tok_line.split()
            if "dev" in toks:
                idx = toks.index("dev")
                if idx + 1 < len(toks):
                    default_ifaces.add(toks[idx + 1])

    net_base = Path("/sys/class/net")
    if net_base.is_dir():
        for net_entry in net_base.iterdir():
            ifname = net_entry.name
            dev_link = net_entry / "device"
            if not dev_link.exists():
                continue
            oper = _read_sysfs_str(net_entry / "operstate").lower()
            is_ap = ifname.startswith("ap") or "hotspot" in ifname
            if ifname in default_ifaces or is_ap or oper == "up":
                try:
                    rp = os.path.realpath(dev_link)
                    reason = "Aktivt 5 GHz Hotspot-kort" if is_ap else f"Aktiv nettverksforbindelse ({ifname})"
                    protected_roots[rp] = reason
                except OSError:
                    pass

    return protected_roots


def _classify_usb_device(dev_dir: Path, vid_pid: str, b_dev_class: str, iface_classes: set[str], product_lbl: str) -> str:
    vp_low = vid_pid.lower()
    prod_low = product_lbl.lower()

    # Sjekk fysisk optisk CD/DVD-drev (SCSI type == 5 eller sr* blokkenhet)
    for scsi_type in dev_dir.glob("*/host*/target*/*/type"):
        if _read_sysfs_str(scsi_type) == "5":
            return "cd_dvd"
    if list(dev_dir.glob("*/host*/target*/*/block/sr*")) or any(w in prod_low for w in ("dvd", "cd-rom", "cdrw", "dvdrw", "blu-ray", "optical")):
        if "08" in iface_classes or b_dev_class == "08":
            return "cd_dvd"

    if vp_low in _KNOWN_SDR_IDS or any(w in prod_low for w in ("rtl2838", "rtl2832", "rtl-sdr", "dab", "airspy", "sdrplay")):
        return "sdr"
    if "01" in iface_classes or b_dev_class == "01":
        return "audio"
    if "08" in iface_classes or b_dev_class == "08":
        return "storage"
    if iface_classes & {"02", "0a", "e0"} or b_dev_class in {"02", "e0"}:
        return "network"
    if "03" in iface_classes or b_dev_class == "03":
        return "hid"
    if list(dev_dir.glob("*/*/ttyUSB*")) or list(dev_dir.glob("*/tty/ttyACM*")) or any(w in prod_low for w in ("zigbee", "conbee", "sonoff", "cp210", "ch340", "ft232")):
        return "serial"
    return "other"


def list_local_usb_devices() -> list[dict[str, Any]]:
    """Lister alle lokale fysiske USB-enheter på denne boksen (ekskluderer huber og vhci_hcd virtuelle importer)."""
    sys_usb = Path("/sys/bus/usb/devices")
    if not sys_usb.is_dir():
        return []

    vendors_db, products_db = _load_usb_ids_db()
    protected_paths = _get_protected_usb_realpaths()
    devices: list[dict[str, Any]] = []

    for entry in sorted(sys_usb.iterdir(), key=lambda p: p.name):
        busid = entry.name
        if not _BUSID_RE.match(busid):
            continue
        try:
            real_dev = os.path.realpath(entry)
        except OSError:
            continue
        # Ekskluder fjerntilkoblede virtuelle vhci_hcd-porter fra lokal eksportliste!
        if "/vhci_hcd" in real_dev:
            continue

        vid = _read_sysfs_str(entry / "idVendor").lower()
        pid = _read_sysfs_str(entry / "idProduct").lower()
        if len(vid) != 4 or len(pid) != 4:
            continue
        vid_pid = f"{vid}:{pid}"
        b_class = _read_sysfs_str(entry / "bDeviceClass").lower()
        if b_class == "09" or vid_pid in _INTERNAL_HUB_IDS:
            continue

        iface_classes: set[str] = set()
        has_hub_iface = False
        for sub in entry.glob(f"{busid}:*"):
            ic = _read_sysfs_str(sub / "bInterfaceClass").lower()
            if ic:
                iface_classes.add(ic)
            if ic == "09":
                has_hub_iface = True
        if has_hub_iface and len(iface_classes) == 1:
            continue

        manufacturer = _read_sysfs_str(entry / "manufacturer") or vendors_db.get(vid, "")
        product = _read_sysfs_str(entry / "product") or products_db.get(vid_pid, "")
        serial = _read_sysfs_str(entry / "serial")
        speed_raw = _read_sysfs_str(entry / "speed")
        try:
            speed_mbps = float(speed_raw) if speed_raw else 0.0
        except ValueError:
            speed_mbps = 0.0

        driver_link = entry / "driver"
        driver_name = ""
        if driver_link.is_symlink():
            try:
                driver_name = Path(os.readlink(driver_link)).name
            except OSError:
                driver_name = ""

        label_parts = [p for p in (manufacturer, product) if p]
        if manufacturer and product and product.lower().startswith(manufacturer.lower()):
            label = product
        elif label_parts:
            label = " ".join(label_parts)
        else:
            label = f"USB-enhet ({vid_pid})"

        category = _classify_usb_device(entry, vid_pid, b_class, iface_classes, label)

        protected = False
        protect_reason = ""
        prefix = real_dev.rstrip("/") + "/"
        for prot_rp, reason in protected_paths.items():
            if prot_rp == real_dev or prot_rp.startswith(prefix):
                protected = True
                protect_reason = reason
                break

        devices.append({
            "busid": busid,
            "vid_pid": vid_pid,
            "manufacturer": manufacturer,
            "product": product,
            "label": label[:110],
            "serial": serial[:64],
            "speed_mbps": int(speed_mbps) if speed_mbps.is_integer() else speed_mbps,
            "category": category,
            "driver": driver_name,
            "exported": driver_name == "usbip-host",
            "protected": protected,
            "protect_reason": protect_reason,
        })

    return devices


def _read_vhci_port_record(port_num: int) -> tuple[str, int, str]:
    """Leser lagret ekstern vert/port/busid fra /var/run/vhci_hcd/port<N> hvis tilgjengelig."""
    for base in (Path("/var/run/vhci_hcd"), Path("/run/vhci_hcd")):
        rec_file = base / f"port{port_num}"
        if rec_file.is_file():
            raw = _read_sysfs_str(rec_file)
            parts = raw.split()
            if len(parts) >= 3:
                try:
                    return parts[0], int(parts[1]), parts[2]
                except ValueError:
                    return parts[0], USBIP_DEFAULT_PORT, parts[2]
    return "", USBIP_DEFAULT_PORT, ""


def list_attached_remote_devices() -> list[dict[str, Any]]:
    """Lister alle fjerntilkoblede USB-enheter som for øyeblikket er montert inn via vhci_hcd."""
    vendors_db, products_db = _load_usb_ids_db()

    # Suppler med `usbip port` dersom modul er lastet
    port_cmd_meta: dict[int, tuple[str, int, str]] = {}
    if USBIP_BIN and Path("/sys/devices/platform/vhci_hcd.0").is_dir():
        res_p = _run([USBIP_BIN, "port"], timeout=3.5)
        cur_p: int | None = None
        for ln in (res_p.stdout or "").splitlines():
            mh = _PORT_HEADER_RE.match(ln.strip())
            if mh:
                cur_p = int(mh.group(1))
                continue
            if cur_p is not None:
                mu = _PORT_REMOTE_URL_RE.search(ln)
                if mu:
                    h_clean = mu.group(1).strip("[]")
                    port_cmd_meta[cur_p] = (h_clean, int(mu.group(2)), mu.group(3))

    attached: list[dict[str, Any]] = []
    sys_plat = Path("/sys/devices/platform")
    if not sys_plat.is_dir():
        return attached

    for vhci_dir in sorted(sys_plat.glob("vhci_hcd.*")):
        status_files = sorted(
            [p for p in vhci_dir.iterdir() if p.is_file() and (p.name == "status" or p.name.startswith("status."))],
            key=lambda p: p.name,
        )
        for sf in status_files:
            txt = _read_sysfs_str(sf)
            for ln in txt.splitlines()[1:]:
                cols = ln.split()
                if len(cols) < 7:
                    continue
                hub_kind, port_s, sta_s, _spd_s, _dev_s, _sock_s, local_busid = cols[:7]
                try:
                    port_num = int(port_s)
                    sta_num = int(sta_s, 10)
                except ValueError:
                    continue
                # VDEV_ST_NULL == 4 betyr ledig port
                if sta_num == 4:
                    continue

                rem_host, rem_port, rem_busid = _read_vhci_port_record(port_num)
                if not rem_host and port_num in port_cmd_meta:
                    rem_host, rem_port, rem_busid = port_cmd_meta[port_num]

                dev_entry = Path("/sys/bus/usb/devices") / local_busid
                vid = _read_sysfs_str(dev_entry / "idVendor").lower() if local_busid != "0-0" else ""
                pid = _read_sysfs_str(dev_entry / "idProduct").lower() if local_busid != "0-0" else ""
                vid_pid = f"{vid}:{pid}" if (len(vid) == 4 and len(pid) == 4) else ""
                manufacturer = _read_sysfs_str(dev_entry / "manufacturer") or vendors_db.get(vid, "")
                product = _read_sysfs_str(dev_entry / "product") or products_db.get(vid_pid, "")
                speed_raw = _read_sysfs_str(dev_entry / "speed") if local_busid != "0-0" else ""
                try:
                    speed_mbps = int(float(speed_raw)) if speed_raw else (5000 if hub_kind == "ss" else 480)
                except ValueError:
                    speed_mbps = 480

                if manufacturer and product and product.lower().startswith(manufacturer.lower()):
                    label = product
                elif manufacturer or product:
                    label = " ".join(p for p in (manufacturer, product) if p)
                elif vid_pid:
                    label = f"USB/IP-enhet ({vid_pid})"
                else:
                    label = f"Ekstern USB-enhet ({rem_busid or f'port {port_num}'})"

                iface_classes: set[str] = set()
                b_class = _read_sysfs_str(dev_entry / "bDeviceClass").lower() if dev_entry.is_dir() else ""
                if dev_entry.is_dir():
                    for sub in dev_entry.glob(f"{local_busid}:*"):
                        ic = _read_sysfs_str(sub / "bInterfaceClass").lower()
                        if ic:
                            iface_classes.add(ic)
                category = _classify_usb_device(dev_entry, vid_pid, b_class, iface_classes, label) if dev_entry.is_dir() else "other"

                attached.append({
                    "port": port_num,
                    "hub": hub_kind,
                    "state": "connected" if sta_num == 6 else "connecting",
                    "local_busid": "" if local_busid == "0-0" else local_busid,
                    "remote_host": rem_host,
                    "remote_port": rem_port,
                    "remote_busid": rem_busid,
                    "vid_pid": vid_pid,
                    "label": label[:110],
                    "speed_mbps": speed_mbps,
                    "category": category,
                })

    return attached


def _validate_busid(raw: str) -> str:
    val = (raw or "").strip()
    if not _BUSID_RE.match(val):
        raise ValueError(f"Ugyldig USB busid: «{val[:32]}».")
    return val


def _validate_port(raw: Any, default: int = USBIP_DEFAULT_PORT) -> int:
    if raw in (None, "", 0):
        return default
    try:
        p = int(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError("TCP-port må være et gyldig heltall.") from exc
    if not (1024 <= p <= 65535):
        raise ValueError("USB/IP TCP-port må være mellom 1024 og 65535 (standard er 3240).")
    return p


def _validate_remote_host(raw: str, forbid_self: bool = True) -> str:
    val = (raw or "").strip()
    if val.startswith("[") and val.endswith("]"):
        val = val[1:-1].strip()
    if not val or any(ord(c) <= 0x20 or ord(c) >= 0x7F for c in val) or val.startswith("-"):
        raise ValueError("Ugyldig vertsnavn eller IP-adresse for USB/IP-tjener.")

    local_ips = _get_local_host_ips() if forbid_self else set()
    try:
        ip_obj = ipaddress.ip_address(val)
        if forbid_self and (ip_obj.is_loopback or ip_obj.is_unspecified or ip_obj.is_multicast or str(ip_obj).lower() in local_ips):
            raise ValueError("Kan ikke koble USB/IP-klienten til boksens egen IP-adresse.")
        return str(ip_obj)
    except ValueError as exc:
        if "egen IP-adresse" in str(exc):
            raise

    if not _HOST_RE.match(val):
        raise ValueError(f"Ugyldig vertsnavn: «{val[:64]}».")
    if forbid_self and val.lower() in {"localhost", "localhost.localdomain", socket.gethostname().lower(), f"{socket.gethostname().split('.')[0].lower()}.local"}:
        raise ValueError("Kan ikke koble USB/IP-klienten til denne boksen selv.")

    if forbid_self:
        try:
            infos = socket.getaddrinfo(val, None, proto=socket.IPPROTO_TCP)
            for info in infos:
                resolved_ip = str(info[4][0]).split("%", 1)[0].lower()
                if resolved_ip in local_ips:
                    raise ValueError("Valgt vert peker til denne Midio-boksen selv.")
        except socket.gaierror:
            pass

    return val


def _validate_allowed_cidrs(raw_list: Any) -> list[str]:
    if not isinstance(raw_list, list):
        return []
    out: list[str] = []
    for item in raw_list[:64]:
        s = str(item or "").strip()
        if not s:
            continue
        net = ipaddress.ip_network(s, strict=False)
        if net.prefixlen == 0:
            raise ValueError("0.0.0.0/0 eller ::/0 er ikke tillatt i USB/IP-hvitelisten av sikkerhetshensyn.")
        norm = str(net)
        if norm not in out:
            out.append(norm)
    return out


def _is_usbipd_running() -> tuple[bool, int]:
    port = USBIP_DEFAULT_PORT
    if USBIPD_PORT_FILE.is_file():
        try:
            port = int(_read_sysfs_str(USBIPD_PORT_FILE) or str(USBIP_DEFAULT_PORT))
        except ValueError:
            port = USBIP_DEFAULT_PORT

    if USBIPD_PID_FILE.is_file():
        try:
            pid = int(_read_sysfs_str(USBIPD_PID_FILE))
            cmdline_p = Path(f"/proc/{pid}/cmdline")
            if cmdline_p.is_file() and "usbipd" in cmdline_p.read_bytes().decode("utf-8", errors="ignore"):
                return True, port
        except (ValueError, OSError):
            pass

    # Fallback: sjekk om en annen usbipd-prosess kjører
    proc_root = Path("/proc")
    for pdir in proc_root.iterdir():
        if not pdir.name.isdigit():
            continue
        try:
            comm = (pdir / "comm").read_text(encoding="utf-8", errors="ignore").strip()
            if comm == "usbipd":
                return True, port
        except OSError:
            continue
    return False, port


def _stop_usbipd() -> None:
    if USBIPD_PID_FILE.is_file():
        try:
            pid = int(_read_sysfs_str(USBIPD_PID_FILE))
            os.kill(pid, signal.SIGTERM)
            time.sleep(0.15)
        except (ValueError, OSError):
            pass
        try:
            USBIPD_PID_FILE.unlink(missing_ok=True)
        except OSError:
            pass

    for pdir in Path("/proc").iterdir():
        if not pdir.name.isdigit():
            continue
        try:
            if (pdir / "comm").read_text(encoding="utf-8", errors="ignore").strip() == "usbipd":
                os.kill(int(pdir.name), signal.SIGTERM)
        except (ValueError, OSError):
            continue


def _ensure_usbipd_running(tcp_port: int) -> None:
    if not USBIPD_BIN:
        raise RuntimeError("Pakken 'usbip' (usbipd) er ikke installert på systemet.")
    running, active_port = _is_usbipd_running()
    if running and active_port == tcp_port:
        return
    if running:
        _stop_usbipd()
        time.sleep(0.2)

    res = _run([USBIPD_BIN, "-D", "-P", str(USBIPD_PID_FILE), "-t", str(tcp_port)], timeout=5.0)
    if res.returncode != 0:
        err = (res.stderr or res.stdout or "Kunne ikke starte usbipd.").strip()
        raise RuntimeError(err[:240])
    try:
        USBIPD_PORT_FILE.write_text(f"{tcp_port}\n", encoding="utf-8")
    except OSError:
        pass


def _apply_usbip_firewall(server_enabled: bool, tcp_port: int, access_mode: str, allowed_cidrs: list[str]) -> None:
    """Setter opp dedikert Zero Trust nftables-tabell (table inet midio_usbip) uten å berøre andre tabeller."""
    if not NFT_BIN:
        return

    _run([NFT_BIN, "delete", "table", "inet", NFT_TABLE_NAME], timeout=4.0)

    ports_to_guard = sorted({USBIP_DEFAULT_PORT, int(tcp_port)})
    ports_expr = ", ".join(str(p) for p in ports_to_guard)

    if not server_enabled:
        rules = f"""table inet {NFT_TABLE_NAME} {{
    chain input {{
        type filter hook input priority -5; policy accept;
        iif "lo" accept
        tcp dport {{ {ports_expr} }} drop
    }}
}}
"""
        _run([NFT_BIN, "-f", "-"], timeout=5.0, input_text=rules)
        return

    ipv6_ok = _host_ipv6_enabled()
    rule_lines: list[str] = [
        '        iif "lo" accept',
    ]

    if access_mode == "allowlist" and allowed_cidrs:
        v4_nets = [c for c in allowed_cidrs if ":" not in c]
        v6_nets = [c for c in allowed_cidrs if ":" in c] if ipv6_ok else []
        if v4_nets:
            rule_lines.append(f"        tcp dport {tcp_port} ip saddr {{ {', '.join(v4_nets)} }} accept")
        if v6_nets:
            rule_lines.append(f"        tcp dport {tcp_port} ip6 saddr {{ {', '.join(v6_nets)} }} accept")
    else:
        # Standard Zero Trust: Kun privat LAN (RFC1918 + link-local + CGNAT/Tailscale) og aktiv WireGuard-tunnel (midio-wg*)
        rule_lines.append(f'        tcp dport {tcp_port} iifname "midio-wg*" accept')
        rule_lines.append(
            f"        tcp dport {tcp_port} ip saddr {{ 10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16, 169.254.0.0/16, 100.64.0.0/10 }} accept"
        )
        if ipv6_ok:
            rule_lines.append(f"        tcp dport {tcp_port} ip6 saddr {{ fe80::/10, fc00::/7 }} accept")

    rule_lines.append(f"        tcp dport {{ {ports_expr} }} drop")
    joined_rules = "\n".join(rule_lines)
    nft_script = f"""table inet {NFT_TABLE_NAME} {{
    chain input {{
        type filter hook input priority -5; policy accept;
{joined_rules}
    }}
}}
"""
    res = _run([NFT_BIN, "-f", "-"], timeout=5.0, input_text=nft_script)
    if res.returncode != 0:
        raise RuntimeError(f"Kunne ikke oppdatere USB/IP-brannmur: {(res.stderr or res.stdout or '').strip()[:200]}")


def _reprobe_local_driver(busid: str) -> None:
    probe_file = Path("/sys/bus/usb/drivers_probe")
    if probe_file.is_file():
        try:
            probe_file.write_text(busid, encoding="utf-8")
        except OSError:
            pass


def _cmd_status() -> dict[str, Any]:
    installed = bool(USBIP_BIN and USBIPD_BIN)
    daemon_running, active_port = _is_usbipd_running()
    vhci_loaded = Path("/sys/devices/platform/vhci_hcd.0").is_dir()
    host_mod_loaded = Path("/sys/bus/usb/drivers/usbip-host").is_dir()
    fw_active = False
    if NFT_BIN:
        fw_res = _run([NFT_BIN, "list", "table", "inet", NFT_TABLE_NAME], timeout=2.5)
        fw_active = fw_res.returncode == 0

    return {
        "ok": True,
        "installed": installed,
        "daemon_running": daemon_running,
        "daemon_port": active_port,
        "vhci_loaded": vhci_loaded,
        "usbip_host_loaded": host_mod_loaded,
        "firewall_active": fw_active,
        "local_devices": list_local_usb_devices(),
        "attached_devices": list_attached_remote_devices(),
    }


def _cmd_apply_server(payload: dict[str, Any]) -> dict[str, Any]:
    if not USBIP_BIN or not USBIPD_BIN:
        return {"ok": False, "error": "Pakken 'usbip' mangler på systemet. Kjør systemoppdatering eller apt install usbip."}

    server_enabled = bool(payload.get("server_enabled", False))
    tcp_port = _validate_port(payload.get("tcp_port"), default=USBIP_DEFAULT_PORT)
    access_mode = str(payload.get("access_mode") or "lan_wg").strip().lower()
    if access_mode not in {"lan_wg", "allowlist"}:
        access_mode = "lan_wg"
    allowed_cidrs = _validate_allowed_cidrs(payload.get("allowed_cidrs") or [])
    if access_mode == "allowlist" and not allowed_cidrs:
        raise ValueError("Velg minst én gyldig IP-adresse eller CIDR i hvitelisten, eller bruk «Lokalnett & WireGuard».")

    raw_busids = payload.get("exported_busids")
    desired_busids: list[str] = []
    if isinstance(raw_busids, list):
        for b in raw_busids[:32]:
            vb = _validate_busid(str(b))
            if vb not in desired_busids:
                desired_busids.append(vb)

    local_devs = {d["busid"]: d for d in list_local_usb_devices()}
    errors: list[str] = []

    if not server_enabled:
        for busid, d in local_devs.items():
            if d.get("exported"):
                _run([USBIP_BIN, "unbind", "-b", busid], timeout=5.0)
                _reprobe_local_driver(busid)
        _stop_usbipd()
        _apply_usbip_firewall(False, tcp_port, access_mode, allowed_cidrs)
        return {**_cmd_status(), "warnings": errors}

    if MODPROBE_BIN:
        _run([MODPROBE_BIN, "usbip-core"], timeout=4.0)
        _run([MODPROBE_BIN, "usbip-host"], timeout=4.0)

    _apply_usbip_firewall(True, tcp_port, access_mode, allowed_cidrs)
    _ensure_usbipd_running(tcp_port)

    # Fjern eksport på enheter som ikke lenger skal deles
    for busid, d in local_devs.items():
        if d.get("exported") and busid not in desired_busids:
            _run([USBIP_BIN, "unbind", "-b", busid], timeout=5.0)
            _reprobe_local_driver(busid)

    # Eksporter valgte enheter (med strengt sikkerhetsvern mot systemdisk og aktivt nettverkskort)
    for busid in desired_busids:
        dev_info = local_devs.get(busid)
        if not dev_info:
            continue
        if dev_info.get("protected"):
            errors.append(f"Blokkerte eksport av {dev_info['label']} ({busid}): {dev_info.get('protect_reason')}.")
            continue
        if dev_info.get("exported"):
            continue
        r_bind = _run([USBIP_BIN, "bind", "-b", busid], timeout=6.0)
        if r_bind.returncode != 0:
            msg = (r_bind.stderr or r_bind.stdout or "ukjent feil").strip()
            if "already bound" not in msg.lower():
                errors.append(f"Kunne ikke dele {busid}: {msg[:140]}")

    return {**_cmd_status(), "warnings": errors}


def _cmd_list_remote(payload: dict[str, Any]) -> dict[str, Any]:
    if not USBIP_BIN:
        return {"ok": False, "error": "Pakken 'usbip' er ikke installert på systemet."}
    host = _validate_remote_host(str(payload.get("host") or ""), forbid_self=bool(payload.get("forbid_self", True)))
    port = _validate_port(payload.get("port"), default=USBIP_DEFAULT_PORT)

    # Rask TCP-sjekk (2.2s) så utilgjengelige verter aldri henger
    try:
        with socket.create_connection((host, port), timeout=2.2):
            pass
    except OSError as exc:
        return {"ok": False, "error": f"Ingen svar fra USB/IP-tjener på {host}:{port} ({exc.__class__.__name__})."}

    vendors_db, products_db = _load_usb_ids_db()
    res_human = _run([USBIP_BIN, "--tcp-port", str(port), "list", "-r", host], timeout=6.0)
    res_parsable = _run([USBIP_BIN, "--tcp-port", str(port), "list", "-p", "-r", host], timeout=6.0)

    human_labels: dict[str, tuple[str, str]] = {}
    for ln in (res_human.stdout or "").splitlines():
        mh = _HUMAN_EXPORT_RE.match(ln)
        if mh:
            human_labels[mh.group(1).strip()] = (mh.group(2).strip(), mh.group(3).lower())

    exports: list[dict[str, Any]] = []
    seen_busids: set[str] = set()
    for ln in (res_parsable.stdout or "").splitlines():
        mp = _PARSABLE_EXPORT_RE.search(ln)
        if not mp:
            continue
        busid = mp.group(1).strip()
        vid_pid = mp.group(2).lower()
        if busid in seen_busids:
            continue
        seen_busids.add(busid)
        vid, pid = vid_pid.split(":", 1)
        lbl = human_labels.get(busid, ("", ""))[0]
        if not lbl or lbl.lower().startswith("unknown"):
            v_nm = vendors_db.get(vid, "")
            p_nm = products_db.get(vid_pid, "")
            lbl = " ".join(x for x in (v_nm, p_nm) if x) or f"USB-enhet ({vid_pid})"
        cat = _classify_usb_device(Path("/nonexistent"), vid_pid, "", set(), lbl)
        exports.append({
            "host": host,
            "port": port,
            "busid": busid,
            "vid_pid": vid_pid,
            "label": lbl[:110],
            "category": cat,
        })

    for busid, (lbl, vid_pid) in human_labels.items():
        if busid in seen_busids:
            continue
        seen_busids.add(busid)
        cat = _classify_usb_device(Path("/nonexistent"), vid_pid, "", set(), lbl)
        exports.append({
            "host": host,
            "port": port,
            "busid": busid,
            "vid_pid": vid_pid,
            "label": lbl[:110],
            "category": cat,
        })

    if res_human.returncode != 0 and not exports:
         combined_err = (res_human.stderr or res_human.stdout or "").strip()
         if "no exportable" in combined_err.lower():
             return {"ok": True, "host": host, "port": port, "exports": []}
         if combined_err:
             return {"ok": False, "error": f"Kunne ikke lese delte USB-enheter fra {host}:{port}: {combined_err[:160]}"}

    return {"ok": True, "host": host, "port": port, "exports": exports}


def _cmd_attach(payload: dict[str, Any]) -> dict[str, Any]:
    if not USBIP_BIN:
        return {"ok": False, "error": "Pakken 'usbip' er ikke installert på systemet."}
    host = _validate_remote_host(str(payload.get("host") or ""), forbid_self=True)
    port = _validate_port(payload.get("port"), default=USBIP_DEFAULT_PORT)
    busid = _validate_busid(str(payload.get("busid") or ""))

    if MODPROBE_BIN:
        _run([MODPROBE_BIN, "usbip-core"], timeout=4.0)
        _run([MODPROBE_BIN, "vhci-hcd"], timeout=4.0)

    # Sjekk om samme (host, port, busid) allerede er koblet til
    for att in list_attached_remote_devices():
        if att.get("remote_host") == host and int(att.get("remote_port") or USBIP_DEFAULT_PORT) == port and att.get("remote_busid") == busid:
            return {**_cmd_status(), "already_attached": True}

    try:
        with socket.create_connection((host, port), timeout=2.5):
            pass
    except OSError as exc:
        return {"ok": False, "error": f"Får ikke kontakt med {host}:{port} ({exc.__class__.__name__})."}

    res = _run([USBIP_BIN, "--tcp-port", str(port), "attach", "-r", host, "-b", busid], timeout=8.0)
    if res.returncode != 0:
        err = (res.stderr or res.stdout or "Tilkobling av ekstern USB-enhet feilet.").strip()
        return {"ok": False, "error": err[:220], **_cmd_status()}

    # Gi kjernen 0.45 s til å opprette USB-enheten slik at navn/kategori er klar med en gang
    time.sleep(0.45)
    return _cmd_status()


def _cmd_detach(payload: dict[str, Any]) -> dict[str, Any]:
    if not USBIP_BIN:
        return {"ok": False, "error": "Pakken 'usbip' er ikke installert på systemet."}

    target_ports: list[int] = []
    if payload.get("port") is not None and str(payload.get("port")).strip() != "":
        try:
            p_num = int(payload["port"])
        except (TypeError, ValueError) as exc:
            raise ValueError("Ugyldig vhci-portnummer.") from exc
        if not (0 <= p_num <= 127):
            raise ValueError("vhci-portnummer må være mellom 0 og 127.")
        target_ports.append(p_num)
    else:
        want_host = str(payload.get("host") or "").strip()
        want_busid = str(payload.get("busid") or "").strip()
        for att in list_attached_remote_devices():
            if want_host and att.get("remote_host") != want_host:
                continue
            if want_busid and att.get("remote_busid") != want_busid:
                continue
            target_ports.append(int(att["port"]))

    for p_num in target_ports:
        _run([USBIP_BIN, "detach", "-p", str(p_num)], timeout=6.0)

    time.sleep(0.2)
    return _cmd_status()


def _read_stdin_json() -> dict[str, Any]:
    raw = sys.stdin.read(65536)
    if not raw or not raw.strip():
        return {}
    loaded = json.loads(raw)
    if not isinstance(loaded, dict):
        raise ValueError("Forventet JSON-objekt på stdin.")
    return loaded


def main() -> int:
    parser = argparse.ArgumentParser(description="Midio USB/IP privileged hook")
    parser.add_argument("action", choices=("status", "list-remote", "apply-server", "attach", "detach"))
    args = parser.parse_args()

    try:
        if args.action == "status":
            out = _cmd_status()
        elif args.action == "list-remote":
            out = _cmd_list_remote(_read_stdin_json())
        elif args.action == "apply-server":
            out = _cmd_apply_server(_read_stdin_json())
        elif args.action == "attach":
            out = _cmd_attach(_read_stdin_json())
        elif args.action == "detach":
            out = _cmd_detach(_read_stdin_json())
        else:
            out = {"ok": False, "error": "Ukjent handling."}
    except ValueError as exc:
        out = {"ok": False, "error": str(exc)}
    except Exception as exc:
        out = {"ok": False, "error": str(exc)[:240]}

    sys.stdout.write(json.dumps(out, ensure_ascii=False) + "\n")
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())

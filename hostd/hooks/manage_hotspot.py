#!/usr/bin/env python3
"""Privilegert nettverks- og Zero Trust brannmur-hook for Midio USB Møteroms-Wi-Fi (5 GHz Hotspot).

Kjøres som root:root (0755) via eksakt sudoers-regel fra midio-hostd:
  sudo -n /usr/bin/python3 /opt/midio/hostd/hooks/manage_hotspot.py status
  sudo -n /usr/bin/python3 /opt/midio/hostd/hooks/manage_hotspot.py apply --ssid <SSID> --isolate <0|1>  (PSK på stdin)
  sudo -n /usr/bin/python3 /opt/midio/hostd/hooks/manage_hotspot.py stop
"""

from __future__ import annotations

import argparse
import configparser
import io
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

NM_CON_NAME = "midio-usb-hotspot"
HOTSPOT_CIDR = "10.42.0.1/24"
HOTSPOT_IP = "10.42.0.1"
HOTSPOT_SUBNET = "10.42.0.0/24"
DNSMASQ_SHARED_CONF = Path("/etc/NetworkManager/dnsmasq-shared.d/midio-hotspot.conf")

_IFACE_RE = re.compile(r"^wl[a-zA-Z0-9_-]{1,20}$")
_SSID_BAD_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")
_FREQ_LINE_RE = re.compile(r"\*\s+(\d+(?:\.\d+)?)\s+MHz\s+\[(\d+)\]\s+\(([^)]+)\)(.*)$")
_CHAN_LINE_RE = re.compile(r"\bchannel\s+(\d+)\s+\((\d+)\s+MHz\)", re.IGNORECASE)

NMCLI_BIN = "/usr/bin/nmcli"
IW_BIN = "/usr/sbin/iw" if Path("/usr/sbin/iw").is_file() else "/usr/bin/iw"
NFT_BIN = "/usr/sbin/nft" if Path("/usr/sbin/nft").is_file() else "/usr/bin/nft"


def _run(cmd: list[str], timeout: float = 12.0, input_text: str | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        input=input_text,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def _read_usb_product_label(dev_real: Path) -> str:
    cur = dev_real
    for _ in range(5):
        prod_file = cur / "product"
        if prod_file.is_file():
            try:
                txt = prod_file.read_text(encoding="utf-8", errors="replace").strip()
                if txt:
                    return txt[:48]
            except OSError:
                pass
        if cur.parent == cur:
            break
        cur = cur.parent
    return "USB Wi-Fi"


def find_usb_wifi_interfaces() -> list[dict[str, Any]]:
    """Finner kun eksterne USB-tilkoblede Wi-Fi-adaptere (rører aldri innebygd SDIO/brcmfmac wlan0)."""
    net_root = Path("/sys/class/net")
    found: list[dict[str, Any]] = []
    if not net_root.is_dir():
        return found

    for entry in sorted(net_root.iterdir(), key=lambda p: p.name):
        iface = entry.name
        if not _IFACE_RE.match(iface):
            continue
        if not (entry / "wireless").is_dir() and not (entry / "phy80211").exists():
            continue
        dev_link = entry / "device"
        if not dev_link.exists():
            continue
        try:
            dev_real_str = os.path.realpath(str(dev_link))
        except OSError:
            continue
        # Sikkerhetsgaranti: MÅ ligge på fysisk USB-buss og aldri være SDIO/MMC
        if "/usb" not in dev_real_str or "/mmc" in dev_real_str:
            continue

        driver_name = ""
        drv_link = dev_link / "driver"
        if drv_link.exists():
            try:
                driver_name = Path(os.path.realpath(str(drv_link))).name
            except OSError:
                driver_name = ""
        if driver_name == "brcmfmac":
            continue

        phy_name = ""
        phy_name_file = entry / "phy80211" / "name"
        if phy_name_file.is_file():
            try:
                phy_name = phy_name_file.read_text(encoding="utf-8").strip()
            except OSError:
                phy_name = ""

        product = _read_usb_product_label(Path(dev_real_str))
        found.append({
            "iface": iface,
            "phy": phy_name,
            "driver": driver_name,
            "product": product,
        })
    return found


def _detect_uplink_channel(exclude_iface: str) -> int:
    if not Path(IW_BIN).is_file():
        return 0
    res = _run([IW_BIN, "dev"], timeout=3.0)
    cur_iface = ""
    for raw in (res.stdout or "").splitlines():
        ln = raw.strip()
        if ln.startswith("Interface "):
            cur_iface = ln.split()[1].strip()
        elif cur_iface and cur_iface != exclude_iface and ln.startswith("channel "):
            m = _CHAN_LINE_RE.search(ln)
            if m:
                return int(m.group(1))
    return 0


def pick_best_ap_band_and_channel(phy_name: str, usb_iface: str) -> tuple[bool, str, int]:
    """Returnerer (ap_supported, nm_band ('a' eller 'bg'), channel)."""
    if not phy_name or not Path(IW_BIN).is_file():
        return True, "bg", 6

    res = _run([IW_BIN, "phy", phy_name, "info"], timeout=4.0)
    info = res.stdout or ""
    ap_supported = "* AP\n" in info or "* AP " in info or "\t\t * AP" in info
    if not ap_supported:
        return False, "bg", 6

    ch_5g: list[int] = []
    ch_2g: list[int] = []
    for raw in info.splitlines():
        m = _FREQ_LINE_RE.search(raw)
        if not m:
            continue
        freq_mhz = int(float(m.group(1)))
        chan = int(m.group(2))
        cap_inside = m.group(3).lower()
        flags_after = m.group(4).lower()
        combined = f"{cap_inside} {flags_after}"
        if "disabled" in combined or "no ir" in combined or "no-ir" in combined or "radar" in combined:
            continue
        if chan in {36, 40, 44, 48, 149, 153, 157, 161} and freq_mhz >= 5170:
            if chan not in ch_5g:
                ch_5g.append(chan)
        elif chan in {1, 6, 11} and 2400 <= freq_mhz <= 2484:
            if chan not in ch_2g:
                ch_2g.append(chan)

    uplink_ch = _detect_uplink_channel(exclude_iface=usb_iface)
    if ch_5g:
        # Velg ikke-DFS 5 GHz-kanal med størst avstand til uplink
        if uplink_ch in {36, 40}:
            pref_order = [149, 48, 44, 40, 36]
        else:
            pref_order = [36, 44, 40, 48, 149]
        for cand in pref_order:
            if cand in ch_5g:
                return True, "a", cand
        return True, "a", ch_5g[0]

    if ch_2g:
        if uplink_ch in {1, 2, 3}:
            pref_2g = [11, 6, 1]
        elif uplink_ch in {9, 10, 11, 12, 13}:
            pref_2g = [1, 6, 11]
        else:
            pref_2g = [6, 1, 11]
        for cand in pref_2g:
            if cand in ch_2g:
                return True, "bg", cand
        return True, "bg", ch_2g[0]

    return True, "bg", 6


def _count_connected_stations(iface: str) -> int:
    if not iface or not Path(IW_BIN).is_file():
        return 0
    res = _run([IW_BIN, "dev", iface, "station", "dump"], timeout=2.5)
    return sum(1 for ln in (res.stdout or "").splitlines() if ln.startswith("Station "))


def _read_active_iface_status(iface: str) -> dict[str, Any]:
    ipv4 = ""
    active_con = ""
    if Path(NMCLI_BIN).is_file():
        res = _run([NMCLI_BIN, "-t", "-f", "GENERAL.CONNECTION,IP4.ADDRESS", "device", "show", iface], timeout=3.0)
        for ln in (res.stdout or "").splitlines():
            if ln.startswith("GENERAL.CONNECTION:"):
                val = ln.split(":", 1)[1].strip()
                if val and val != "--":
                    active_con = val
            elif ln.startswith("IP4.ADDRESS") and ":" in ln and not ipv4:
                ipv4 = ln.split(":", 1)[1].split("/", 1)[0].strip()

    band = ""
    channel = 0
    ssid = ""
    is_ap = False
    if Path(IW_BIN).is_file():
        iw_res = _run([IW_BIN, "dev", iface, "info"], timeout=2.5)
        for raw in (iw_res.stdout or "").splitlines():
            ln = raw.strip()
            if ln.startswith("type "):
                is_ap = ln.split()[1].strip().upper() == "AP"
            elif ln.startswith("ssid "):
                ssid = ln[5:].strip()
            elif ln.startswith("channel "):
                m = _CHAN_LINE_RE.search(ln)
                if m:
                    channel = int(m.group(1))
                    freq = int(m.group(2))
                    band = "5 GHz" if freq >= 5000 else "2.4 GHz"

    return {
        "active": bool(is_ap and active_con == NM_CON_NAME and ipv4),
        "connection": active_con,
        "ipv4": ipv4,
        "ssid": ssid,
        "band": band,
        "channel": channel,
        "clients": _count_connected_stations(iface) if is_ap else 0,
    }


def _ensure_dnsmasq_local_alias() -> None:
    try:
        DNSMASQ_SHARED_CONF.parent.mkdir(parents=True, exist_ok=True)
        host_short = (os.uname().nodename or "midio").split(".", 1)[0].strip().lower() or "midio"
        if not re.match(r"^[a-z0-9-]{1,40}$", host_short):
            host_short = "midio"
        # Bevar eventuelle ekstra split-DNS-oppføringer (f.eks. eph0-MDM cast-/MDM-domener)
        extra_lines: list[str] = []
        if DNSMASQ_SHARED_CONF.is_file():
            for raw_ln in DNSMASQ_SHARED_CONF.read_text(encoding="utf-8", errors="ignore").splitlines():
                ln = raw_ln.strip()
                if ln.startswith("address=/") and ln.count("/") >= 2:
                    parts = ln.split("/")
                    dom = parts[1].strip().lower()
                    if dom and not dom.endswith((".local", ".lan")):
                        extra_lines.append(ln)
        lines = [
            f"address=/{host_short}.local/{HOTSPOT_IP}",
            f"address=/midio.local/{HOTSPOT_IP}",
            f"address=/midio.lan/{HOTSPOT_IP}",
            *extra_lines,
            # Deaktiver DoH-canary på gjeste-Wi-Fi så nettlesere løser midio.local lokalt
            "server=/use-application-dns.net/",
        ]
        desired = "\n".join(dict.fromkeys(lines)) + "\n"
        if not DNSMASQ_SHARED_CONF.is_file() or DNSMASQ_SHARED_CONF.read_text(encoding="utf-8") != desired:
            DNSMASQ_SHARED_CONF.write_text(desired, encoding="utf-8")
    except OSError:
        pass


def _pin_client_wifi_profiles_to_wlan0(usb_iface: str) -> None:
    """Låser eksisterende klient-Wi-Fi-profiler til wlan0 så NM aldri stjeler USB-hotspot-adapteren."""
    if not Path(NMCLI_BIN).is_file() or usb_iface == "wlan0" or not Path("/sys/class/net/wlan0").exists():
        return
    res = _run([NMCLI_BIN, "-t", "-f", "UUID,NAME,TYPE", "connection", "show"], timeout=4.0)
    for ln in (res.stdout or "").splitlines():
        parts = ln.split(":")
        if len(parts) < 3:
            continue
        uuid_val, con_name, con_type = parts[0].strip(), parts[1].strip(), parts[-1].strip()
        if con_type != "802-11-wireless" or con_name == NM_CON_NAME or not uuid_val:
            continue
        det = _run([NMCLI_BIN, "-g", "connection.interface-name,802-11-wireless.mode", "connection", "show", uuid_val], timeout=3.0)
        det_lines = (det.stdout or "").splitlines()
        cur_if = det_lines[0].strip() if len(det_lines) >= 1 else ""
        cur_mode = det_lines[1].strip().lower() if len(det_lines) >= 2 else ""
        if cur_mode == "ap":
            continue
        if not cur_if or cur_if == "--" or cur_if == usb_iface:
            _run([NMCLI_BIN, "connection", "modify", uuid_val, "connection.interface-name", "wlan0"], timeout=4.0)


def _ensure_docker_user_jump() -> None:
    if not Path(NFT_BIN).is_file():
        return
    du_check = _run([NFT_BIN, "list", "chain", "ip", "filter", "DOCKER-USER"], timeout=2.5)
    if du_check.returncode == 0 and "jump MIDIO-HOTSPOT" not in (du_check.stdout or ""):
        mh_check = _run([NFT_BIN, "list", "chain", "ip", "filter", "MIDIO-HOTSPOT"], timeout=2.5)
        if mh_check.returncode == 0:
            _run([NFT_BIN, "insert", "rule", "ip", "filter", "DOCKER-USER", "jump", "MIDIO-HOTSPOT"], timeout=2.5)


def _enable_ipv4_forwarding() -> None:
    ip_fwd = Path("/proc/sys/net/ipv4/ip_forward")
    if ip_fwd.is_file():
        try:
            ip_fwd.write_text("1\n", encoding="utf-8")
        except OSError:
            pass


def apply_firewall_rules(iface: str, isolate_lan: bool = True) -> None:
    """Setter opp Zero Trust nftables-regler kompatible med Docker FORWARD policy drop og DNAT (:80/:443)."""
    if not _IFACE_RE.match(iface) or not Path(NFT_BIN).is_file():
        return

    _enable_ipv4_forwarding()

    # 1. Sikre utgående NAT/Masquerade for 10.42.0.0/24 mot uplink (idempotent med nm-shared)
    nat_script = (
        "table ip midio_hotspot_nat\n"
        "delete table ip midio_hotspot_nat\n"
        "table ip midio_hotspot_nat {\n"
        "  chain postrouting {\n"
        "    type nat hook postrouting priority srcnat; policy accept;\n"
        f'    ip saddr {HOTSPOT_SUBNET} oifname != "{iface}" ip daddr != {HOTSPOT_SUBNET} masquerade\n'
        "  }\n"
        "}\n"
    )
    _run([NFT_BIN, "-f", "-"], input_text=nat_script, timeout=4.0)

    # 2. Opprett/oppdater MIDIO-HOTSPOT i table ip filter (og koble inn øverst i DOCKER-USER hvis Docker kjører)
    _run([NFT_BIN, "add", "table", "ip", "filter"], timeout=3.0)
    _run([NFT_BIN, "add", "chain", "ip", "filter", "MIDIO-HOTSPOT"], timeout=3.0)
    _run([NFT_BIN, "flush", "chain", "ip", "filter", "MIDIO-HOTSPOT"], timeout=3.0)

    rules: list[list[str]] = [
        # Tillat Docker DNAT-trafikk fra gjest til Midio sin egen Nginx (:80 / :443)
        ["add", "rule", "ip", "filter", "MIDIO-HOTSPOT", "iifname", iface, "ct", "status", "dnat", "accept"],
        # Tillat etablert returtrafikk fra Internett og fra midio-nginx tilbake til gjest
        ["add", "rule", "ip", "filter", "MIDIO-HOTSPOT", "oifname", iface, "ct", "state", "established,related", "accept"],
    ]
    if isolate_lan:
        # Blokker L3-videresending mellom klienter og til hele det private hjemme-/bedriftsnettet (RFC1918/CGNAT/Link-Local)
        rules.append(["add", "rule", "ip", "filter", "MIDIO-HOTSPOT", "iifname", iface, "oifname", iface, "drop"])
        rules.append([
            "add", "rule", "ip", "filter", "MIDIO-HOTSPOT",
            "iifname", iface,
            "ip", "daddr", "{ 10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16, 169.254.0.0/16, 100.64.0.0/10 }",
            "drop",
        ])
    # Tillat offentlig Internett-trafikk (WAN) gjennom Dockers FORWARD policy drop
    rules.append(["add", "rule", "ip", "filter", "MIDIO-HOTSPOT", "iifname", iface, "accept"])

    for r in rules:
        _run([NFT_BIN, *r], timeout=3.0)

    du_check = _run([NFT_BIN, "list", "chain", "ip", "filter", "DOCKER-USER"], timeout=3.0)
    if du_check.returncode == 0:
        if "jump MIDIO-HOTSPOT" not in (du_check.stdout or ""):
            _run([NFT_BIN, "insert", "rule", "ip", "filter", "DOCKER-USER", "jump", "MIDIO-HOTSPOT"], timeout=3.0)
    else:
        # Dersom Docker ikke har opprettet FORWARD/DOCKER-USER ennå, hekter vi også egen forward-kjede ved isolate_lan
        if isolate_lan:
            guard_script = (
                "table ip midio_hotspot_filter\n"
                "delete table ip midio_hotspot_filter\n"
                "table ip midio_hotspot_filter {\n"
                "  chain forward {\n"
                "    type filter hook forward priority filter - 5; policy accept;\n"
                f'    iifname "{iface}" ct status dnat accept\n'
                f'    iifname "{iface}" ip daddr {{ 10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16, 169.254.0.0/16, 100.64.0.0/10 }} drop\n'
                "  }\n"
                "}\n"
            )
            _run([NFT_BIN, "-f", "-"], input_text=guard_script, timeout=4.0)

    # 3. Beskytt vertens egne tjenester (f.eks. SSH :22) på gjeste-grensesnittet (Zero Trust INPUT)
    input_script = (
        "table ip midio_hotspot_input\n"
        "delete table ip midio_hotspot_input\n"
        "table ip midio_hotspot_input {\n"
        "  chain input {\n"
        "    type filter hook input priority filter - 5; policy accept;\n"
        f'    iifname "{iface}" ct state established,related accept\n'
        f'    iifname "{iface}" udp dport {{ 53, 67, 5353 }} accept\n'
        f'    iifname "{iface}" tcp dport {{ 53, 80, 443, 7000, 7001, 7050, 7051, 7100, 7236, 7250 }} accept\n'
        f'    iifname "{iface}" udp dport 1024-65535 accept\n'
        f'    iifname "{iface}" icmp type echo-request accept\n'
        f'    iifname "{iface}" drop\n'
        "  }\n"
        "}\n"
    )
    _run([NFT_BIN, "-f", "-"], input_text=input_script, timeout=4.0)


def clear_firewall_rules() -> None:
    if not Path(NFT_BIN).is_file():
        return
    _run([NFT_BIN, "flush", "chain", "ip", "filter", "MIDIO-HOTSPOT"], timeout=3.0)
    _run([NFT_BIN, "delete", "table", "ip", "midio_hotspot_nat"], timeout=3.0)
    _run([NFT_BIN, "delete", "table", "ip", "midio_hotspot_filter"], timeout=3.0)
    _run([NFT_BIN, "delete", "table", "ip", "midio_hotspot_input"], timeout=3.0)


def validate_ssid(raw: str) -> str:
    cleaned = (raw or "").strip()
    if _SSID_BAD_CHARS_RE.search(cleaned):
        raise ValueError("SSID kan ikke inneholde kontrolltegn.")
    enc = cleaned.encode("utf-8")
    if not (2 <= len(enc) <= 32):
        raise ValueError("SSID må være mellom 2 og 32 bytes.")
    return cleaned


def validate_psk(raw: str) -> str:
    cleaned = (raw or "").strip()
    if not (8 <= len(cleaned) <= 63):
        raise ValueError("WPA2-passord må være mellom 8 og 63 tegn.")
    if any(ord(ch) < 0x20 or ord(ch) > 0x7E for ch in cleaned):
        raise ValueError("WPA2-passord kan kun inneholde vanlige synlige ASCII-tegn.")
    return cleaned


def cmd_status() -> dict[str, Any]:
    adapters = find_usb_wifi_interfaces()
    if not adapters:
        return {
            "ok": True,
            "dongle_present": False,
            "active": False,
            "iface": "",
            "product": "",
            "driver": "",
            "ap_supported": False,
            "band": "",
            "channel": 0,
            "ipv4": "",
            "clients": 0,
        }
    primary = adapters[0]
    iface = primary["iface"]
    ap_sup, best_band, best_ch = pick_best_ap_band_and_channel(primary["phy"], iface)
    live = _read_active_iface_status(iface)
    if live["active"]:
        _ensure_docker_user_jump()
    return {
        "ok": True,
        "dongle_present": True,
        "iface": iface,
        "product": primary["product"],
        "driver": primary["driver"],
        "ap_supported": ap_sup,
        "recommended_band": "5 GHz" if best_band == "a" else "2.4 GHz",
        "recommended_channel": best_ch,
        "active": live["active"],
        "ipv4": live["ipv4"] or (HOTSPOT_IP if live["active"] else ""),
        "live_ssid": live["ssid"],
        "band": live["band"] or ("5 GHz" if best_band == "a" else "2.4 GHz"),
        "channel": live["channel"] or best_ch,
        "clients": live["clients"],
    }


def _patch_nm_keyfile_security(security_type: str, psk: str) -> bool:
    """Skriver L2 ap-isolation=1 og (ved WPA2) PSK rett til 0600 NM-keyfile uten å eksponere passord i nmcli argv."""
    fn_res = _run([NMCLI_BIN, "-g", "FILENAME", "connection", "show", NM_CON_NAME], timeout=4.0)
    kf_str = ((fn_res.stdout or "").strip().splitlines() or [""])[0].strip()
    kf_path = Path(kf_str) if kf_str else Path(f"/etc/NetworkManager/system-connections/{NM_CON_NAME}.nmconnection")
    if not kf_path.is_file():
        alt = Path(f"/etc/NetworkManager/system-connections/{NM_CON_NAME}.nmconnection")
        if alt.is_file():
            kf_path = alt
        else:
            return False

    try:
        cp = configparser.RawConfigParser(interpolation=None)
        cp.optionxform = str  # type: ignore[assignment]
        cp.read(kf_path, encoding="utf-8")
        if not cp.has_section("wifi"):
            cp.add_section("wifi")
        # Aktiver L2 AP-isolasjon mellom trådløse gjesteklienter
        cp.set("wifi", "ap-isolation", "1")

        if security_type == "open":
            if cp.has_section("wifi-security"):
                cp.remove_section("wifi-security")
        else:
            if not cp.has_section("wifi-security"):
                cp.add_section("wifi-security")
            cp.set("wifi-security", "key-mgmt", "wpa-psk")
            cp.set("wifi-security", "proto", "rsn;")
            cp.set("wifi-security", "pairwise", "ccmp;")
            cp.set("wifi-security", "group", "ccmp;")
            cp.set("wifi-security", "pmf", "1")
            # GKeyFile escaper backslash som \\
            escaped_psk = psk.replace("\\", "\\\\")
            if escaped_psk.startswith(" ") or escaped_psk.endswith(" "):
                escaped_psk = (
                    ("\\s" if escaped_psk.startswith(" ") else "")
                    + escaped_psk[1 if escaped_psk.startswith(" ") else 0 : -1 if escaped_psk.endswith(" ") else len(escaped_psk)]
                    + ("\\s" if escaped_psk.endswith(" ") else "")
                )
            cp.set("wifi-security", "psk", escaped_psk)

        buf = io.StringIO()
        cp.write(buf, space_around_delimiters=False)
        tmp = kf_path.with_suffix(".nmconnection.tmp")
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, buf.getvalue().encode("utf-8"))
        finally:
            os.close(fd)
        os.chown(tmp, 0, 0)
        os.chmod(tmp, 0o600)
        tmp.replace(kf_path)
        _run([NMCLI_BIN, "connection", "reload"], timeout=6.0)
        return True
    except OSError:
        return False


def cmd_apply(ssid_raw: str, psk_raw: str, isolate_lan: bool, security_type: str = "wpa_psk") -> dict[str, Any]:
    sec_mode = "open" if (security_type or "").strip().lower() == "open" else "wpa_psk"
    ssid = validate_ssid(ssid_raw)
    psk = "" if sec_mode == "open" else validate_psk(psk_raw)

    if not Path(NMCLI_BIN).is_file():
        return {"ok": False, "error": "NetworkManager (nmcli) er ikke tilgjengelig på verten."}

    adapters = find_usb_wifi_interfaces()
    if not adapters:
        clear_firewall_rules()
        return {"ok": False, "dongle_present": False, "error": "Ingen USB Wi-Fi-dongle oppdaget."}

    primary = adapters[0]
    iface = primary["iface"]
    ap_sup, nm_band, nm_chan = pick_best_ap_band_and_channel(primary["phy"], iface)
    if not ap_sup:
        return {"ok": False, "dongle_present": True, "error": f"USB-adapteren ({primary['product']}) støtter ikke AP-modus."}

    _ensure_dnsmasq_local_alias()
    _pin_client_wifi_profiles_to_wlan0(usb_iface=iface)

    # Fjern gammel profil for å sikre ren oppdatering av bånd/kanal/sikkerhet
    _run([NMCLI_BIN, "connection", "down", NM_CON_NAME], timeout=6.0)
    _run([NMCLI_BIN, "connection", "delete", NM_CON_NAME], timeout=6.0)

    def _create_and_up(band_try: str, chan_try: int) -> subprocess.CompletedProcess[str]:
        _run([NMCLI_BIN, "connection", "delete", NM_CON_NAME], timeout=5.0)
        add_res = _run(
            [
                NMCLI_BIN,
                "connection",
                "add",
                "type",
                "wifi",
                "ifname",
                iface,
                "con-name",
                NM_CON_NAME,
                "autoconnect",
                "yes",
                "ssid",
                ssid,
                "802-11-wireless.mode",
                "ap",
                "802-11-wireless.band",
                band_try,
                "802-11-wireless.channel",
                str(chan_try),
                "802-11-wireless.powersave",
                "2",
                "ipv4.method",
                "shared",
                "ipv4.addresses",
                HOTSPOT_CIDR,
                "ipv6.method",
                "ignore",
            ],
            timeout=10.0,
        )
        if add_res.returncode != 0:
            return add_res
        if not _patch_nm_keyfile_security(sec_mode, psk):
            return subprocess.CompletedProcess(
                args=[NMCLI_BIN],
                returncode=1,
                stdout="",
                stderr="Kunne ikke skrive 0600 NetworkManager keyfile.",
            )
        return _run([NMCLI_BIN, "connection", "up", NM_CON_NAME, "ifname", iface], timeout=20.0)

    up_res = _create_and_up(nm_band, nm_chan)
    if up_res.returncode != 0 and nm_band == "a":
        # Automatisk fallback til 2.4 GHz kanal 6 dersom driver/regdomain avviste 5 GHz AP
        up_res = _create_and_up("bg", 6)

    if up_res.returncode != 0:
        err_detail = (up_res.stderr or up_res.stdout or "ukjent nmcli-feil").strip()[:220]
        return {"ok": False, "dongle_present": True, "error": f"Kunne ikke starte Wi-Fi Hotspot på {iface}: {err_detail}"}

    apply_firewall_rules(iface=iface, isolate_lan=isolate_lan)
    st = cmd_status()
    st["isolate_lan"] = bool(isolate_lan)
    st["security_type"] = sec_mode
    return st


def cmd_stop() -> dict[str, Any]:
    if Path(NMCLI_BIN).is_file():
        _run([NMCLI_BIN, "connection", "down", NM_CON_NAME], timeout=8.0)
        _run([NMCLI_BIN, "connection", "delete", NM_CON_NAME], timeout=6.0)
    clear_firewall_rules()
    return cmd_status()


def main() -> int:
    parser = argparse.ArgumentParser(description="Midio USB Hotspot Hook")
    sub = parser.add_subparsers(dest="action", required=True)

    sub.add_parser("status")
    sub.add_parser("stop")

    ap_apply = sub.add_parser("apply")
    ap_apply.add_argument("--ssid", required=True)
    ap_apply.add_argument("--isolate", choices=("0", "1"), default="1")
    ap_apply.add_argument("--security", choices=("wpa_psk", "open"), default="wpa_psk")

    args = parser.parse_args()
    try:
        if args.action == "status":
            out = cmd_status()
        elif args.action == "stop":
            out = cmd_stop()
        elif args.action == "apply":
            psk_stdin = "" if args.security == "open" else sys.stdin.readline().rstrip("\r\n")
            out = cmd_apply(
                ssid_raw=args.ssid,
                psk_raw=psk_stdin,
                isolate_lan=(args.isolate == "1"),
                security_type=args.security,
            )
        else:
            out = {"ok": False, "error": "Ukjent kommando."}
    except ValueError as exc:
        out = {"ok": False, "error": str(exc)}
    except Exception as exc:
        out = {"ok": False, "error": f"Hotspot-feil: {exc}"}

    sys.stdout.write(json.dumps(out, ensure_ascii=False) + "\n")
    sys.stdout.flush()
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())

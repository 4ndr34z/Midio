#!/usr/bin/env python3
"""Privilegert nettverks-, rutings- og Zero Trust brannmur-hook for Midio WireGuard Klient & LAN-Gateway.

Kjøres som root:root (0755) via eksakt sudoers-regel fra midio-hostd:
  sudo -n /usr/bin/python3 /opt/midio/hostd/hooks/manage_wireguard.py status
  sudo -n /usr/bin/python3 /opt/midio/hostd/hooks/manage_wireguard.py apply   (JSON-konfig på stdin)
  sudo -n /usr/bin/python3 /opt/midio/hostd/hooks/manage_wireguard.py stop
"""

from __future__ import annotations

import argparse
import base64
import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import time
from typing import Any

WG_IFACE = "midio-wg0"
WG_CONF_DIR = Path("/etc/wireguard")
WG_CONF_PATH = WG_CONF_DIR / f"{WG_IFACE}.conf"
RESOLV_CONF = Path("/etc/resolv.conf")
RESOLV_BACKUP = Path("/run/midio-wg-resolv.conf.bak")
RESOLV_MARKER = "# midio-wg-managed"

GW_ROUTE_TABLE = "51821"
GW_FWMARK_HEX = "0xca6d"
GW_RULE_PRIO = "105"

_ENDPOINT_HOST_RE = re.compile(r"^[a-zA-Z0-9](?:[a-zA-Z0-9.-]{0,251}[a-zA-Z0-9])?$")
_SAFE_IFACE_RE = re.compile(r"^[a-zA-Z0-9_.-]{1,15}$")

IP_BIN = shutil.which("ip") or ("/usr/sbin/ip" if Path("/usr/sbin/ip").is_file() else "/sbin/ip")
WG_BIN = shutil.which("wg") or ("/usr/bin/wg" if Path("/usr/bin/wg").is_file() else "/sbin/wg")
WG_QUICK_BIN = shutil.which("wg-quick") or ("/usr/bin/wg-quick" if Path("/usr/bin/wg-quick").is_file() else "/sbin/wg-quick")
NFT_BIN = shutil.which("nft") or ("/usr/sbin/nft" if Path("/usr/sbin/nft").is_file() else "/usr/bin/nft")
NMCLI_BIN = shutil.which("nmcli") or "/usr/bin/nmcli"
RESOLVECTL_BIN = shutil.which("resolvectl") or "/usr/bin/resolvectl"


def _run(cmd: list[str], timeout: float = 15.0, input_text: str | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        input=input_text,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def _write_sysctl(proc_rel: str, value: str) -> None:
    p = Path("/proc/sys") / proc_rel
    if p.is_file():
        try:
            p.write_text(f"{value}\n", encoding="utf-8")
        except OSError:
            pass


def _host_ipv6_enabled() -> bool:
    if not Path("/proc/net/if_inet6").is_file():
        return False
    dis = Path("/proc/sys/net/ipv6/conf/all/disable_ipv6")
    if dis.is_file():
        try:
            if dis.read_text(encoding="utf-8").strip() == "1":
                return False
        except OSError:
            pass
    return True


def _validate_wg_key(raw: str, label: str) -> str:
    val = (raw or "").strip()
    if len(val) != 44 or not val.endswith("="):
        raise ValueError(f"Ugyldig WireGuard {label} (forventet 44-tegns Base64-nøkkel).")
    try:
        decoded = base64.b64decode(val.encode("ascii"), validate=True)
    except Exception as exc:
        raise ValueError(f"Ugyldig Base64 i WireGuard {label}.") from exc
    if len(decoded) != 32:
        raise ValueError(f"WireGuard {label} må være nøyaktig 32 bytes.")
    return val


def _validate_endpoint(raw: str) -> str:
    val = (raw or "").strip()
    if not val:
        return ""
    if any(ord(c) <= 0x20 or ord(c) >= 0x7F for c in val):
        raise ValueError("Endpoint inneholder ugyldige tegn.")
    host_part = ""
    port_part = ""
    if val.startswith("["):
        if "]:" not in val:
            raise ValueError("IPv6 Endpoint må være på formatet [adresse]:port.")
        host_inner, port_part = val[1:].split("]:", 1)
        try:
            ipaddress.IPv6Address(host_inner)
        except ValueError as exc:
            raise ValueError("Ugyldig IPv6-adresse i Endpoint.") from exc
        host_part = f"[{host_inner}]"
    else:
        if val.count(":") != 1:
            raise ValueError("Endpoint må være på formatet vert:port.")
        h_raw, port_part = val.rsplit(":", 1)
        try:
            ipaddress.IPv4Address(h_raw)
            host_part = h_raw
        except ValueError:
            if not _ENDPOINT_HOST_RE.match(h_raw):
                raise ValueError(f"Ugyldig vertsnavn i Endpoint: {h_raw[:48]}")
            host_part = h_raw

    if not port_part.isdigit() or not (1 <= int(port_part) <= 65535):
        raise ValueError("Endpoint-port må være mellom 1 og 65535.")
    return f"{host_part}:{int(port_part)}"


def _validate_structured_payload(data: dict[str, Any]) -> dict[str, Any]:
    """Streng Zero Trust re-validering på root-siden før skriving av /etc/wireguard/midio-wg0.conf."""
    iface = data.get("interface")
    peers = data.get("peers")
    if not isinstance(iface, dict) or not isinstance(peers, list) or not peers:
        raise ValueError("Konfigurasjonen mangler [Interface] eller [Peer].")

    priv_key = _validate_wg_key(str(iface.get("private_key") or ""), "PrivateKey")

    raw_addrs = iface.get("addresses")
    if not isinstance(raw_addrs, list) or not raw_addrs:
        raise ValueError("[Interface] mangler gyldig Address.")
    addresses: list[str] = []
    for a in raw_addrs[:12]:
        ip_if = ipaddress.ip_interface(str(a).strip())
        addresses.append(str(ip_if))

    dns_ips: list[str] = []
    for d in (iface.get("dns") or [])[:8]:
        d_str = str(d).strip()
        if not d_str:
            continue
        ip_obj = ipaddress.ip_address(d_str)
        dns_ips.append(str(ip_obj))

    mtu: int | None = None
    if iface.get("mtu") not in (None, "", 0):
        mtu_val = int(iface["mtu"])
        if not (1280 <= mtu_val <= 1500):
            raise ValueError("MTU må være mellom 1280 og 1500.")
        mtu = mtu_val

    listen_port: int | None = None
    if iface.get("listen_port") not in (None, "", 0):
        lp_val = int(iface["listen_port"])
        if not (1 <= lp_val <= 65535):
            raise ValueError("ListenPort må være mellom 1 og 65535.")
        listen_port = lp_val

    clean_peers: list[dict[str, Any]] = []
    for p in peers[:16]:
        if not isinstance(p, dict):
            continue
        pub_key = _validate_wg_key(str(p.get("public_key") or ""), "PublicKey")
        psk_raw = str(p.get("preshared_key") or "").strip()
        psk = _validate_wg_key(psk_raw, "PresharedKey") if psk_raw else ""
        endpoint = _validate_endpoint(str(p.get("endpoint") or ""))

        raw_allowed = p.get("allowed_ips")
        if not isinstance(raw_allowed, list) or not raw_allowed:
            raise ValueError("[Peer] mangler AllowedIPs.")
        allowed_ips: list[str] = []
        for cidr in raw_allowed[:64]:
            net = ipaddress.ip_network(str(cidr).strip(), strict=False)
            s_net = str(net)
            if s_net not in allowed_ips:
                allowed_ips.append(s_net)

        keepalive = 0
        if p.get("persistent_keepalive") not in (None, "", 0):
            ka_val = int(p["persistent_keepalive"])
            if not (0 <= ka_val <= 3600):
                raise ValueError("PersistentKeepalive må være mellom 0 og 3600 sekunder.")
            keepalive = ka_val

        clean_peers.append({
            "public_key": pub_key,
            "preshared_key": psk,
            "endpoint": endpoint,
            "allowed_ips": allowed_ips,
            "persistent_keepalive": keepalive,
        })

    if not clean_peers:
        raise ValueError("Fant ingen gyldige [Peer]-seksjoner.")

    opts = data.get("options") if isinstance(data.get("options"), dict) else {}
    gateway_enabled = bool(opts.get("gateway_enabled", False))
    routing_mode = str(opts.get("routing_mode") or "all").strip().lower()
    if routing_mode not in {"all", "gateway_only"}:
        routing_mode = "all"
    kill_switch = bool(opts.get("kill_switch", True))
    allow_vpn_inbound = bool(opts.get("allow_vpn_inbound", False))

    return {
        "interface": {
            "private_key": priv_key,
            "addresses": addresses,
            "dns": dns_ips,
            "mtu": mtu,
            "listen_port": listen_port,
        },
        "peers": clean_peers,
        "options": {
            "gateway_enabled": gateway_enabled,
            "routing_mode": routing_mode,
            "kill_switch": kill_switch,
            "allow_vpn_inbound": allow_vpn_inbound,
        },
    }


def build_sanitized_wg_quick_conf(
    validated: dict[str, Any],
    ipv6_supported: bool = True,
) -> str:
    """Genererer injeksjonssikker wg-quick .conf (uten PreUp/PostUp/SaveConfig/DNS-shellhooks)."""
    iface = validated["interface"]
    opts = validated["options"]
    gateway_enabled = bool(opts["gateway_enabled"])
    routing_mode = str(opts["routing_mode"])

    addrs: list[str] = []
    for a in iface["addresses"]:
        ip_if = ipaddress.ip_interface(a)
        if ip_if.version == 6 and not ipv6_supported:
            continue
        addrs.append(str(ip_if))
    if not addrs:
        raise ValueError("Konfigurasjonen inneholder kun IPv6-adresser, men IPv6 er deaktivert på verten.")

    lines: list[str] = [
        "[Interface]",
        f"PrivateKey = {iface['private_key']}",
        f"Address = {', '.join(addrs)}",
    ]
    if iface.get("mtu"):
        lines.append(f"MTU = {int(iface['mtu'])}")
    if iface.get("listen_port"):
        lines.append(f"ListenPort = {int(iface['listen_port'])}")
    if routing_mode == "gateway_only":
        # I gateway_only-modus rutes kun LAN-klienter via tabell 51821; Midios egen trafikk bruker main
        lines.append("Table = off")

    for peer in validated["peers"]:
        p_allowed: list[str] = []
        for c in peer["allowed_ips"]:
            net = ipaddress.ip_network(c, strict=False)
            if net.version == 6 and not ipv6_supported:
                continue
            p_allowed.append(str(net))
        if not p_allowed:
            continue

        lines.append("")
        lines.append("[Peer]")
        lines.append(f"PublicKey = {peer['public_key']}")
        if peer.get("preshared_key"):
            lines.append(f"PresharedKey = {peer['preshared_key']}")
        if peer.get("endpoint"):
            lines.append(f"Endpoint = {peer['endpoint']}")
        lines.append(f"AllowedIPs = {', '.join(p_allowed)}")
        ka = int(peer.get("persistent_keepalive") or 0)
        if ka <= 0 and gateway_enabled and peer.get("endpoint"):
            ka = 25
        if ka > 0:
            lines.append(f"PersistentKeepalive = {ka}")

    return "\n".join(lines) + "\n"


def _discover_lan_interfaces() -> dict[str, Any]:
    """Oppdager vertens fysiske LAN-grensesnitt (eth*/wlan0), lokale IPv4-adresser og subnett."""
    lan_ifaces: list[str] = []
    lan_ips: list[str] = []
    lan_cidrs: list[str] = []
    hotspot_ifaces: list[str] = []
    primary_lan_ip = ""
    primary_lan_iface = ""

    if not IP_BIN or not Path(IP_BIN).is_file():
        return {
            "lan_ifaces": lan_ifaces,
            "lan_ips": lan_ips,
            "lan_cidrs": lan_cidrs,
            "hotspot_ifaces": hotspot_ifaces,
            "primary_lan_ip": primary_lan_ip,
            "primary_lan_iface": primary_lan_iface,
        }

    # Finn foretrukket fysisk grensesnitt i table main
    rt_res = _run([IP_BIN, "-j", "-4", "route", "show", "table", "main", "default"], timeout=3.0)
    if rt_res.returncode == 0 and (rt_res.stdout or "").strip():
        try:
            routes = json.loads(rt_res.stdout)
            if isinstance(routes, list):
                for r in routes:
                    dev = str(r.get("dev") or "").strip()
                    if dev and dev != WG_IFACE and not dev.startswith(("docker", "br-", "veth", "virbr", "lo")):
                        primary_lan_iface = dev
                        prefsrc = str(r.get("prefsrc") or "").strip()
                        if prefsrc:
                            primary_lan_ip = prefsrc
                        break
        except ValueError:
            pass

    ad_res = _run([IP_BIN, "-j", "-4", "addr", "show"], timeout=3.0)
    if ad_res.returncode == 0 and (ad_res.stdout or "").strip():
        try:
            entries = json.loads(ad_res.stdout)
            if isinstance(entries, list):
                for item in entries:
                    ifname = str(item.get("ifname") or "").strip()
                    if (
                        not ifname
                        or not _SAFE_IFACE_RE.match(ifname)
                        or ifname in {"lo", WG_IFACE}
                        or ifname.startswith(("docker", "br-", "veth", "virbr", "wg", "tun", "tap"))
                    ):
                        continue
                    for a in item.get("addr_info") or []:
                        local_ip = str(a.get("local") or "").strip()
                        plen = a.get("prefixlen")
                        if not local_ip or plen is None:
                            continue
                        try:
                            net = ipaddress.IPv4Network(f"{local_ip}/{int(plen)}", strict=False)
                        except ValueError:
                            continue
                        if net.is_loopback or net.is_link_local:
                            continue
                        cidr = str(net)
                        is_hs = bool(cidr == "10.42.0.0/24" and ifname.startswith("wl") and ifname != "wlan0")
                        if is_hs:
                            if ifname not in hotspot_ifaces:
                                hotspot_ifaces.append(ifname)
                            continue
                        if ifname not in lan_ifaces:
                            lan_ifaces.append(ifname)
                        if local_ip not in lan_ips:
                            lan_ips.append(local_ip)
                        if cidr not in lan_cidrs:
                            lan_cidrs.append(cidr)
                        if not primary_lan_ip or ifname == primary_lan_iface:
                            primary_lan_ip = local_ip
                            if not primary_lan_iface:
                                primary_lan_iface = ifname
        except ValueError:
            pass

    return {
        "lan_ifaces": lan_ifaces,
        "lan_ips": lan_ips,
        "lan_cidrs": lan_cidrs,
        "hotspot_ifaces": hotspot_ifaces,
        "primary_lan_ip": primary_lan_ip,
        "primary_lan_iface": primary_lan_iface,
    }


def _is_local_port_53_bound(bind_ip: str) -> bool:
    """Sjekker om en lokal prosess allerede lytter eksplisitt på <bind_ip>:53 (så DNAT kun aktiveres når ledig)."""
    if not bind_ip:
        return True
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.bind((bind_ip, 53))
        return False
    except OSError:
        return True
    finally:
        s.close()


def _apply_host_dns(dns_ips: list[str], is_full_tunnel: bool) -> None:
    if not dns_ips:
        return
    if Path(RESOLVECTL_BIN).is_file():
        sd_res = _run(["/usr/bin/systemctl", "is-active", "--quiet", "systemd-resolved"], timeout=2.5)
        if sd_res.returncode == 0:
            _run([RESOLVECTL_BIN, "dns", WG_IFACE, *dns_ips], timeout=4.0)
            if is_full_tunnel:
                _run([RESOLVECTL_BIN, "domain", WG_IFACE, "~."], timeout=4.0)
            return

    if not RESOLV_CONF.exists():
        return
    try:
        cur_txt = RESOLV_CONF.read_text(encoding="utf-8", errors="replace")
        if RESOLV_MARKER not in cur_txt:
            RESOLV_BACKUP.write_text(cur_txt, encoding="utf-8")
            base_txt = cur_txt
        elif RESOLV_BACKUP.is_file():
            base_txt = RESOLV_BACKUP.read_text(encoding="utf-8", errors="replace")
        else:
            base_txt = cur_txt

        preserved: list[str] = []
        for ln in base_txt.splitlines():
            s = ln.strip()
            if not s or s.startswith("#"):
                continue
            if s.startswith("nameserver ") and is_full_tunnel:
                continue
            preserved.append(ln)

        new_lines = [RESOLV_MARKER]
        for ip_s in dns_ips:
            new_lines.append(f"nameserver {ip_s}")
        new_lines.extend(preserved)
        RESOLV_CONF.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
    except OSError:
        pass


def _restore_host_dns() -> None:
    try:
        if RESOLV_BACKUP.is_file():
            orig = RESOLV_BACKUP.read_text(encoding="utf-8", errors="replace")
            if RESOLV_CONF.exists() and not RESOLV_CONF.is_symlink():
                RESOLV_CONF.write_text(orig, encoding="utf-8")
            RESOLV_BACKUP.unlink(missing_ok=True)
        elif RESOLV_CONF.is_file() and not RESOLV_CONF.is_symlink():
            cur = RESOLV_CONF.read_text(encoding="utf-8", errors="replace")
            if RESOLV_MARKER in cur and Path(NMCLI_BIN).is_file():
                _run([NMCLI_BIN, "general", "reload", "dns-rc"], timeout=4.0)
    except OSError:
        pass


def _clear_gateway_policy_routing() -> None:
    if not IP_BIN or not Path(IP_BIN).is_file():
        return
    for fam in ("-4", "-6"):
        for _ in range(4):
            r = _run([IP_BIN, fam, "rule", "del", "priority", GW_RULE_PRIO], timeout=2.5)
            if r.returncode != 0:
                break
        _run([IP_BIN, fam, "route", "flush", "table", GW_ROUTE_TABLE], timeout=2.5)


def _setup_gateway_only_policy_routing(
    allowed_ips: list[str],
    dns_ips: list[str],
    ipv6_supported: bool,
) -> None:
    _clear_gateway_policy_routing()
    if not IP_BIN or not Path(IP_BIN).is_file():
        return

    has_v4 = False
    has_v6 = False
    for cidr in allowed_ips:
        net = ipaddress.ip_network(cidr, strict=False)
        if net.version == 4:
            _run([IP_BIN, "-4", "route", "replace", str(net), "dev", WG_IFACE, "table", GW_ROUTE_TABLE], timeout=3.0)
            has_v4 = True
        elif net.version == 6 and ipv6_supported:
            _run([IP_BIN, "-6", "route", "replace", str(net), "dev", WG_IFACE, "table", GW_ROUTE_TABLE], timeout=3.0)
            has_v6 = True

    for d in dns_ips:
        ip_obj = ipaddress.ip_address(d)
        if ip_obj.version == 4:
            _run([IP_BIN, "-4", "route", "replace", f"{ip_obj}/32", "dev", WG_IFACE, "table", GW_ROUTE_TABLE], timeout=3.0)
            has_v4 = True
        elif ip_obj.version == 6 and ipv6_supported:
            _run([IP_BIN, "-6", "route", "replace", f"{ip_obj}/128", "dev", WG_IFACE, "table", GW_ROUTE_TABLE], timeout=3.0)
            has_v6 = True

    if has_v4:
        _run([IP_BIN, "-4", "rule", "add", "fwmark", GW_FWMARK_HEX, "table", GW_ROUTE_TABLE, "priority", GW_RULE_PRIO], timeout=3.0)
    if has_v6 and ipv6_supported:
        _run([IP_BIN, "-6", "rule", "add", "fwmark", GW_FWMARK_HEX, "table", GW_ROUTE_TABLE, "priority", GW_RULE_PRIO], timeout=3.0)


def _ensure_docker_user_jump() -> None:
    if not NFT_BIN or not Path(NFT_BIN).is_file():
        return
    du_check = _run([NFT_BIN, "list", "chain", "ip", "filter", "DOCKER-USER"], timeout=2.5)
    if du_check.returncode == 0 and "jump MIDIO-WG" not in (du_check.stdout or ""):
        mw_check = _run([NFT_BIN, "list", "chain", "ip", "filter", "MIDIO-WG"], timeout=2.5)
        if mw_check.returncode == 0:
            _run([NFT_BIN, "insert", "rule", "ip", "filter", "DOCKER-USER", "jump", "MIDIO-WG"], timeout=2.5)


def clear_firewall_rules() -> None:
    if not NFT_BIN or not Path(NFT_BIN).is_file():
        return
    _run([NFT_BIN, "flush", "chain", "ip", "filter", "MIDIO-WG"], timeout=3.0)
    for fam, tbl in (
        ("inet", "midio_wg_mss"),
        ("ip", "midio_wg_nat"),
        ("ip6", "midio_wg_nat6"),
        ("ip", "midio_wg_mangle"),
        ("inet", "midio_wg_input"),
        ("inet", "midio_wg_forward"),
    ):
        _run([NFT_BIN, "delete", "table", fam, tbl], timeout=2.5)


def apply_firewall_and_gateway(
    *,
    gateway_enabled: bool,
    routing_mode: str,
    kill_switch: bool,
    allow_vpn_inbound: bool,
    is_full_tunnel_v4: bool,
    has_tunnel_v6: bool,
    dns_ips: list[str],
    lan_topo: dict[str, Any],
) -> None:
    """Konfigurerer sysctl, TCP MSS clamping, NAT/Masquerade, DOCKER-USER forwarding og Zero Trust regler."""
    if not NFT_BIN or not Path(NFT_BIN).is_file():
        return

    ipv6_ok = _host_ipv6_enabled()
    lan_ifaces: list[str] = list(lan_topo.get("lan_ifaces") or [])
    hotspot_ifaces: list[str] = list(lan_topo.get("hotspot_ifaces") or [])
    lan_ips: list[str] = list(lan_topo.get("lan_ips") or [])
    lan_cidrs: list[str] = list(lan_topo.get("lan_cidrs") or [])

    _write_sysctl("net/ipv4/conf/all/src_valid_mark", "1")
    if gateway_enabled:
        _write_sysctl("net/ipv4/ip_forward", "1")
        if ipv6_ok and has_tunnel_v6:
            _write_sysctl("net/ipv6/conf/all/forwarding", "1")
        # Loose rp_filter (2) og ingen ICMP redirects når Midio fungerer som LAN-gateway
        for target in ("all", "default", WG_IFACE, *lan_ifaces):
            _write_sysctl(f"net/ipv4/conf/{target}/rp_filter", "2")
            if target != WG_IFACE:
                _write_sysctl(f"net/ipv4/conf/{target}/send_redirects", "0")

    # 1. TCP MSS clamping til rute-MTU for både lokale prosesser, Docker og LAN-klienter
    mss_script = (
        "table inet midio_wg_mss\n"
        "delete table inet midio_wg_mss\n"
        "table inet midio_wg_mss {\n"
        "  chain forward {\n"
        "    type filter hook forward priority mangle; policy accept;\n"
        f'    oifname "{WG_IFACE}" tcp flags syn / syn,rst tcp option maxseg size set rt mtu\n'
        f'    iifname "{WG_IFACE}" tcp flags syn / syn,rst tcp option maxseg size set rt mtu\n'
        "  }\n"
        "  chain output {\n"
        "    type filter hook output priority mangle; policy accept;\n"
        f'    oifname "{WG_IFACE}" tcp flags syn / syn,rst tcp option maxseg size set rt mtu\n'
        "  }\n"
        "}\n"
    )
    _run([NFT_BIN, "-f", "-"], input_text=mss_script, timeout=4.0)

    # 2. Policy-markering ved routing_mode == "gateway_only"
    _run([NFT_BIN, "delete", "table", "ip", "midio_wg_mangle"], timeout=2.5)
    if gateway_enabled and routing_mode == "gateway_only" and lan_ifaces:
        if_set = ", ".join(f'"{i}"' for i in lan_ifaces)
        bypass_dests = ["224.0.0.0/4", "255.255.255.255", "169.254.0.0/16", *lan_ips, *lan_cidrs]
        bypass_set = ", ".join(dict.fromkeys(bypass_dests))
        mangle_script = (
            "table ip midio_wg_mangle {\n"
            "  chain prerouting {\n"
            "    type filter hook prerouting priority mangle; policy accept;\n"
            f"    iifname {{ {if_set} }} ip daddr != {{ {bypass_set} }} meta mark set {GW_FWMARK_HEX}\n"
            "  }\n"
            "}\n"
        )
        _run([NFT_BIN, "-f", "-"], input_text=mangle_script, timeout=4.0)

    # 3. IPv4 NAT / Masquerade (+ automatisk DNS-videresending på <Midio-LAN-IP>:53 for Gateway-klienter)
    vpn_dns_v4 = ""
    for d in dns_ips:
        try:
            if ipaddress.ip_address(d).version == 4:
                vpn_dns_v4 = d
                break
        except ValueError:
            pass
    if not vpn_dns_v4 and is_full_tunnel_v4:
        vpn_dns_v4 = "1.1.1.1"

    dnat_rules = ""
    if gateway_enabled and vpn_dns_v4 and lan_ifaces and lan_ips:
        free_dns_ips = [ip_s for ip_s in lan_ips if not _is_local_port_53_bound(ip_s)]
        if free_dns_ips:
            if_set = ", ".join(f'"{i}"' for i in lan_ifaces)
            ip_set = ", ".join(free_dns_ips)
            dnat_rules = (
                f"    iifname {{ {if_set} }} ip daddr {{ {ip_set} }} udp dport 53 dnat to {vpn_dns_v4}\n"
                f"    iifname {{ {if_set} }} ip daddr {{ {ip_set} }} tcp dport 53 dnat to {vpn_dns_v4}\n"
            )

    nat_script = (
        "table ip midio_wg_nat\n"
        "delete table ip midio_wg_nat\n"
        "table ip midio_wg_nat {\n"
        "  chain prerouting {\n"
        "    type nat hook prerouting priority dstnat; policy accept;\n"
        f"{dnat_rules}"
        "  }\n"
        "  chain postrouting {\n"
        "    type nat hook postrouting priority srcnat; policy accept;\n"
        f'    oifname "{WG_IFACE}" masquerade\n'
        "  }\n"
        "}\n"
    )
    _run([NFT_BIN, "-f", "-"], input_text=nat_script, timeout=4.0)

    _run([NFT_BIN, "delete", "table", "ip6", "midio_wg_nat6"], timeout=2.5)
    if ipv6_ok and has_tunnel_v6:
        nat6_script = (
            "table ip6 midio_wg_nat6 {\n"
            "  chain postrouting {\n"
            "    type nat hook postrouting priority srcnat; policy accept;\n"
            f'    oifname "{WG_IFACE}" masquerade\n'
            "  }\n"
            "}\n"
        )
        _run([NFT_BIN, "-f", "-"], input_text=nat6_script, timeout=4.0)

    # 4. Zero Trust INPUT-beskyttelse på VPN-tunnelen (blokker uønsket tilgang utenfra som standard)
    _run([NFT_BIN, "delete", "table", "inet", "midio_wg_input"], timeout=2.5)
    if not allow_vpn_inbound:
        input_script = (
            "table inet midio_wg_input {\n"
            "  chain input {\n"
            "    type filter hook input priority filter - 4; policy accept;\n"
            f'    iifname "{WG_IFACE}" ct state established,related accept\n'
            f'    iifname "{WG_IFACE}" ip protocol icmp icmp type {{ destination-unreachable, time-exceeded, parameter-problem, echo-reply }} accept\n'
            f'    iifname "{WG_IFACE}" meta l4proto ipv6-icmp accept\n'
            f'    iifname "{WG_IFACE}" drop\n'
            "  }\n"
            "}\n"
        )
        _run([NFT_BIN, "-f", "-"], input_text=input_script, timeout=4.0)

    # 5. FORWARD / DOCKER-USER regler (LAN-Gateway + Kill-Switch)
    _run([NFT_BIN, "add", "table", "ip", "filter"], timeout=3.0)
    _run([NFT_BIN, "add", "chain", "ip", "filter", "MIDIO-WG"], timeout=3.0)
    _run([NFT_BIN, "flush", "chain", "ip", "filter", "MIDIO-WG"], timeout=3.0)

    # Returtrafikk fra WireGuard til LAN/containere
    _run([NFT_BIN, "add", "rule", "ip", "filter", "MIDIO-WG", "iifname", WG_IFACE, "ct", "state", "established,related", "accept"], timeout=3.0)
    if allow_vpn_inbound:
        _run([NFT_BIN, "add", "rule", "ip", "filter", "MIDIO-WG", "iifname", WG_IFACE, "accept"], timeout=3.0)
    else:
        _run([NFT_BIN, "add", "rule", "ip", "filter", "MIDIO-WG", "iifname", WG_IFACE, "drop"], timeout=3.0)

    client_ifaces = [*lan_ifaces, *hotspot_ifaces]
    if gateway_enabled:
        for lif in client_ifaces:
            _run([NFT_BIN, "add", "rule", "ip", "filter", "MIDIO-WG", "iifname", lif, "oifname", WG_IFACE, "accept"], timeout=3.0)
        if kill_switch and is_full_tunnel_v4:
            for lif in lan_ifaces:
                _run(
                    [
                        NFT_BIN, "add", "rule", "ip", "filter", "MIDIO-WG",
                        "iifname", lif,
                        "oifname", "!=", WG_IFACE,
                        "ip", "daddr", "!=", "{ 10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16, 169.254.0.0/16, 100.64.0.0/10, 224.0.0.0/4, 255.255.255.255 }",
                        "drop",
                    ],
                    timeout=3.0,
                )
    else:
        # Klient-kun: Blokker videresending fra LAN-grensesnitt ut på midio-wg0 (men tillat Midios egne Docker br-*/docker0 containere)
        for lif in client_ifaces:
            _run([NFT_BIN, "add", "rule", "ip", "filter", "MIDIO-WG", "iifname", lif, "oifname", WG_IFACE, "drop"], timeout=3.0)

    _ensure_docker_user_jump()

    # Egen inet forward-tabell for IPv6 (inkludert IPv6-lekkasjevern ved IPv4-only VPN) + fallback hvis Docker ikke kjører
    _run([NFT_BIN, "delete", "table", "inet", "midio_wg_forward"], timeout=2.5)
    du_exists = _run([NFT_BIN, "list", "chain", "ip", "filter", "DOCKER-USER"], timeout=2.5).returncode == 0
    fwd_lines: list[str] = [
        f'    iifname "{WG_IFACE}" ct state established,related accept',
    ]
    if not allow_vpn_inbound:
        fwd_lines.append(f'    iifname "{WG_IFACE}" drop')
    if gateway_enabled and client_ifaces:
        if_set = ", ".join(f'"{i}"' for i in client_ifaces)
        if ipv6_ok and has_tunnel_v6:
            fwd_lines.append(f'    meta nfproto ipv6 iifname {{ {if_set} }} oifname "{WG_IFACE}" accept')
        elif ipv6_ok and kill_switch and is_full_tunnel_v4:
            # Blokker IPv6-lekkasje for Gateway-klienter når VPN-tunnelen kun har IPv4
            fwd_lines.append(f"    meta nfproto ipv6 iifname {{ {if_set} }} ip6 daddr != {{ fe80::/10, fc00::/7, ff00::/8 }} drop")
        if not du_exists:
            fwd_lines.append(f'    meta nfproto ipv4 iifname {{ {if_set} }} oifname "{WG_IFACE}" accept')
            if kill_switch and is_full_tunnel_v4 and lan_ifaces:
                lan_set = ", ".join(f'"{i}"' for i in lan_ifaces)
                fwd_lines.append(
                    f'    meta nfproto ipv4 iifname {{ {lan_set} }} oifname != "{WG_IFACE}" '
                    "ip daddr != { 10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16, 169.254.0.0/16, 100.64.0.0/10, 224.0.0.0/4, 255.255.255.255 } drop"
                )
    elif not gateway_enabled and client_ifaces:
        if_set = ", ".join(f'"{i}"' for i in client_ifaces)
        fwd_lines.append(f'    iifname {{ {if_set} }} oifname "{WG_IFACE}" drop')

    fwd_script = (
        "table inet midio_wg_forward {\n"
        "  chain forward {\n"
        "    type filter hook forward priority filter - 4; policy accept;\n"
        + "\n".join(fwd_lines)
        + "\n  }\n}\n"
    )
    _run([NFT_BIN, "-f", "-"], input_text=fwd_script, timeout=4.0)


def cmd_status() -> dict[str, Any]:
    wg_installed = bool(WG_BIN and Path(WG_BIN).is_file() and WG_QUICK_BIN and Path(WG_QUICK_BIN).is_file())
    lan_topo = _discover_lan_interfaces()
    iface_exists = Path(f"/sys/class/net/{WG_IFACE}").exists()

    tunnel_ips: list[str] = []
    public_key = ""
    listen_port = 0
    peers_live: list[dict[str, Any]] = []
    rx_bytes = 0
    tx_bytes = 0
    latest_handshake_ts = 0

    if iface_exists and IP_BIN and Path(IP_BIN).is_file():
        ad = _run([IP_BIN, "-j", "addr", "show", "dev", WG_IFACE], timeout=2.5)
        if ad.returncode == 0 and (ad.stdout or "").strip():
            try:
                arr = json.loads(ad.stdout)
                if isinstance(arr, list) and arr:
                    for ai in arr[0].get("addr_info") or []:
                        loc = str(ai.get("local") or "").strip()
                        plen = ai.get("prefixlen")
                        if loc and plen is not None:
                            tunnel_ips.append(f"{loc}/{plen}")
            except ValueError:
                pass

    if iface_exists and wg_installed:
        _ensure_docker_user_jump()
        dump = _run([WG_BIN, "show", WG_IFACE, "dump"], timeout=3.0)
        if dump.returncode == 0 and (dump.stdout or "").strip():
            lines = (dump.stdout or "").strip().splitlines()
            if lines:
                hdr = lines[0].split("\t")
                if len(hdr) >= 3:
                    public_key = hdr[1].strip()
                    listen_port = int(hdr[2]) if hdr[2].isdigit() else 0
                for pln in lines[1:]:
                    cols = pln.split("\t")
                    if len(cols) < 8:
                        continue
                    p_pub = cols[0].strip()
                    p_ep = "" if cols[2].strip() == "(none)" else cols[2].strip()
                    p_allowed = [x.strip() for x in cols[3].split(",") if x.strip() and x.strip() != "(none)"]
                    p_hs = int(cols[4]) if cols[4].isdigit() else 0
                    p_rx = int(cols[5]) if cols[5].isdigit() else 0
                    p_tx = int(cols[6]) if cols[6].isdigit() else 0
                    p_ka = 0 if cols[7].strip() in {"off", "0"} or not cols[7].isdigit() else int(cols[7])
                    rx_bytes += p_rx
                    tx_bytes += p_tx
                    if p_hs > latest_handshake_ts:
                        latest_handshake_ts = p_hs
                    peers_live.append({
                        "public_key": p_pub,
                        "endpoint": p_ep,
                        "allowed_ips": p_allowed,
                        "latest_handshake_ts": p_hs,
                        "rx_bytes": p_rx,
                        "tx_bytes": p_tx,
                        "persistent_keepalive": p_ka,
                    })

    ip_fwd = False
    ip_fwd_path = Path("/proc/sys/net/ipv4/ip_forward")
    if ip_fwd_path.is_file():
        try:
            ip_fwd = ip_fwd_path.read_text(encoding="utf-8").strip() == "1"
        except OSError:
            pass

    now_ts = int(time.time())
    handshake_age_sec = (now_ts - latest_handshake_ts) if latest_handshake_ts > 0 else None

    return {
        "ok": True,
        "wg_installed": wg_installed,
        "active": bool(iface_exists),
        "iface": WG_IFACE if iface_exists else "",
        "public_key": public_key,
        "listen_port": listen_port,
        "tunnel_ips": tunnel_ips,
        "peers": peers_live,
        "rx_bytes": rx_bytes,
        "tx_bytes": tx_bytes,
        "latest_handshake_ts": latest_handshake_ts,
        "handshake_age_sec": handshake_age_sec,
        "handshake_ok": bool(latest_handshake_ts > 0 and (now_ts - latest_handshake_ts) < 210),
        "ip_forward": ip_fwd,
        "lan_ip": lan_topo["primary_lan_ip"],
        "lan_iface": lan_topo["primary_lan_iface"],
        "lan_cidrs": lan_topo["lan_cidrs"],
    }


def _teardown_interface_only() -> None:
    if WG_QUICK_BIN and Path(WG_QUICK_BIN).is_file() and WG_CONF_PATH.is_file():
        _run([WG_QUICK_BIN, "down", str(WG_CONF_PATH)], timeout=12.0)
    if Path(f"/sys/class/net/{WG_IFACE}").exists() and IP_BIN and Path(IP_BIN).is_file():
        _run([IP_BIN, "link", "delete", "dev", WG_IFACE], timeout=5.0)
    _clear_gateway_policy_routing()
    _restore_host_dns()


def cmd_stop() -> dict[str, Any]:
    _teardown_interface_only()
    clear_firewall_rules()
    try:
        WG_CONF_PATH.unlink(missing_ok=True)
    except OSError:
        pass
    return cmd_status()


def cmd_apply(raw_stdin: str) -> dict[str, Any]:
    if not WG_BIN or not Path(WG_BIN).is_file() or not WG_QUICK_BIN or not Path(WG_QUICK_BIN).is_file():
        return {
            "ok": False,
            "error": "wireguard-tools (wg / wg-quick) er ikke installert på verten. Kjør systemoppdatering eller installer wireguard-tools.",
        }

    try:
        payload = json.loads(raw_stdin)
    except ValueError as exc:
        return {"ok": False, "error": f"Ugyldig JSON til WireGuard-hook: {exc}"}
    if not isinstance(payload, dict):
        return {"ok": False, "error": "Ugyldig konfigurasjonsobjekt."}

    validated = _validate_structured_payload(payload)
    ipv6_ok = _host_ipv6_enabled()
    conf_text = build_sanitized_wg_quick_conf(validated, ipv6_supported=ipv6_ok)

    # Ta alltid ren nedkobling av gammel sesjon før ny konfigurasjon aktiveres
    _teardown_interface_only()

    WG_CONF_DIR.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(WG_CONF_DIR, 0o700)
    except OSError:
        pass
    tmp_conf = WG_CONF_PATH.with_suffix(".conf.tmp")
    fd = os.open(str(tmp_conf), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, conf_text.encode("utf-8"))
    finally:
        os.close(fd)
    os.chown(tmp_conf, 0, 0)
    os.chmod(tmp_conf, 0o600)
    tmp_conf.replace(WG_CONF_PATH)

    up_res = _run([WG_QUICK_BIN, "up", str(WG_CONF_PATH)], timeout=20.0)
    if up_res.returncode != 0:
        err_detail = (up_res.stderr or up_res.stdout or "wg-quick feilet").strip()[:260]
        _teardown_interface_only()
        clear_firewall_rules()
        return {"ok": False, "error": f"Kunne ikke starte WireGuard-tunnel: {err_detail}"}

    if Path(NMCLI_BIN).is_file():
        _run([NMCLI_BIN, "device", "set", WG_IFACE, "managed", "no"], timeout=3.0)

    opts = validated["options"]
    iface = validated["interface"]
    all_allowed: list[str] = []
    for p in validated["peers"]:
        for c in p["allowed_ips"]:
            if c not in all_allowed:
                all_allowed.append(c)

    is_full_v4 = any(
        ipaddress.ip_network(c, strict=False) == ipaddress.IPv4Network("0.0.0.0/0")
        for c in all_allowed
        if ":" not in c
    )
    has_tunnel_v6 = ipv6_ok and any(ipaddress.ip_interface(a).version == 6 for a in iface["addresses"])

    if opts["routing_mode"] == "gateway_only":
        _setup_gateway_only_policy_routing(all_allowed, iface["dns"], ipv6_supported=ipv6_ok)
    else:
        _apply_host_dns(iface["dns"], is_full_tunnel=is_full_v4)

    lan_topo = _discover_lan_interfaces()
    apply_firewall_and_gateway(
        gateway_enabled=bool(opts["gateway_enabled"]),
        routing_mode=str(opts["routing_mode"]),
        kill_switch=bool(opts["kill_switch"]),
        allow_vpn_inbound=bool(opts["allow_vpn_inbound"]),
        is_full_tunnel_v4=is_full_v4,
        has_tunnel_v6=has_tunnel_v6,
        dns_ips=iface["dns"],
        lan_topo=lan_topo,
    )

    # Trigger umiddelbar handshake-pakke mot endepunkt dersom mulig
    if WG_BIN and Path(WG_BIN).is_file():
        for d_ip in iface["dns"][:1]:
            _run(["/bin/ping", "-c", "1", "-W", "1", "-I", WG_IFACE, d_ip], timeout=2.0)

    st = cmd_status()
    st["applied_options"] = opts
    return st


def main() -> int:
    parser = argparse.ArgumentParser(description="Midio WireGuard Client & LAN Gateway Hook")
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("status")
    sub.add_parser("apply")
    sub.add_parser("stop")

    args = parser.parse_args()
    try:
        if args.action == "status":
            out = cmd_status()
        elif args.action == "stop":
            out = cmd_stop()
        elif args.action == "apply":
            stdin_data = sys.stdin.read(262_144)
            out = cmd_apply(stdin_data)
        else:
            out = {"ok": False, "error": "Ukjent kommando."}
    except ValueError as exc:
        out = {"ok": False, "error": str(exc)}
    except Exception as exc:
        out = {"ok": False, "error": f"WireGuard-feil: {exc}"}

    sys.stdout.write(json.dumps(out, ensure_ascii=False) + "\n")
    sys.stdout.flush()
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())

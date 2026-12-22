#!/usr/bin/env python3
"""Privilegert Zero Trust NAS-monteringshook for Midios isolerte Lydbok-arkiv (/var/lib/midio/audiobooks-nas).

Kjøres som root:root (0755) via eksakt sudoers-regel uten wildcards:
  sudo -n /usr/bin/python3 /opt/midio/hostd/hooks/manage_audiobook_nas.py status
  sudo -n /usr/bin/python3 /opt/midio/hostd/hooks/manage_audiobook_nas.py mount    (JSON-konfig på stdin)
  sudo -n /usr/bin/python3 /opt/midio/hostd/hooks/manage_audiobook_nas.py unmount
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import socket
import subprocess
import sys
from pathlib import Path
from typing import Any

NAS_MOUNT_POINT = Path("/var/lib/midio/audiobooks-nas")
_HOST_RE = re.compile(r"^[a-zA-Z0-9]([a-zA-Z0-9.-]{0,118}[a-zA-Z0-9])?$")
_SHARE_RE = re.compile(r"^[a-zA-Z0-9._ /+-]{1,180}$")
_SAFE_USER_RE = re.compile(r"^[a-zA-Z0-9._@-]{1,96}$")
_TAILSCALE_NET = ipaddress.ip_network("100.64.0.0/10")


def _emit(payload: dict[str, Any], code: int = 0) -> "None":
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()
    raise SystemExit(code)


def _is_allowed_nas_ip(ip_str: str) -> bool:
    try:
        ip = ipaddress.ip_address(ip_str)
    except ValueError:
        return False
    if ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_unspecified:
        return False
    if isinstance(ip, ipaddress.IPv4Address) and ip in _TAILSCALE_NET:
        return True
    return bool(ip.is_private)


def _resolve_nas_ip(host: str) -> str:
    clean = (host or "").strip().lower().rstrip(".")
    if not clean:
        raise ValueError("Mangler NAS-adresse (IP eller vertsnavn).")
    try:
        ip_obj = ipaddress.ip_address(clean)
        if not _is_allowed_nas_ip(str(ip_obj)):
            raise ValueError("NAS-adressen må være på lokalnettet (LAN) eller Tailscale.")
        return str(ip_obj)
    except ValueError as exc:
        if "lokalnettet" in str(exc):
            raise
    if not _HOST_RE.match(clean):
        raise ValueError("Ugyldig vertsnavn for NAS.")
    try:
        infos = socket.getaddrinfo(clean, None, family=socket.AF_INET)
    except OSError:
        infos = []
    if not infos and clean.endswith(".local"):
        avahi = subprocess.run(
            ["/usr/bin/avahi-resolve-host-name", "-4", clean],
            capture_output=True,
            text=True,
            timeout=3.0,
            check=False,
        )
        if avahi.returncode == 0 and avahi.stdout.strip():
            parts = avahi.stdout.strip().split()
            if len(parts) >= 2 and _is_allowed_nas_ip(parts[-1]):
                return parts[-1]
    if not infos:
        raise ValueError(f"Fant ikke NAS-verten «{clean}» på lokalnettet.")
    resolved = str(infos[0][4][0])
    if not _is_allowed_nas_ip(resolved):
        raise ValueError("NAS-adressen peker utenfor privat nettverk og ble blokkert.")
    return resolved


def _read_mount_status() -> dict[str, Any]:
    target = str(NAS_MOUNT_POINT)
    try:
        proc_mounts = Path("/proc/mounts").read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        proc_mounts = []
    for line in proc_mounts:
        parts = line.split()
        if len(parts) >= 3:
            mp = parts[1].replace("\\040", " ")
            if mp == target:
                return {
                    "mounted": True,
                    "source": parts[0].replace("\\040", " "),
                    "target": target,
                    "fstype": parts[2],
                }
    return {"mounted": False, "source": "", "target": target, "fstype": ""}


def _unmount_if_mounted() -> tuple[bool, str]:
    st = _read_mount_status()
    if not st["mounted"]:
        return True, ""
    res = subprocess.run(
        ["/usr/bin/umount", str(NAS_MOUNT_POINT)],
        capture_output=True,
        text=True,
        timeout=8.0,
        check=False,
    )
    if res.returncode == 0 or not _read_mount_status()["mounted"]:
        return True, ""
    lazy = subprocess.run(
        ["/usr/bin/umount", "-l", str(NAS_MOUNT_POINT)],
        capture_output=True,
        text=True,
        timeout=5.0,
        check=False,
    )
    if lazy.returncode == 0 or not _read_mount_status()["mounted"]:
        return True, ""
    return False, (res.stderr or lazy.stderr or "Kunne ikke avmontere NAS-mappen.").strip()[:200]


def _handle_mount() -> None:
    raw_in = sys.stdin.read(16_384)
    try:
        cfg = json.loads(raw_in or "{}")
    except ValueError:
        _emit({"ok": False, "error": "Ugyldig JSON-konfigurasjon."}, 1)

    proto = str(cfg.get("protocol") or "smb").strip().lower()
    if proto not in {"smb", "nfs"}:
        _emit({"ok": False, "error": "Protokoll må være 'smb' eller 'nfs'."}, 1)

    try:
        nas_ip = _resolve_nas_ip(str(cfg.get("host") or ""))
    except ValueError as exc:
        _emit({"ok": False, "error": str(exc)}, 1)

    raw_share = str(cfg.get("share") or "").strip().replace("\\", "/").strip("/")
    if not raw_share or ".." in raw_share.split("/") or not _SHARE_RE.match(raw_share):
        _emit({"ok": False, "error": "Ugyldig mappenavn/share på NAS (f.eks. Lydboker eller media/audiobooks)."}, 1)

    uid = max(0, min(65534, int(cfg.get("uid") or 1000)))
    gid = max(0, min(65534, int(cfg.get("gid") or 1000)))

    NAS_MOUNT_POINT.mkdir(parents=True, exist_ok=True)
    ok_u, err_u = _unmount_if_mounted()
    if not ok_u:
        _emit({"ok": False, "error": err_u}, 1)

    mount_bin = "/usr/bin/mount" if Path("/usr/bin/mount").is_file() else "/bin/mount"

    if proto == "nfs":
        src = f"{nas_ip}:/{raw_share}"
        opts = "ro,nosuid,nodev,noexec,soft,timeo=50,retrans=2"
        res = subprocess.run(
            [mount_bin, "-t", "nfs", "-o", opts, src, str(NAS_MOUNT_POINT)],
            capture_output=True,
            text=True,
            timeout=14.0,
            check=False,
        )
        if res.returncode != 0:
            err_msg = (res.stderr or res.stdout or "NFS-montering feilet.").strip()[:220]
            _emit({"ok": False, "error": f"NFS-montering feilet: {err_msg}"}, 1)
        _emit({"ok": True, **_read_mount_status()})

    # SMB / CIFS
    username = str(cfg.get("username") or "").strip()
    password = str(cfg.get("password") or "").replace("\r", "").replace("\n", "")
    domain = str(cfg.get("domain") or "").strip()
    if username and not _SAFE_USER_RE.match(username):
        _emit({"ok": False, "error": "Ugyldige tegn i SMB-brukernavn."}, 1)
    if domain and not _SAFE_USER_RE.match(domain):
        _emit({"ok": False, "error": "Ugyldige tegn i SMB-domene."}, 1)

    run_dir = Path("/run/midio")
    run_dir.mkdir(parents=True, exist_ok=True)
    cred_path = run_dir / f".ab_cifs_cred_{os.getpid()}"
    src = f"//{nas_ip}/{raw_share}"
    last_err = ""
    try:
        if username:
            fd = os.open(str(cred_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(f"username={username}\n")
                fh.write(f"password={password}\n")
                if domain:
                    fh.write(f"domain={domain}\n")
            auth_opt = f"credentials={cred_path}"
        else:
            auth_opt = "guest"

        for smb_ver in ("3.0", "2.1"):
            opts = (
                f"ro,nosuid,nodev,noexec,iocharset=utf8,uid={uid},gid={gid},"
                f"file_mode=0444,dir_mode=0555,vers={smb_ver},{auth_opt}"
            )
            res = subprocess.run(
                [mount_bin, "-t", "cifs", "-o", opts, src, str(NAS_MOUNT_POINT)],
                capture_output=True,
                text=True,
                timeout=14.0,
                check=False,
            )
            if res.returncode == 0 and _read_mount_status()["mounted"]:
                _emit({"ok": True, **_read_mount_status()})
            last_err = (res.stderr or res.stdout or "").strip()[:220]
    finally:
        try:
            cred_path.unlink(missing_ok=True)
        except OSError:
            pass

    _emit({"ok": False, "error": f"SMB-montering feilet: {last_err or 'Sjekk brukernavn, passord og delt mappenavn.'}"}, 1)


def main() -> None:
    action = sys.argv[1].strip().lower() if len(sys.argv) > 1 else "status"
    if action == "status":
        _emit({"ok": True, **_read_mount_status()})
    elif action == "unmount":
        ok, err = _unmount_if_mounted()
        if not ok:
            _emit({"ok": False, "error": err}, 1)
        _emit({"ok": True, **_read_mount_status()})
    elif action == "mount":
        _handle_mount()
    else:
        _emit({"ok": False, "error": "Ugyldig kommando."}, 1)


if __name__ == "__main__":
    main()

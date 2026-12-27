#!/usr/bin/env python3
"""Privilegert Zero Trust SMB/CIFS- og NFS-monteringshook for Midio Musikk, Lydbøker og Filmer.

Støtter kun tre strengt hvitelistede, skrivebeskyttede mål:
  - target='audiobooks' -> /var/lib/midio/audiobooks-nas
  - target='music'      -> /var/lib/midio/owntone-media/SMB
  - target='movies'     -> /var/lib/midio/movies-nas

Kjøres som root:root (0755) via eksakte sudoers-regler uten wildcards:
  sudo -n /usr/bin/python3 /opt/midio/hostd/hooks/manage_audiobook_nas.py status
  sudo -n /usr/bin/python3 /opt/midio/hostd/hooks/manage_audiobook_nas.py status --target music
  sudo -n /usr/bin/python3 /opt/midio/hostd/hooks/manage_audiobook_nas.py status --target movies
  sudo -n /usr/bin/python3 /opt/midio/hostd/hooks/manage_audiobook_nas.py mount    (JSON-konfig på stdin)
  sudo -n /usr/bin/python3 /opt/midio/hostd/hooks/manage_audiobook_nas.py unmount
  sudo -n /usr/bin/python3 /opt/midio/hostd/hooks/manage_audiobook_nas.py unmount --target music
  sudo -n /usr/bin/python3 /opt/midio/hostd/hooks/manage_audiobook_nas.py unmount --target movies
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import socket
import subprocess
import sys
import urllib.parse
from pathlib import Path
from typing import Any

MOUNT_TARGETS: dict[str, Path] = {
    "audiobooks": Path("/var/lib/midio/audiobooks-nas"),
    "music": Path("/var/lib/midio/owntone-media/SMB"),
    "movies": Path("/var/lib/midio/movies-nas"),
}
NAS_MOUNT_POINT = MOUNT_TARGETS["audiobooks"]

_HOST_RE = re.compile(r"^[a-zA-Z0-9]([a-zA-Z0-9.-]{0,118}[a-zA-Z0-9])?$")
_SHARE_RE = re.compile(r"^[a-zA-Z0-9._ /+()&'ÆØÅæøåÄÖÜäöüß$-]{1,220}$")
_SAFE_USER_RE = re.compile(r"^[a-zA-Z0-9._@$-]{1,96}$")
_SAFE_DOMAIN_RE = re.compile(r"^[a-zA-Z0-9._-]{1,64}$")
_SLOT_ID_RE = re.compile(r"^nas_[a-z0-9]{1,16}$")
_TAILSCALE_NET = ipaddress.ip_network("100.64.0.0/10")
_SMB_VERSIONS = ("3.1.1", "3.0", "2.1", "2.0")


def _emit(payload: dict[str, Any], code: int = 0) -> "None":
    sys.stdout.write(json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stdout.flush()
    raise SystemExit(code)


def _resolve_target_point(raw_target: str | None) -> tuple[str, Path]:
    key = str(raw_target or "audiobooks").strip().lower()
    if key not in MOUNT_TARGETS:
        _emit({"ok": False, "error": "Ugyldig monteringsmål."}, 1)
    return key, MOUNT_TARGETS[key]


def _resolve_slot_mount_point(base_mp: Path, raw_slot_id: str | None) -> tuple[str, Path]:
    slot = str(raw_slot_id or "").strip().lower()
    if not slot:
        return "", base_mp
    if not _SLOT_ID_RE.match(slot):
        _emit({"ok": False, "error": "Ugyldig tilkoblings-ID (slot_id)."}, 1)
    cand = base_mp / slot
    if cand.is_symlink():
        _emit({"ok": False, "error": "Symlink i monteringssti ble avvist."}, 1)
    return slot, cand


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


def parse_smb_location_fields(raw_host: str, raw_share: str, raw_subdir: str = "") -> tuple[str, str, str]:
    """Normaliserer fleksibel brukerinput (f.eks. //server/share/sub, \\\\server\\share, smb://server/share, server:/nfs/filmer)."""
    h = str(raw_host or "").strip()
    s = str(raw_share or "").strip().replace("\\", "/")
    sub = str(raw_subdir or "").strip().replace("\\", "/").strip("/")

    if h.lower().startswith(("smb://", "cifs://", "nfs://")):
        sp = urllib.parse.urlsplit(h)
        h = (sp.hostname or "").strip()
        url_path = urllib.parse.unquote(sp.path or "").strip("/")
        if url_path:
            segs = [p for p in url_path.split("/") if p]
            if not s and segs:
                if h and raw_host.strip().lower().startswith("nfs://"):
                    s = "/".join(segs)
                else:
                    s = segs[0]
                    if len(segs) > 1:
                        extra = "/".join(segs[1:])
                        sub = f"{extra}/{sub}".strip("/") if sub else extra
            elif s and not sub and len(segs) > 1 and segs[0].lower() == s.strip("/").lower():
                sub = "/".join(segs[1:])
    elif ":/" in h and not h.startswith(("/", "\\")):
        host_part, path_part = h.split(":/", 1)
        h = host_part.strip()
        nfs_clean = path_part.strip().strip("/")
        if nfs_clean and not s:
            s = nfs_clean
    else:
        h_norm = h.replace("\\", "/")
        if h_norm.startswith("//") or "/" in h_norm.strip("/"):
            segs = [p for p in h_norm.strip("/").split("/") if p]
            if segs:
                h = segs[0]
                if len(segs) >= 2 and not s:
                    s = segs[1]
                    if len(segs) > 2:
                        extra = "/".join(segs[2:])
                        sub = f"{extra}/{sub}".strip("/") if sub else extra

    s_norm = s.strip("/")
    if s_norm.lower().startswith(("smb://", "cifs://")):
        sp = urllib.parse.urlsplit(s_norm)
        if not h and sp.hostname:
            h = sp.hostname
        s_norm = urllib.parse.unquote(sp.path or "").strip("/")
    elif s.startswith("//"):
        segs = [p for p in s_norm.split("/") if p]
        if not h and len(segs) >= 2:
            h = segs[0]
            s_norm = "/".join(segs[1:])

    h_clean = h.strip().lower().rstrip("./")
    return h_clean, s_norm, sub


def _resolve_nas_ip(host: str) -> str:
    clean = (host or "").strip().lower().rstrip(".")
    if not clean:
        raise ValueError("Mangler serveradresse (IP eller vertsnavn, f.eks. 192.168.16.10 eller nas.local).")
    try:
        ip_obj = ipaddress.ip_address(clean)
        if not _is_allowed_nas_ip(str(ip_obj)):
            raise ValueError("SMB/NAS-adressen må være på lokalnettet (LAN) eller Tailscale.")
        return str(ip_obj)
    except ValueError as exc:
        if "lokalnettet" in str(exc):
            raise
    if not _HOST_RE.match(clean):
        raise ValueError("Ugyldig vertsnavn for SMB/NAS-server.")
    try:
        infos = socket.getaddrinfo(clean, None, family=socket.AF_INET)
    except OSError:
        infos = []
    if not infos and (clean.endswith(".local") or "." not in clean):
        cand_mdns = clean if clean.endswith(".local") else f"{clean}.local"
        if Path("/usr/bin/avahi-resolve-host-name").is_file():
            avahi = subprocess.run(
                ["/usr/bin/avahi-resolve-host-name", "-4", cand_mdns],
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
        raise ValueError(f"Fant ikke serveren «{clean}» på lokalnettet. Prøv direkte IP-adresse (f.eks. 192.168.x.x).")
    resolved = str(infos[0][4][0])
    if not _is_allowed_nas_ip(resolved):
        raise ValueError("SMB/NAS-adressen peker utenfor privat nettverk og ble blokkert.")
    return resolved


def _read_mount_status(mount_point: Path) -> dict[str, Any]:
    target = str(mount_point)
    try:
        proc_mounts = Path("/proc/mounts").read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        proc_mounts = []
    for line in proc_mounts:
        parts = line.split()
        if len(parts) >= 3:
            mp = parts[1].replace("\\040", " ")
            if mp == target:
                opts_list = parts[3].split(",") if len(parts) >= 4 else []
                return {
                    "mounted": True,
                    "writable": "rw" in opts_list,
                    "source": parts[0].replace("\\040", " "),
                    "target": target,
                    "fstype": parts[2],
                }
    return {"mounted": False, "writable": False, "source": "", "target": target, "fstype": ""}


def _read_target_mounts_summary(base_mp: Path) -> dict[str, Any]:
    base_str = str(base_mp)
    prefix = base_str + "/"
    try:
        proc_mounts = Path("/proc/mounts").read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        proc_mounts = []

    mounts: dict[str, dict[str, Any]] = {}
    for line in proc_mounts:
        parts = line.split()
        if len(parts) < 3:
            continue
        mp = parts[1].replace("\\040", " ")
        slot_key = ""
        if mp == base_str:
            slot_key = "legacy"
        elif mp.startswith(prefix):
            rel = mp[len(prefix) :]
            if "/" not in rel and _SLOT_ID_RE.match(rel):
                slot_key = rel
        if not slot_key:
            continue
        opts_list = parts[3].split(",") if len(parts) >= 4 else []
        mounts[slot_key] = {
            "mounted": True,
            "slot_id": "" if slot_key == "legacy" else slot_key,
            "writable": "rw" in opts_list,
            "source": parts[0].replace("\\040", " "),
            "target": mp,
            "fstype": parts[2],
        }

    if not mounts:
        return {
            "mounted": False,
            "mounted_count": 0,
            "writable": False,
            "source": "",
            "sources": [],
            "target": base_str,
            "fstype": "",
            "mounts": {},
        }

    ordered = list(mounts.values())
    sources = [m["source"] for m in ordered if m.get("source")]
    return {
        "mounted": True,
        "mounted_count": len(ordered),
        "writable": any(bool(m.get("writable")) for m in ordered),
        "source": sources[0] if sources else "",
        "sources": sources,
        "target": base_str,
        "fstype": ordered[0].get("fstype", ""),
        "mounts": mounts,
    }


def _cleanup_empty_slot_dir(slot_mp: Path, base_mp: Path) -> None:
    try:
        if slot_mp != base_mp and slot_mp.parent == base_mp and slot_mp.is_dir() and not slot_mp.is_symlink():
            if not _read_mount_status(slot_mp)["mounted"] and not any(slot_mp.iterdir()):
                slot_mp.rmdir()
    except OSError:
        pass


def _unmount_if_mounted(mount_point: Path) -> tuple[bool, str]:
    st = _read_mount_status(mount_point)
    if not st["mounted"]:
        return True, ""
    umount_bin = "/usr/bin/umount" if Path("/usr/bin/umount").is_file() else "/bin/umount"
    res = subprocess.run(
        [umount_bin, str(mount_point)],
        capture_output=True,
        text=True,
        timeout=8.0,
        check=False,
    )
    if res.returncode == 0 or not _read_mount_status(mount_point)["mounted"]:
        return True, ""
    lazy = subprocess.run(
        [umount_bin, "-l", str(mount_point)],
        capture_output=True,
        text=True,
        timeout=5.0,
        check=False,
    )
    if lazy.returncode == 0 or not _read_mount_status(mount_point)["mounted"]:
        return True, ""
    return False, (res.stderr or lazy.stderr or "Kunne ikke koble fra nettverksmappen.").strip()[:200]


def _unmount_all_under_base(base_mp: Path) -> tuple[bool, str]:
    summary = _read_target_mounts_summary(base_mp)
    for slot_key, info in list((summary.get("mounts") or {}).items()):
        if slot_key == "legacy":
            continue
        mp_path = Path(info["target"])
        ok, err = _unmount_if_mounted(mp_path)
        if not ok:
            return False, err
        _cleanup_empty_slot_dir(mp_path, base_mp)
    ok_base, err_base = _unmount_if_mounted(base_mp)
    if not ok_base:
        return False, err_base
    if base_mp.is_dir():
        try:
            for child in list(base_mp.iterdir()):
                if _SLOT_ID_RE.match(child.name):
                    _cleanup_empty_slot_dir(child, base_mp)
        except OSError:
            pass
    return True, ""


def _verify_live_mount_directory(mount_point: Path) -> tuple[bool, str]:
    """Verifiserer at den monterte nettverksmappen faktisk kan leses (avslører ESTALE / frakoblet USB-disk bak Samba/NFS)."""
    try:
        os.stat(mount_point)
        os.listdir(mount_point)
        return True, ""
    except OSError as exc:
        _unmount_if_mounted(mount_point)
        if getattr(exc, "errno", None) == 116 or "stale" in str(exc).lower():
            return (
                False,
                "Den delte mappen på NAS-serveren svarer med ugyldig filhåndtak (Stale file handle). "
                "Sjekk at USB-disken på NAS-serveren er koblet til og montert på nytt.",
            )
        return False, f"Nettverksmappen ble montert, men kunne ikke leses: {exc}"


def _humanize_cifs_error(raw_err: str, *, is_anonymous: bool, share_path: str) -> str:
    low = (raw_err or "").lower()
    if "error(13)" in low or "permission denied" in low:
        if is_anonymous:
            return (
                "Tilgang avvist (Permission denied) ved anonym/gjestetilgang. "
                "Sjekk at gjestetilgang er aktivert på SMB-delingen, eller bytt til «Brukernavn og passord»."
            )
        return (
            "Tilgang avvist (Permission denied). Sjekk brukernavn, passord, eventuelt domene/workgroup "
            f"og at brukeren har lesetilgang til «{share_path}»."
        )
    if "error(2)" in low or "no such file or directory" in low or "bad_network_name" in low:
        return f"Fant ikke den delte mappen «{share_path}» på serveren. Sjekk share-navn og undermappe."
    if "error(111)" in low or "connection refused" in low:
        return "Tilkobling avvist (port 445). Sjekk at SMB/fildeling er aktivert på serveren."
    if "error(112)" in low or "error(113)" in low or "error(115)" in low or "host is down" in low or "timed out" in low:
        return "Fikk ikke svar fra SMB-serveren på lokalnettet (tidsavbrudd / vert utilgjengelig)."
    if "error(95)" in low or "operation not supported" in low:
        return "SMB-protokollversjonen støttes ikke av serveren. Prøv Automatisk eller SMB 2.1."
    if raw_err:
        return f"SMB-montering feilet: {raw_err}"
    return "SMB-montering feilet. Sjekk serveradresse, share-navn og tilgangsinnstillinger."


def _ordered_smb_versions(preferred: str) -> list[str]:
    pref = str(preferred or "auto").strip().lower()
    if pref in _SMB_VERSIONS:
        return [pref, *[v for v in _SMB_VERSIONS if v != pref]]
    return list(_SMB_VERSIONS)


def _write_cred_file(cred_path: Path, *, username: str, password: str, domain: str = "") -> None:
    fd = os.open(str(cred_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(f"username={username}\n")
        fh.write(f"password={password}\n")
        if domain:
            fh.write(f"domain={domain}\n")


def _handle_mount() -> None:
    raw_in = sys.stdin.read(16_384)
    try:
        cfg = json.loads(raw_in or "{}")
    except ValueError:
        _emit({"ok": False, "error": "Ugyldig JSON-konfigurasjon."}, 1)

    target_key, base_mp = _resolve_target_point(cfg.get("target"))
    slot_id, mount_point = _resolve_slot_mount_point(base_mp, cfg.get("slot_id"))

    sub_action = str(cfg.get("action") or "mount").strip().lower()
    if sub_action == "unmount_slot" or bool(cfg.get("unmount")):
        if slot_id:
            ok_s, err_s = _unmount_if_mounted(mount_point)
            if not ok_s:
                _emit({"ok": False, "error": err_s}, 1)
            _cleanup_empty_slot_dir(mount_point, base_mp)
        else:
            ok_a, err_a = _unmount_all_under_base(base_mp)
            if not ok_a:
                _emit({"ok": False, "error": err_a}, 1)
        _emit({"ok": True, "target_kind": target_key, "slot_id": slot_id, **_read_target_mounts_summary(base_mp)})

    proto = str(cfg.get("protocol") or "smb").strip().lower()
    if proto not in {"smb", "nfs"}:
        _emit({"ok": False, "error": "Protokoll må være 'smb' eller 'nfs'."}, 1)

    norm_host, norm_share, norm_subdir = parse_smb_location_fields(
        str(cfg.get("host") or ""),
        str(cfg.get("share") or ""),
        str(cfg.get("subdir") or ""),
    )

    try:
        nas_ip = _resolve_nas_ip(norm_host)
    except ValueError as exc:
        _emit({"ok": False, "error": str(exc)}, 1)

    combined_share = f"{norm_share}/{norm_subdir}".strip("/") if norm_subdir else norm_share
    if (
        not combined_share
        or ".." in combined_share.split("/")
        or any(ord(ch) < 32 for ch in combined_share)
        or not _SHARE_RE.match(combined_share)
    ):
        _emit(
            {
                "ok": False,
                "error": "Ugyldig delt mappenavn/share (f.eks. Musikk, media/Music eller Lydboker).",
            },
            1,
        )

    uid = max(0, min(65534, int(cfg.get("uid") or 1000)))
    gid = max(0, min(65534, int(cfg.get("gid") or 1000)))

    if target_key == "music":
        base_mp.parent.mkdir(parents=True, exist_ok=True)
    base_mp.mkdir(parents=True, exist_ok=True)

    # Hvis vi monterer i et flertilkoblings-spor (<base_mp>/<slot_id>), avmonter eventuell gammel direkte-mount på <base_mp> først
    if slot_id and _read_mount_status(base_mp)["mounted"]:
        ok_leg, err_leg = _unmount_if_mounted(base_mp)
        if not ok_leg:
            _emit({"ok": False, "error": err_leg}, 1)

    mount_point.mkdir(parents=True, exist_ok=True)

    ok_u, err_u = _unmount_if_mounted(mount_point)
    if not ok_u:
        _emit({"ok": False, "error": err_u}, 1)

    mount_bin = "/usr/bin/mount" if Path("/usr/bin/mount").is_file() else "/bin/mount"

    want_rw = target_key in {"music", "movies"} or bool(cfg.get("writable"))

    if proto == "nfs":
        if not (Path("/sbin/mount.nfs").is_file() or Path("/usr/sbin/mount.nfs").is_file()):
            _cleanup_empty_slot_dir(mount_point, base_mp)
            _emit(
                {
                    "ok": False,
                    "error": "Systempakken nfs-common (mount.nfs) er ikke installert på Midio-enheten.",
                },
                1,
            )
        src = f"{nas_ip}:/{combined_share}"
        nfs_modes = ["rw", "ro"] if want_rw else ["ro"]
        last_nfs_err = ""
        for m_flag in nfs_modes:
            opts = f"{m_flag},nosuid,nodev,noexec,soft,timeo=50,retrans=2"
            res = subprocess.run(
                [mount_bin, "-t", "nfs", "-o", opts, src, str(mount_point)],
                capture_output=True,
                text=True,
                timeout=14.0,
                check=False,
            )
            if res.returncode == 0 and _read_mount_status(mount_point)["mounted"]:
                ok_live, live_err = _verify_live_mount_directory(mount_point)
                if not ok_live:
                    _cleanup_empty_slot_dir(mount_point, base_mp)
                    _emit({"ok": False, "error": live_err}, 1)
                slot_st = _read_mount_status(mount_point)
                summary_st = _read_target_mounts_summary(base_mp)
                _emit(
                    {
                        "ok": True,
                        "target_kind": target_key,
                        "slot_id": slot_id,
                        **summary_st,
                        "source": slot_st["source"],
                        "slot_mount": slot_st,
                    }
                )
            last_nfs_err = (res.stderr or res.stdout or "NFS-montering feilet.").strip()[:220]
        _cleanup_empty_slot_dir(mount_point, base_mp)
        _emit({"ok": False, "error": f"NFS-montering feilet: {last_nfs_err}"}, 1)

    # SMB / CIFS
    if not (Path("/sbin/mount.cifs").is_file() or Path("/usr/sbin/mount.cifs").is_file()):
        _cleanup_empty_slot_dir(mount_point, base_mp)
        _emit(
            {
                "ok": False,
                "error": "Systempakken cifs-utils (mount.cifs) mangler på Midio-enheten. Kjør systemoppdatering.",
            },
            1,
        )

    raw_auth_mode = str(cfg.get("auth_mode") or "").strip().lower()
    username = str(cfg.get("username") or "").strip()
    password = str(cfg.get("password") or "").replace("\r", "").replace("\n", "")
    domain = str(cfg.get("domain") or "").strip()

    if raw_auth_mode == "anonymous":
        is_anonymous = True
        username = ""
        password = ""
    elif raw_auth_mode == "credentials":
        is_anonymous = False
        if not username:
            _cleanup_empty_slot_dir(mount_point, base_mp)
            _emit({"ok": False, "error": "Skriv inn SMB-brukernavn, eller velg «Anonym / Gjest»."}, 1)
    else:
        is_anonymous = not bool(username)

    if username and not _SAFE_USER_RE.match(username):
        _cleanup_empty_slot_dir(mount_point, base_mp)
        _emit({"ok": False, "error": "Ugyldige tegn i SMB-brukernavn."}, 1)
    if domain and not _SAFE_DOMAIN_RE.match(domain):
        _cleanup_empty_slot_dir(mount_point, base_mp)
        _emit({"ok": False, "error": "Ugyldige tegn i SMB-domene / workgroup."}, 1)

    versions_to_try = _ordered_smb_versions(str(cfg.get("smb_version") or "auto"))
    run_dir = Path("/run/midio")
    run_dir.mkdir(parents=True, exist_ok=True)
    cred_path = run_dir / f".cifs_cred_{target_key}_{slot_id or 'root'}_{os.getpid()}"
    src = f"//{nas_ip}/{combined_share}"
    rw_opts = (
        f"rw,nosuid,nodev,noexec,iocharset=utf8,uid={uid},gid={gid},"
        f"file_mode=0664,dir_mode=0775,actimeo=5,echo_interval=15"
    )
    ro_opts = (
        f"ro,nosuid,nodev,noexec,iocharset=utf8,uid={uid},gid={gid},"
        f"file_mode=0444,dir_mode=0555,actimeo=5,echo_interval=15"
    )
    base_opts_candidates = [rw_opts, ro_opts] if want_rw else [ro_opts]
    last_err = ""
    try:
        if not is_anonymous:
            _write_cred_file(cred_path, username=username, password=password, domain=domain)
            auth_strategies = [f"credentials={cred_path}"]
        else:
            # Multi-strategi for anonym/gjest: dekker Samba 'Bad User', Windows, Synology, QNAP, TrueNAS og macOS
            _write_cred_file(cred_path, username="guest", password="", domain=domain)
            auth_strategies = [
                "guest",
                f"guest,credentials={cred_path}",
                "guest,sec=none",
            ]

        for base_opts in base_opts_candidates:
            timed_out = False
            for smb_ver in versions_to_try:
                for auth_opt in auth_strategies:
                    opts = f"{base_opts},vers={smb_ver},{auth_opt}"
                    res = subprocess.run(
                        [mount_bin, "-t", "cifs", "-o", opts, src, str(mount_point)],
                        capture_output=True,
                        text=True,
                        timeout=12.0,
                        check=False,
                    )
                    if res.returncode == 0 and _read_mount_status(mount_point)["mounted"]:
                        ok_live, live_err = _verify_live_mount_directory(mount_point)
                        if not ok_live:
                            _cleanup_empty_slot_dir(mount_point, base_mp)
                            _emit({"ok": False, "error": live_err}, 1)
                        slot_st = _read_mount_status(mount_point)
                        summary_st = _read_target_mounts_summary(base_mp)
                        _emit(
                            {
                                "ok": True,
                                "target_kind": target_key,
                                "slot_id": slot_id,
                                "smb_version": smb_ver,
                                "auth_mode": "anonymous" if is_anonymous else "credentials",
                                **summary_st,
                                "source": slot_st["source"],
                                "slot_mount": slot_st,
                            }
                        )
                    err_txt = (res.stderr or res.stdout or "").strip()[:220]
                    if err_txt:
                        last_err = err_txt
                    # Hvis verten ikke svarer på nettverket (timeout/host down), ikke kast bort tid på alle kombinasjoner
                    low_e = err_txt.lower()
                    if "error(112)" in low_e or "error(113)" in low_e or "error(115)" in low_e or "timed out" in low_e:
                        timed_out = True
                        break
                if timed_out:
                    break
            if timed_out:
                break
    finally:
        try:
            cred_path.unlink(missing_ok=True)
        except OSError:
            pass

    _cleanup_empty_slot_dir(mount_point, base_mp)
    _emit(
        {
            "ok": False,
            "error": _humanize_cifs_error(last_err, is_anonymous=is_anonymous, share_path=combined_share),
        },
        1,
    )


def _parse_cli_target(argv: list[str]) -> str:
    if len(argv) >= 4 and argv[2] == "--target":
        return argv[3].strip().lower()
    return "audiobooks"


def main() -> None:
    action = sys.argv[1].strip().lower() if len(sys.argv) > 1 else "status"
    if action == "status":
        target_key, mp = _resolve_target_point(_parse_cli_target(sys.argv))
        _emit({"ok": True, "target_kind": target_key, **_read_target_mounts_summary(mp)})
    elif action == "unmount":
        target_key, mp = _resolve_target_point(_parse_cli_target(sys.argv))
        ok, err = _unmount_all_under_base(mp)
        if not ok:
            _emit({"ok": False, "error": err}, 1)
        _emit({"ok": True, "target_kind": target_key, **_read_target_mounts_summary(mp)})
    elif action == "mount":
        _handle_mount()
    else:
        _emit({"ok": False, "error": "Ugyldig kommando."}, 1)


if __name__ == "__main__":
    main()

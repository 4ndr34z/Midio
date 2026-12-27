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

import fcntl
import ipaddress
import json
import os
import re
import shutil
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


_BROWSE_HIDDEN_DIRS = {
    "@eadir",
    "#recycle",
    "$recycle.bin",
    "system volume information",
    "__macosx",
    "lost+found",
    ".trash-1000",
    ".trashes",
    ".fseventsd",
    ".spotlight-v100",
}
_BROWSE_MEDIA_EXTS: dict[str, set[str]] = {
    "movies": {".mp4", ".mkv", ".m4v", ".mov", ".webm", ".avi", ".ts", ".m2ts", ".mpg", ".mpeg", ".vob", ".iso"},
    "audiobooks": {".m4b", ".m4a", ".mp3", ".ogg", ".opus", ".flac", ".aac", ".wav"},
    "music": {".flac", ".mp3", ".m4a", ".alac", ".wav", ".aiff", ".aif", ".ogg", ".opus", ".aac", ".wma", ".dsf", ".dff"},
}


def _natural_sort_key(text: str) -> list[Any]:
    return [int(tok) if tok.isdigit() else tok.lower() for tok in re.split(r"(\d+)", text or "")]


def _is_hidden_browse_name(name: str) -> bool:
    clean = (name or "").strip()
    if not clean or clean.startswith("."):
        return True
    return clean.lower() in _BROWSE_HIDDEN_DIRS


def scan_local_browse_directory(
    mount_root: Path,
    norm_subdir: str,
    *,
    target_key: str = "movies",
    norm_host: str = "",
    norm_share: str = "",
    proto: str = "smb",
) -> dict[str, Any]:
    """Leser og sorterer undermapper i en montert nettverksmappe (ikke-tomme mapper først)."""
    root_real = mount_root.resolve()
    target_dir = (mount_root / norm_subdir) if norm_subdir else mount_root
    try:
        target_real = target_dir.resolve()
    except OSError as exc:
        raise ValueError(f"Kunne ikke lese mappen: {exc}") from exc

    if target_real != root_real and not target_real.is_relative_to(root_real):
        raise ValueError("Ugyldig undermappe (utenfor delt rotmappe).")
    if not target_real.exists() or not target_real.is_dir():
        disp = f"{norm_share}/{norm_subdir}".strip("/")
        raise ValueError(f"Fant ikke undermappen «{disp}» på serveren.")

    media_exts = _BROWSE_MEDIA_EXTS.get(target_key, _BROWSE_MEDIA_EXTS["movies"])
    child_dirs: list[tuple[str, Path]] = []
    current_media_count = 0
    sample_files: list[str] = []

    try:
        with os.scandir(target_real) as it:
            for de in it:
                name = de.name
                if _is_hidden_browse_name(name):
                    continue
                try:
                    if de.is_symlink():
                        continue
                    if de.is_dir(follow_symlinks=False):
                        child_dirs.append((name, Path(de.path)))
                    elif de.is_file(follow_symlinks=False):
                        ext = os.path.splitext(name)[1].lower()
                        if ext in media_exts:
                            current_media_count += 1
                            if len(sample_files) < 5:
                                sample_files.append(name)
                except OSError:
                    continue
    except OSError as exc:
        raise ValueError(f"Kunne ikke lese innholdet i mappen: {exc}") from exc

    child_dirs.sort(key=lambda pair: _natural_sort_key(pair[0]))

    entries: list[dict[str, Any]] = []
    for idx, (c_name, c_path) in enumerate(child_dirs[:180]):
        sub_rel = f"{norm_subdir}/{c_name}".strip("/") if norm_subdir else c_name
        sub_folders = 0
        media_files = 0
        any_visible = False
        has_more = False
        if idx < 120:
            try:
                with os.scandir(c_path) as sub_it:
                    inspected = 0
                    for s_de in sub_it:
                        s_name = s_de.name
                        if _is_hidden_browse_name(s_name):
                            continue
                        any_visible = True
                        inspected += 1
                        if inspected > 80:
                            has_more = True
                            break
                        try:
                            if s_de.is_symlink():
                                continue
                            if s_de.is_dir(follow_symlinks=False):
                                sub_folders += 1
                            elif s_de.is_file(follow_symlinks=False):
                                if os.path.splitext(s_name)[1].lower() in media_exts:
                                    media_files += 1
                        except OSError:
                            continue
            except OSError:
                any_visible = True
        else:
            any_visible = True

        is_empty = not any_visible
        entries.append(
            {
                "kind": "dir",
                "name": c_name,
                "share": norm_share,
                "subdir": sub_rel,
                "subfolder_count": sub_folders,
                "media_count": media_files,
                "has_more": has_more,
                "is_empty": is_empty,
            }
        )

    # Sorter ikke-tomme mapper med undermapper/mediefiler øverst, og tomme plassholdermapper (f.eks. sda..sdz) nederst
    entries.sort(
        key=lambda e: (
            1 if e["is_empty"] else 0,
            0 if (e["media_count"] > 0 or e["subfolder_count"] > 0) else 1,
            _natural_sort_key(e["name"]),
        )
    )

    parent_subdir: str | None = None
    if norm_subdir:
        parts = [p for p in norm_subdir.split("/") if p]
        parent_subdir = "/".join(parts[:-1])

    return {
        "ok": True,
        "mode": "folders",
        "target": target_key,
        "protocol": proto,
        "host": norm_host,
        "share": norm_share,
        "subdir": norm_subdir,
        "parent_subdir": parent_subdir,
        "current_media_count": current_media_count,
        "sample_files": sample_files,
        "entries": entries,
    }


def _find_mounted_shares_for_ip(nas_ip: str, proto: str) -> list[dict[str, Any]]:
    """Finner allerede monterte shares/exports fra /proc/mounts for angitt IP."""
    try:
        lines = Path("/proc/mounts").read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    found: list[dict[str, Any]] = []
    for line in lines:
        parts = line.split()
        if len(parts) < 3:
            continue
        src = parts[0].replace("\\040", " ")
        mp = parts[1].replace("\\040", " ")
        fstype = parts[2].lower()
        if not mp.startswith("/var/lib/midio/"):
            continue
        if proto == "smb" and fstype in {"cifs", "smb3"}:
            pref = f"//{nas_ip}/"
            if src.lower().startswith(pref.lower()):
                rel = src[len(pref) :].strip("/")
                if rel:
                    found.append({"rel": rel, "mp": Path(mp), "source": src})
        elif proto == "nfs" and fstype.startswith("nfs"):
            pref = f"{nas_ip}:"
            if src.lower().startswith(pref.lower()):
                rel = src[len(pref) :].strip("/")
                if rel:
                    found.append({"rel": rel, "mp": Path(mp), "source": src})
    return found


def _find_existing_live_mount_for_path(nas_ip: str, proto: str, req_combined: str) -> tuple[Path, str] | None:
    """Returnerer (mount_point, relativ_sti_inni_mount) dersom ønsket share/subdir allerede er montert og lesbar."""
    req_clean = req_combined.strip("/")
    req_low = req_clean.lower()
    best: tuple[int, Path, str] | None = None
    for item in _find_mounted_shares_for_ip(nas_ip, proto):
        m_rel = str(item["rel"]).strip("/")
        m_low = m_rel.lower()
        mp = Path(item["mp"])
        sub_inside = ""
        matched = False
        if req_low == m_low:
            matched = True
            sub_inside = ""
        elif req_low.startswith(m_low + "/"):
            matched = True
            sub_inside = req_clean[len(m_rel) + 1 :].strip("/")
        if matched:
            try:
                os.stat(mp)
                if best is None or len(m_rel) > best[0]:
                    best = (len(m_rel), mp, sub_inside)
            except OSError:
                continue
    if best is None:
        return None
    return best[1], best[2]


def _list_server_shares(
    *,
    nas_ip: str,
    norm_host: str,
    proto: str,
    target_key: str,
    is_anonymous: bool,
    username: str,
    password: str,
    domain: str,
) -> dict[str, Any]:
    mounted_items = _find_mounted_shares_for_ip(nas_ip, proto)
    entries_by_key: dict[str, dict[str, Any]] = {}

    if proto == "nfs":
        for m in mounted_items:
            rel = str(m["rel"]).strip("/")
            if rel:
                entries_by_key[rel.lower()] = {
                    "kind": "share",
                    "name": "/" + rel,
                    "share": rel,
                    "subdir": "",
                    "comment": "Allerede tilkoblet",
                    "already_mounted": True,
                }
        showmount_bin = ""
        for cand in ("/sbin/showmount", "/usr/sbin/showmount", "/usr/bin/showmount"):
            if Path(cand).is_file():
                showmount_bin = cand
                break
        last_err = ""
        if showmount_bin:
            res = subprocess.run(
                [showmount_bin, "-e", nas_ip],
                capture_output=True,
                text=True,
                timeout=7.0,
                check=False,
            )
            if res.returncode == 0:
                for idx, ln in enumerate((res.stdout or "").splitlines()):
                    s_ln = ln.strip()
                    if not s_ln or (idx == 0 and s_ln.lower().startswith("export list")):
                        continue
                    parts = s_ln.split(None, 1)
                    exp_path = parts[0].strip()
                    if not exp_path.startswith("/"):
                        continue
                    rel_sh = exp_path.strip("/")
                    if not rel_sh:
                        continue
                    clients = parts[1].strip() if len(parts) > 1 else ""
                    key = rel_sh.lower()
                    already = key in entries_by_key
                    entries_by_key[key] = {
                        "kind": "share",
                        "name": "/" + rel_sh,
                        "share": rel_sh,
                        "subdir": "",
                        "comment": "Allerede tilkoblet" if already else clients[:60],
                        "already_mounted": already,
                    }
            else:
                last_err = (res.stderr or res.stdout or "").strip()[:180]
        if not entries_by_key and last_err:
            _emit(
                {
                    "ok": False,
                    "error": f"Kunne ikke hente NFS-eksportliste fra {norm_host} ({last_err}). Skriv eksportstien direkte i «Delt mappe».",
                },
                1,
            )
        sorted_nfs = sorted(entries_by_key.values(), key=lambda e: _natural_sort_key(e["name"]))
        return {
            "ok": True,
            "mode": "shares",
            "target": target_key,
            "protocol": proto,
            "host": norm_host,
            "share": "",
            "subdir": "",
            "parent_subdir": None,
            "entries": sorted_nfs,
        }

    # SMB share-oppslag
    mounted_top_shares: set[str] = set()
    for m in mounted_items:
        top_sh = str(m["rel"]).split("/", 1)[0].strip()
        if top_sh:
            mounted_top_shares.add(top_sh.lower())
            entries_by_key[top_sh.lower()] = {
                "kind": "share",
                "name": top_sh,
                "share": top_sh,
                "subdir": "",
                "comment": "Allerede tilkoblet",
                "already_mounted": True,
            }

    smbclient_bin = shutil.which("smbclient") or ("/usr/bin/smbclient" if Path("/usr/bin/smbclient").is_file() else "")
    last_smb_err = ""
    if smbclient_bin:
        run_dir = Path("/run/midio")
        run_dir.mkdir(parents=True, exist_ok=True)
        cred_path = run_dir / f".smbclient_browse_{os.getpid()}"
        try:
            cmd_variants: list[list[str]] = []
            base_cmd = [
                smbclient_bin,
                "-g",
                "--option=client min protocol=SMB2",
                "-L",
                f"//{nas_ip}",
            ]
            if not is_anonymous:
                _write_cred_file(cred_path, username=username, password=password, domain=domain)
                cmd_variants.append([*base_cmd, "-A", str(cred_path)])
            else:
                cmd_variants.append([*base_cmd, "-N"])
                cmd_variants.append([*base_cmd, "-U", "guest%"])

            for cmd_args in cmd_variants:
                res = subprocess.run(
                    cmd_args,
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=8.0,
                    check=False,
                )
                combined_out = "\n".join([res.stdout or "", res.stderr or ""])
                found_in_pass = 0
                for ln in combined_out.splitlines():
                    if "|" not in ln:
                        continue
                    segs = ln.split("|")
                    if len(segs) >= 2 and segs[0].strip().lower() == "disk":
                        sh_name = segs[1].strip()
                        if not sh_name or sh_name.upper() in {"IPC$", "ADMIN$", "PRINT$", "FAX$"}:
                            continue
                        sh_comment = segs[2].strip()[:80] if len(segs) >= 3 else ""
                        k_low = sh_name.lower()
                        already = k_low in mounted_top_shares
                        entries_by_key[k_low] = {
                            "kind": "share",
                            "name": sh_name,
                            "share": sh_name,
                            "subdir": "",
                            "comment": (sh_comment or "Allerede tilkoblet") if already else sh_comment,
                            "already_mounted": already,
                        }
                        found_in_pass += 1
                if found_in_pass > 0:
                    break
                err_clean = (res.stderr or res.stdout or "").strip()
                if err_clean:
                    last_smb_err = err_clean[:200]
        finally:
            try:
                cred_path.unlink(missing_ok=True)
            except OSError:
                pass
    elif not entries_by_key:
        _emit(
            {
                "ok": False,
                "error": "Pakken smbclient er ikke installert ennå. Skriv inn delt mappenavn (f.eks. Disk2) for å bla i undermapper.",
            },
            1,
        )

    if not entries_by_key and last_smb_err:
        low_err = last_smb_err.lower()
        if "logon_failure" in low_err or "access_denied" in low_err:
            msg = (
                "Serveren krevde innlogging for å liste delte mapper. Velg «Brukernavn og passord», eller skriv share-navnet direkte (f.eks. Disk2)."
                if is_anonymous
                else "Innlogging avvist ved henting av delte mapper. Sjekk brukernavn og passord."
            )
            _emit({"ok": False, "error": msg}, 1)
        _emit(
            {
                "ok": False,
                "error": f"Fikk ikke hentet share-liste fra {norm_host}. Skriv inn navnet på delt mappe (f.eks. Disk2) og prøv på nytt.",
            },
            1,
        )

    sorted_shares = sorted(entries_by_key.values(), key=lambda e: _natural_sort_key(e["name"]))
    return {
        "ok": True,
        "mode": "shares",
        "target": target_key,
        "protocol": proto,
        "host": norm_host,
        "share": "",
        "subdir": "",
        "parent_subdir": None,
        "entries": sorted_shares,
    }


def _handle_browse(cfg: dict[str, Any], *, target_key: str) -> None:
    proto = str(cfg.get("protocol") or "smb").strip().lower()
    if proto not in {"smb", "nfs"}:
        _emit({"ok": False, "error": "Protokoll må være 'smb' eller 'nfs'."}, 1)

    norm_host, norm_share, norm_subdir = parse_smb_location_fields(
        str(cfg.get("host") or ""),
        str(cfg.get("share") or ""),
        str(cfg.get("subdir") or ""),
    )
    if bool(cfg.get("list_shares")):
        norm_share = ""
        norm_subdir = ""

    try:
        nas_ip = _resolve_nas_ip(norm_host)
    except ValueError as exc:
        _emit({"ok": False, "error": str(exc)}, 1)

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
        if proto == "smb" and not username:
            _emit({"ok": False, "error": "Skriv inn SMB-brukernavn, eller velg «Anonym / Gjest»."}, 1)
    else:
        is_anonymous = not bool(username)

    if username and not _SAFE_USER_RE.match(username):
        _emit({"ok": False, "error": "Ugyldige tegn i SMB-brukernavn."}, 1)
    if domain and not _SAFE_DOMAIN_RE.match(domain):
        _emit({"ok": False, "error": "Ugyldige tegn i SMB-domene / workgroup."}, 1)

    if not norm_share:
        res_shares = _list_server_shares(
            nas_ip=nas_ip,
            norm_host=norm_host,
            proto=proto,
            target_key=target_key,
            is_anonymous=is_anonymous,
            username=username,
            password=password,
            domain=domain,
        )
        _emit(res_shares)

    combined_share = f"{norm_share}/{norm_subdir}".strip("/") if norm_subdir else norm_share
    if (
        not combined_share
        or ".." in combined_share.split("/")
        or any(ord(ch) < 32 for ch in combined_share)
        or not _SHARE_RE.match(combined_share)
    ):
        _emit({"ok": False, "error": "Ugyldig delt mappenavn eller undermappe."}, 1)

    # Hurtigsti: gjenbruk allerede montert share på /var/lib/midio/* uten ekstra mount-kall
    live_hit = _find_existing_live_mount_for_path(nas_ip, proto, combined_share)
    if live_hit is not None:
        live_mp, sub_inside = live_hit
        try:
            payload = scan_local_browse_directory(
                live_mp,
                sub_inside,
                target_key=target_key,
                norm_host=norm_host,
                norm_share=norm_share,
                proto=proto,
            )
            # Bevar brukerens faktiske norm_subdir (ikke bare relativ sti inni dyp mount)
            payload["subdir"] = norm_subdir
            payload["parent_subdir"] = ("/".join([p for p in norm_subdir.split("/") if p][:-1])) if norm_subdir else None
            _emit(payload)
        except ValueError:
            pass

    # Midlertidig skrivebeskyttet (ro) probe-mount av selve topp-sharen for å bla trygt i mappetreet
    run_dir = Path("/run/midio")
    run_dir.mkdir(parents=True, exist_ok=True)
    lock_path = run_dir / ".nas_browse.lock"
    probe_mp = run_dir / "nas_browse_probe"
    probe_mp.mkdir(parents=True, exist_ok=True)
    mount_bin = "/usr/bin/mount" if Path("/usr/bin/mount").is_file() else "/bin/mount"
    uid = max(0, min(65534, int(cfg.get("uid") or 1000)))
    gid = max(0, min(65534, int(cfg.get("gid") or 1000)))

    lock_fd = os.open(str(lock_path), os.O_WRONLY | os.O_CREAT, 0o600)
    cred_path = run_dir / f".cifs_browse_cred_{os.getpid()}"
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        _unmount_if_mounted(probe_mp)

        mounted_ok = False
        last_err = ""
        if proto == "nfs":
            if not (Path("/sbin/mount.nfs").is_file() or Path("/usr/sbin/mount.nfs").is_file()):
                _emit({"ok": False, "error": "Systempakken nfs-common (mount.nfs) mangler på enheten."}, 1)
            src = f"{nas_ip}:/{norm_share}"
            opts = "ro,nosuid,nodev,noexec,soft,timeo=40,retrans=2"
            res = subprocess.run(
                [mount_bin, "-t", "nfs", "-o", opts, src, str(probe_mp)],
                capture_output=True,
                text=True,
                timeout=12.0,
                check=False,
            )
            if res.returncode == 0 and _read_mount_status(probe_mp)["mounted"]:
                mounted_ok = True
            else:
                last_err = (res.stderr or res.stdout or "NFS-tilkobling feilet.").strip()[:220]
        else:
            if not (Path("/sbin/mount.cifs").is_file() or Path("/usr/sbin/mount.cifs").is_file()):
                _emit({"ok": False, "error": "Systempakken cifs-utils (mount.cifs) mangler på enheten."}, 1)
            versions_to_try = _ordered_smb_versions(str(cfg.get("smb_version") or "auto"))
            src = f"//{nas_ip}/{norm_share}"
            ro_opts = (
                f"ro,nosuid,nodev,noexec,iocharset=utf8,uid={uid},gid={gid},"
                f"file_mode=0444,dir_mode=0555,actimeo=3,echo_interval=10"
            )
            if not is_anonymous:
                _write_cred_file(cred_path, username=username, password=password, domain=domain)
                auth_strategies = [f"credentials={cred_path}"]
            else:
                _write_cred_file(cred_path, username="guest", password="", domain=domain)
                auth_strategies = ["guest", f"guest,credentials={cred_path}", "guest,sec=none"]

            timed_out = False
            for smb_ver in versions_to_try:
                for auth_opt in auth_strategies:
                    res = subprocess.run(
                        [mount_bin, "-t", "cifs", "-o", f"{ro_opts},vers={smb_ver},{auth_opt}", src, str(probe_mp)],
                        capture_output=True,
                        text=True,
                        timeout=10.0,
                        check=False,
                    )
                    if res.returncode == 0 and _read_mount_status(probe_mp)["mounted"]:
                        mounted_ok = True
                        break
                    err_txt = (res.stderr or res.stdout or "").strip()[:220]
                    if err_txt:
                        last_err = err_txt
                    low_e = err_txt.lower()
                    if "error(112)" in low_e or "error(113)" in low_e or "error(115)" in low_e or "timed out" in low_e:
                        timed_out = True
                        break
                if mounted_ok or timed_out:
                    break

        if not mounted_ok:
            err_msg = (
                f"NFS-tilkobling feilet: {last_err}"
                if proto == "nfs"
                else _humanize_cifs_error(last_err, is_anonymous=is_anonymous, share_path=norm_share)
            )
            _emit({"ok": False, "error": err_msg}, 1)

        try:
            payload = scan_local_browse_directory(
                probe_mp,
                norm_subdir,
                target_key=target_key,
                norm_host=norm_host,
                norm_share=norm_share,
                proto=proto,
            )
        except ValueError as exc:
            _emit({"ok": False, "error": str(exc)}, 1)
        _emit(payload)
    finally:
        try:
            cred_path.unlink(missing_ok=True)
        except OSError:
            pass
        _unmount_if_mounted(probe_mp)
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_UN)
        except OSError:
            pass
        try:
            os.close(lock_fd)
        except OSError:
            pass


def _handle_mount() -> None:
    raw_in = sys.stdin.read(16_384)
    try:
        cfg = json.loads(raw_in or "{}")
    except ValueError:
        _emit({"ok": False, "error": "Ugyldig JSON-konfigurasjon."}, 1)

    target_key, base_mp = _resolve_target_point(cfg.get("target"))
    slot_id, mount_point = _resolve_slot_mount_point(base_mp, cfg.get("slot_id"))

    sub_action = str(cfg.get("action") or "mount").strip().lower()
    if sub_action == "browse":
        _handle_browse(cfg, target_key=target_key)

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

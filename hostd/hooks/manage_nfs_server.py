#!/usr/bin/env python3
"""Privilegert kjerne-, USB-lagrings- og Zero Trust NFS NAS-hook for Midio.

Lar enhver Midio-enhet dele ut lokal lagring (Musikk, Lydbøker, Filmer, Bilder, Felles NAS-mappe)
og tilkoblede USB-lagringsenheter (fysiske og USB/IP-tilkoblede) over NFSv3/NFSv4 med streng
nftables-brannmur og root/all_squash-sikkerhet.

Kjøres som root:root (0755) via eksakte sudoers-regler fra midio-hostd:
  sudo -n /usr/bin/python3 /opt/midio/hostd/hooks/manage_nfs_server.py status
  sudo -n /usr/bin/python3 /opt/midio/hostd/hooks/manage_nfs_server.py apply        (JSON på stdin)
  sudo -n /usr/bin/python3 /opt/midio/hostd/hooks/manage_nfs_server.py usb-mount    (JSON på stdin)
  sudo -n /usr/bin/python3 /opt/midio/hostd/hooks/manage_nfs_server.py usb-unmount  (JSON på stdin)
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import socket
import subprocess
import sys
from typing import Any
import unicodedata
import uuid

NFS_EXPORT_ROOT = Path("/nfs")
NFS_USB_EXPORT_ROOT = NFS_EXPORT_ROOT / "usb"
USB_MOUNT_BASE = Path("/media/midio")
EXPORTS_DIR = Path("/etc/exports.d")
EXPORTS_FILE = EXPORTS_DIR / "midio-nas.exports"
NFS_CONF_DIR = Path("/etc/nfs.conf.d")
NFS_CONF_FILE = NFS_CONF_DIR / "midio.conf"
NFT_TABLE_NAME = "midio_nfs"

# Faste porter for NFSv4 (2049) + NFSv3 tilleggstjenester slik at Zero Trust-brannmuren fungerer for alle klienter
NFS_PORT = 2049
RPCBIND_PORT = 111
MOUNTD_PORT = 20048
STATD_PORT = 32765
LOCKD_PORT = 32803
ALL_NFS_PORTS = (RPCBIND_PORT, NFS_PORT, MOUNTD_PORT, STATD_PORT, LOCKD_PORT)

LOCAL_SHARE_DEFS: tuple[dict[str, Any], ...] = (
    {
        "id": "shared",
        "slug": "felles",
        "label_nb": "Felles NAS-lagring (lokal disk)",
        "label_en": "Shared NAS Storage (local disk)",
        "source": Path("/var/lib/midio/shared"),
        "export_path": Path("/nfs/felles"),
        "category": "shared",
        "default_mode": "rw",
    },
    {
        "id": "movies",
        "slug": "filmer",
        "label_nb": "Filmer & Serier (lokale filer)",
        "label_en": "Movies & Series (local files)",
        "source": Path("/var/lib/midio/movies"),
        "export_path": Path("/nfs/filmer"),
        "category": "movies",
        "default_mode": "rw",
    },
    {
        "id": "music",
        "slug": "musikk",
        "label_nb": "Musikk (CD/Vinyl-opptak & lokale låter)",
        "label_en": "Music (CD/Vinyl rips & local tracks)",
        "source": Path("/var/lib/midio/owntone-media"),
        "export_path": Path("/nfs/musikk"),
        "category": "music",
        "default_mode": "ro",
    },
    {
        "id": "audiobooks",
        "slug": "lydboker",
        "label_nb": "Lydbøker (lokale bøker)",
        "label_en": "Audiobooks (local books)",
        "source": Path("/var/lib/midio/audiobooks"),
        "export_path": Path("/nfs/lydboker"),
        "category": "audiobooks",
        "default_mode": "ro",
    },
    {
        "id": "photos",
        "slug": "bilder",
        "label_nb": "Bilder (TV-hvileskjerm)",
        "label_en": "Photos (TV standby carousel)",
        "source": Path("/var/lib/midio/photos"),
        "export_path": Path("/nfs/bilder"),
        "category": "photos",
        "default_mode": "rw",
    },
)
LOCAL_SHARES_BY_ID: dict[str, dict[str, Any]] = {d["id"]: d for d in LOCAL_SHARE_DEFS}

SUPPORTED_USB_FSTYPES = frozenset({
    "ext4",
    "ext3",
    "ext2",
    "exfat",
    "vfat",
    "fat",
    "fat32",
    "msdos",
    "ntfs",
    "ntfs3",
    "xfs",
    "btrfs",
    "hfsplus",
})
CRITICAL_MOUNT_POINTS = frozenset({
    "/",
    "/boot",
    "/boot/firmware",
    "/var",
    "/opt",
    "/usr",
    "/home",
    "[SWAP]",
})
PROTECTED_KNAME_PREFIXES = ("mmcblk", "loop", "zram", "ram", "mtdblock", "nbd", "sr", "fd", "dm-")

DEFAULT_LAN_IPV4_CIDRS = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10")
DEFAULT_LAN_IPV6_CIDRS = ("fc00::/7",)

_SAFE_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,42}$")
_SAFE_VOL_ID_RE = re.compile(r"^[a-zA-Z0-9:._-]{2,96}$")


def _find_sbin_tool(name: str) -> str:
    found = shutil.which(name)
    if found:
        return found
    for cand in (f"/usr/sbin/{name}", f"/sbin/{name}", f"/usr/bin/{name}", f"/bin/{name}"):
        if Path(cand).is_file():
            return cand
    return ""


EXPORTFS_BIN = _find_sbin_tool("exportfs")
SYSTEMCTL_BIN = _find_sbin_tool("systemctl")
MOUNT_BIN = _find_sbin_tool("mount")
UMOUNT_BIN = _find_sbin_tool("umount")
LSBLK_BIN = _find_sbin_tool("lsblk")
NFT_BIN = _find_sbin_tool("nft")
MODPROBE_BIN = _find_sbin_tool("modprobe")
SYNC_BIN = _find_sbin_tool("sync")
IP_BIN = _find_sbin_tool("ip")


def _run(cmd: list[str], timeout: float = 14.0, input_text: str | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        input=input_text,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def _resolve_media_uid_gid() -> tuple[int, int]:
    try:
        st = Path("/var/lib/midio").stat()
        if st.st_uid >= 1000 and st.st_gid >= 100:
            return int(st.st_uid), int(st.st_gid)
    except OSError:
        pass
    try:
        pw = pwd.getpwnam("pi")
        if pw.pw_uid >= 1000:
            return int(pw.pw_uid), int(pw.pw_gid)
    except KeyError:
        pass
    return 1000, 1000


def sanitize_export_slug(raw: str, fallback: str = "disk") -> str:
    translit = (
        str(raw or "")
        .strip()
        .lower()
        .replace("æ", "ae")
        .replace("ø", "o")
        .replace("å", "a")
        .replace("ä", "a")
        .replace("ö", "o")
        .replace("ü", "u")
        .replace("ß", "ss")
    )
    norm = unicodedata.normalize("NFKD", translit).encode("ascii", "ignore").decode("ascii")
    cleaned = re.sub(r"[^a-zA-Z0-9_-]+", "-", norm).strip("-_")
    if not cleaned:
        cleaned = fallback
    if not cleaned[0].isalnum():
        cleaned = f"u-{cleaned}"
    cleaned = cleaned[:38].rstrip("-_")
    if not _SAFE_SLUG_RE.match(cleaned):
        return fallback
    return cleaned


def normalize_allowed_cidrs(raw: Any) -> list[str]:
    items: list[str] = []
    if isinstance(raw, str):
        tokens = [t.strip() for t in re.split(r"[,;\s]+", raw) if t.strip()]
    elif isinstance(raw, list):
        tokens = [str(t).strip() for t in raw if str(t).strip()]
    else:
        tokens = []

    seen: set[str] = set()
    for tok in tokens[:48]:
        net = ipaddress.ip_network(tok, strict=False)
        if net.prefixlen == 0 or net.is_unspecified or net.is_multicast or net.is_loopback:
            raise ValueError(f"Ugyldig eller for bred nettverksmaske for NFS: {tok}")
        norm = str(net)
        if norm not in seen:
            seen.add(norm)
            items.append(norm)
    return items


def deterministic_fsid(export_path: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"https://midio.local/nfs{export_path}"))


def _read_proc_mounts() -> list[tuple[str, str, str, list[str]]]:
    entries: list[tuple[str, str, str, list[str]]] = []
    try:
        lines = Path("/proc/mounts").read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return entries
    for ln in lines:
        parts = ln.split()
        if len(parts) >= 4:
            src = parts[0].replace("\\040", " ")
            mp = parts[1].replace("\\040", " ")
            fstype = parts[2]
            opts = parts[3].split(",")
            entries.append((src, mp, fstype, opts))
    return entries


def _statvfs_bytes(path: Path) -> tuple[int, int, int]:
    try:
        st = os.statvfs(path)
        total = int(st.f_frsize * st.f_blocks)
        free = int(st.f_frsize * st.f_bavail)
        used = max(0, total - int(st.f_frsize * st.f_bfree))
        return total, used, free
    except OSError:
        return 0, 0, 0


def _detect_primary_lan_ips() -> list[str]:
    ips: list[str] = []
    if IP_BIN:
        res = _run([IP_BIN, "-j", "-4", "addr", "show"], timeout=3.0)
        if res.returncode == 0 and res.stdout.strip():
            try:
                iface_list = json.loads(res.stdout)
                for ifc in iface_list:
                    ifname = str(ifc.get("ifname") or "")
                    if ifname == "lo" or ifname.startswith(("docker", "br-", "veth")):
                        continue
                    for ai in ifc.get("addr_info") or []:
                        loc = str(ai.get("local") or "")
                        if loc and loc not in ips:
                            ips.append(loc)
            except ValueError:
                pass
    if not ips:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.connect(("192.168.1.1", 80))
                cand = s.getsockname()[0]
                if cand and not cand.startswith("127."):
                    ips.append(cand)
        except OSError:
            pass
    return ips[:4]


def _is_usb_sysfs_block(kname: str, pkname: str = "") -> bool:
    for cand in (kname, pkname):
        clean = str(cand or "").strip()
        if not clean:
            continue
        sys_link = Path("/sys/class/block") / clean
        try:
            real = os.path.realpath(sys_link)
            if "/usb" in real:
                return True
        except OSError:
            continue
    return False


def _flatten_lsblk(
    nodes: list[dict[str, Any]],
    parent_info: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    flat: list[dict[str, Any]] = []
    for node in nodes:
        if not isinstance(node, dict):
            continue
        children = [c for c in (node.get("children") or []) if isinstance(c, dict)]
        merged = dict(node)
        merged["_has_children"] = bool(children)
        if parent_info:
            for inherited_key in ("tran", "subsystems", "model", "vendor"):
                if not merged.get(inherited_key) and parent_info.get(inherited_key):
                    merged[inherited_key] = parent_info.get(inherited_key)
            if not merged.get("pkname") and parent_info.get("kname"):
                merged["pkname"] = parent_info.get("kname")
        flat.append(merged)
        if children:
            flat.extend(_flatten_lsblk(children, merged))
    return flat


def list_usb_storage_devices() -> list[dict[str, Any]]:
    """Oppdager tilkoblede USB-lagringsvolumer (både fysiske og over USB/IP), men utelater alltid systemdisk."""
    if not LSBLK_BIN:
        return []
    res = _run(
        [
            LSBLK_BIN,
            "-J",
            "-b",
            "-o",
            "NAME,KNAME,PATH,PKNAME,TRAN,SUBSYSTEMS,TYPE,FSTYPE,LABEL,PARTLABEL,UUID,PARTUUID,SIZE,RO,RM,MOUNTPOINT,MOUNTPOINTS,MODEL,VENDOR",
        ],
        timeout=6.0,
    )
    if res.returncode != 0 or not res.stdout.strip():
        return []
    try:
        parsed = json.loads(res.stdout)
    except ValueError:
        return []

    flat = _flatten_lsblk(parsed.get("blockdevices") or [])
    proc_mounts = _read_proc_mounts()

    # Finn disker/partisjoner som bærer operativsystemet slik at disse aldri kan røres
    protected_disks: set[str] = set()
    for node in flat:
        kname = str(node.get("kname") or node.get("name") or "").strip()
        pkname = str(node.get("pkname") or "").strip()
        mps = [str(m) for m in (node.get("mountpoints") or []) if m]
        if node.get("mountpoint"):
            mps.append(str(node["mountpoint"]))
        if any(mp in CRITICAL_MOUNT_POINTS for mp in mps):
            if kname:
                protected_disks.add(kname)
            if pkname:
                protected_disks.add(pkname)

    active_exports = _read_active_export_paths()
    devices: list[dict[str, Any]] = []
    used_slugs: set[str] = set()

    for node in flat:
        kname = str(node.get("kname") or node.get("name") or "").strip()
        pkname = str(node.get("pkname") or "").strip()
        dev_type = str(node.get("type") or "").strip().lower()
        if not kname or dev_type not in {"part", "disk"}:
            continue
        if any(kname.startswith(pref) for pref in PROTECTED_KNAME_PREFIXES):
            continue
        if kname in protected_disks or (pkname and pkname in protected_disks):
            continue
        if dev_type == "disk" and node.get("_has_children"):
            continue

        tran = str(node.get("tran") or "").strip().lower()
        subsys = str(node.get("subsystems") or "").strip().lower()
        is_usb = ("usb" in tran) or (":usb" in subsys) or _is_usb_sysfs_block(kname, pkname)
        if not is_usb:
            continue

        fstype = str(node.get("fstype") or "").strip().lower()
        dev_path = str(node.get("path") or f"/dev/{kname}").strip()

        # Finn reelt monteringspunkt (ekskluder /nfs/... bind-mounts)
        real_mp = ""
        raw_mps = [str(m) for m in (node.get("mountpoints") or []) if m]
        if node.get("mountpoint") and str(node["mountpoint"]) not in raw_mps:
            raw_mps.append(str(node["mountpoint"]))
        for mp in raw_mps:
            if not mp.startswith("/nfs/") and mp != "/nfs" and mp not in CRITICAL_MOUNT_POINTS:
                real_mp = mp
                break
        if not real_mp:
            for src, mp, _fs, _opts in proc_mounts:
                if src == dev_path and not mp.startswith("/nfs/") and mp not in CRITICAL_MOUNT_POINTS:
                    real_mp = mp
                    break

        if fstype not in SUPPORTED_USB_FSTYPES and not real_mp:
            continue

        vol_uuid = str(node.get("uuid") or "").strip()
        part_uuid = str(node.get("partuuid") or "").strip()
        if vol_uuid:
            vol_id = f"uuid:{vol_uuid}"
        elif part_uuid:
            vol_id = f"partuuid:{part_uuid}"
        else:
            vol_id = f"dev:{kname}"

        raw_label = str(node.get("label") or node.get("partlabel") or "").strip()
        vendor = str(node.get("vendor") or "").strip()
        model = str(node.get("model") or "").strip()
        hw_name = " ".join(p for p in (vendor, model) if p).strip()
        display_label = raw_label or hw_name or f"USB-lagring ({kname})"

        slug_seed = raw_label or model or (vol_uuid[:8] if vol_uuid else kname)
        base_slug = sanitize_export_slug(slug_seed, fallback=sanitize_export_slug(kname, "usb"))
        slug = base_slug
        suffix = 2
        while slug in used_slugs:
            slug = f"{base_slug[:34]}-{suffix}"
            suffix += 1
        used_slugs.add(slug)

        size_bytes = 0
        try:
            size_bytes = int(node.get("size") or 0)
        except (TypeError, ValueError):
            size_bytes = 0

        mounted = bool(real_mp and Path(real_mp).is_dir())
        if mounted:
            tot_b, used_b, free_b = _statvfs_bytes(Path(real_mp))
            if tot_b <= 0:
                tot_b = size_bytes
        else:
            tot_b, used_b, free_b = size_bytes, 0, 0

        export_path = str(NFS_USB_EXPORT_ROOT / slug)
        devices.append({
            "id": vol_id,
            "kname": kname,
            "dev_path": dev_path,
            "label": display_label,
            "fs_label": raw_label,
            "hw_model": hw_name,
            "fstype": fstype or "auto",
            "uuid": vol_uuid,
            "slug": slug,
            "mounted": mounted,
            "mountpoint": real_mp,
            "managed_mount": bool(real_mp and real_mp.startswith(f"{USB_MOUNT_BASE}/")),
            "read_only_hw": bool(node.get("ro")),
            "total_bytes": tot_b,
            "used_bytes": used_b,
            "free_bytes": free_b,
            "export_path": export_path,
            "exported": export_path in active_exports,
        })

    return devices


def _read_active_export_paths() -> set[str]:
    out: set[str] = set()
    try:
        content = Path("/var/lib/nfs/etab").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return out
    for ln in content.splitlines():
        line = ln.strip()
        if not line or line.startswith("#"):
            continue
        first = line.split(None, 1)[0].strip()
        if first.startswith("/nfs/"):
            out.add(first)
    return out


def _is_nfs_service_active() -> bool:
    if not SYSTEMCTL_BIN:
        return False
    res = _run([SYSTEMCTL_BIN, "is-active", "nfs-server.service"], timeout=4.0)
    return res.stdout.strip() == "active"


def _is_firewall_active() -> bool:
    if not NFT_BIN:
        return False
    res = _run([NFT_BIN, "list", "table", "inet", NFT_TABLE_NAME], timeout=4.0)
    return res.returncode == 0 and f"table inet {NFT_TABLE_NAME}" in res.stdout


def _ensure_local_source_dirs(uid: int, gid: int) -> None:
    for item in LOCAL_SHARE_DEFS:
        src: Path = item["source"]
        src.mkdir(parents=True, exist_ok=True)
        if item["id"] == "shared":
            try:
                os.chown(src, uid, gid)
                os.chmod(src, 0o775)
            except OSError:
                pass


def list_local_shares_status() -> tuple[list[dict[str, Any]], dict[str, int]]:
    uid, gid = _resolve_media_uid_gid()
    _ensure_local_source_dirs(uid, gid)
    active_exports = _read_active_export_paths()
    base_dir = Path("/var/lib/midio")
    tot_b, used_b, free_b = _statvfs_bytes(base_dir if base_dir.is_dir() else Path("/"))

    shares: list[dict[str, Any]] = []
    for item in LOCAL_SHARE_DEFS:
        exp_str = str(item["export_path"])
        shares.append({
            "id": item["id"],
            "slug": item["slug"],
            "label_nb": item["label_nb"],
            "label_en": item["label_en"],
            "category": item["category"],
            "source_path": str(item["source"]),
            "export_path": exp_str,
            "default_mode": item["default_mode"],
            "exported": exp_str in active_exports,
        })
    disk_info = {
        "total_bytes": tot_b,
        "used_bytes": used_b,
        "free_bytes": free_b,
    }
    return shares, disk_info


def _is_mountpoint(target: Path) -> bool:
    t_str = str(target)
    for _src, mp, _fs, _opts in _read_proc_mounts():
        if mp == t_str:
            return True
    return False


def _ensure_bind_mount(source: Path, target: Path) -> tuple[bool, str]:
    if not MOUNT_BIN:
        return False, "Systemverktøyet 'mount' mangler."
    if not source.is_dir():
        return False, f"Kildemappen {source} finnes ikke."
    target.mkdir(parents=True, exist_ok=True)
    if _is_mountpoint(target):
        return True, ""
    res = _run([MOUNT_BIN, "--bind", str(source), str(target)], timeout=8.0)
    if res.returncode == 0 and _is_mountpoint(target):
        return True, ""
    err = (res.stderr or res.stdout or f"Kunne ikke bind-montere {source} til {target}.").strip()[:200]
    return False, err


def _unmount_path(target: Path) -> tuple[bool, str]:
    if not _is_mountpoint(target):
        return True, ""
    if not UMOUNT_BIN:
        return False, "Systemverktøyet 'umount' mangler."
    res = _run([UMOUNT_BIN, str(target)], timeout=8.0)
    if res.returncode == 0 or not _is_mountpoint(target):
        return True, ""
    lazy = _run([UMOUNT_BIN, "-l", str(target)], timeout=5.0)
    if lazy.returncode == 0 or not _is_mountpoint(target):
        return True, ""
    return False, (res.stderr or lazy.stderr or f"Kunne ikke avmontere {target}.").strip()[:200]


def _cleanup_stale_nfs_bind_mounts(desired_export_paths: set[str]) -> None:
    proc_mounts = _read_proc_mounts()
    # Avmonter dypeste stier først (/nfs/usb/<slug> før /nfs/<slug>)
    nfs_mounts = sorted(
        [mp for _src, mp, _fs, _opts in proc_mounts if mp.startswith("/nfs/") and mp not in desired_export_paths],
        key=len,
        reverse=True,
    )
    for mp in nfs_mounts:
        p = Path(mp)
        _unmount_path(p)
        if mp.startswith("/nfs/usb/") and p.is_dir() and not _is_mountpoint(p):
            try:
                p.rmdir()
            except OSError:
                pass


def mount_usb_volume(vol_id_or_kname: str) -> tuple[bool, str, dict[str, Any] | None]:
    """Monterer en tilkoblet USB-lagringsenhet trygt under /media/midio/<slug>."""
    if not MOUNT_BIN:
        return False, "Systemverktøyet 'mount' mangler.", None
    clean_req = str(vol_id_or_kname or "").strip()
    if not clean_req or not _SAFE_VOL_ID_RE.match(clean_req):
        return False, "Ugyldig USB-volum-ID.", None

    usb_devs = list_usb_storage_devices()
    target_dev = next((d for d in usb_devs if d["id"] == clean_req or d["kname"] == clean_req), None)
    if not target_dev:
        return False, "Fant ikke den valgte USB-lagringsenheten.", None

    if target_dev["mounted"] and target_dev["mountpoint"]:
        return True, "", target_dev

    uid, gid = _resolve_media_uid_gid()
    slug = target_dev["slug"]
    mount_dir = USB_MOUNT_BASE / slug
    mount_dir.mkdir(parents=True, exist_ok=True)

    dev_path = target_dev["dev_path"]
    fstype = target_dev["fstype"]
    hw_ro = bool(target_dev.get("read_only_hw"))
    base_rw = "ro" if hw_ro else "rw"

    attempts: list[list[str]] = []
    if fstype in {"vfat", "fat", "fat32", "msdos"}:
        attempts.append([
            MOUNT_BIN,
            "-t",
            "vfat",
            "-o",
            f"{base_rw},nosuid,nodev,noexec,uid={uid},gid={gid},umask=0002,iocharset=utf8,shortname=mixed",
            dev_path,
            str(mount_dir),
        ])
        attempts.append([
            MOUNT_BIN,
            "-t",
            "vfat",
            "-o",
            f"{base_rw},nosuid,nodev,noexec,uid={uid},gid={gid},umask=0002",
            dev_path,
            str(mount_dir),
        ])
    elif fstype == "exfat":
        attempts.append([
            MOUNT_BIN,
            "-t",
            "exfat",
            "-o",
            f"{base_rw},nosuid,nodev,noexec,uid={uid},gid={gid},umask=0002",
            dev_path,
            str(mount_dir),
        ])
    elif fstype in {"ntfs", "ntfs3"}:
        attempts.append([
            MOUNT_BIN,
            "-t",
            "ntfs3",
            "-o",
            f"{base_rw},nosuid,nodev,noexec,uid={uid},gid={gid},umask=0002,iocharset=utf8",
            dev_path,
            str(mount_dir),
        ])
        attempts.append([
            MOUNT_BIN,
            "-t",
            "ntfs3",
            "-o",
            f"{base_rw},nosuid,nodev,noexec,uid={uid},gid={gid},umask=0002,force",
            dev_path,
            str(mount_dir),
        ])
        attempts.append([
            MOUNT_BIN,
            "-t",
            "ntfs",
            "-o",
            f"{base_rw},nosuid,nodev,noexec,uid={uid},gid={gid},umask=0002",
            dev_path,
            str(mount_dir),
        ])
    else:
        fs_args = ["-t", fstype] if fstype and fstype != "auto" else []
        attempts.append([
            MOUNT_BIN,
            *fs_args,
            "-o",
            f"{base_rw},nosuid,nodev,noexec",
            dev_path,
            str(mount_dir),
        ])
    if base_rw == "rw":
        attempts.append([MOUNT_BIN, "-o", "ro,nosuid,nodev,noexec", dev_path, str(mount_dir)])

    last_err = ""
    for cmd in attempts:
        res = _run(cmd, timeout=14.0)
        if res.returncode == 0 and _is_mountpoint(mount_dir):
            if fstype in {"ext4", "ext3", "ext2", "xfs", "btrfs"} and not hw_ro:
                try:
                    st_mp = mount_dir.stat()
                    if st_mp.st_uid == 0 and not any(mount_dir.iterdir()):
                        os.chown(mount_dir, uid, gid)
                        os.chmod(mount_dir, 0o775)
                except OSError:
                    pass
            refreshed = next(
                (d for d in list_usb_storage_devices() if d["id"] == target_dev["id"] or d["kname"] == target_dev["kname"]),
                None,
            )
            return True, "", refreshed
        last_err = (res.stderr or res.stdout or "").strip()

    try:
        if not _is_mountpoint(mount_dir):
            mount_dir.rmdir()
    except OSError:
        pass
    return False, (last_err or "Kunne ikke montere USB-lagringsenheten.")[:220], None


def unmount_usb_volume(vol_id_or_kname: str) -> tuple[bool, str]:
    """Fjerner eventuell aktiv NFS-bind-mount og løser ut USB-lagringsenheten trygt."""
    clean_req = str(vol_id_or_kname or "").strip()
    if not clean_req or not _SAFE_VOL_ID_RE.match(clean_req):
        return False, "Ugyldig USB-volum-ID."

    usb_devs = list_usb_storage_devices()
    target_dev = next((d for d in usb_devs if d["id"] == clean_req or d["kname"] == clean_req), None)
    if not target_dev:
        return True, ""

    exp_path = Path(target_dev["export_path"])
    if _is_mountpoint(exp_path):
        # Fjern fra /etc/exports.d først dersom eksportert, slik at nfsd slipper filhåndtak
        if EXPORTS_FILE.is_file():
            try:
                lines = [
                    ln
                    for ln in EXPORTS_FILE.read_text(encoding="utf-8").splitlines()
                    if not ln.strip().startswith(f"{exp_path} ")
                ]
                EXPORTS_FILE.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
                if EXPORTFS_BIN:
                    _run([EXPORTFS_BIN, "-ra"], timeout=8.0)
            except OSError:
                pass
        _unmount_path(exp_path)
        try:
            if exp_path.is_dir() and not _is_mountpoint(exp_path):
                exp_path.rmdir()
        except OSError:
            pass

    if not target_dev["mounted"] or not target_dev["mountpoint"]:
        return True, ""

    if SYNC_BIN:
        _run([SYNC_BIN], timeout=10.0)

    mp = Path(target_dev["mountpoint"])
    ok_u, err_u = _unmount_path(mp)
    if not ok_u:
        return False, f"USB-disken er i bruk og kunne ikke løses ut: {err_u}"

    if str(mp).startswith(f"{USB_MOUNT_BASE}/"):
        try:
            mp.rmdir()
        except OSError:
            pass
    return True, ""


def _ensure_pinned_nfs_conf() -> bool:
    """Sikrer faste RPC-porter for mountd/statd/lockd slik at Zero Trust nftables-brannmuren fungerer for både NFSv3 og NFSv4."""
    desired = (
        "# Administreres automatisk av Midio NFS NAS\n"
        "[mountd]\n"
        f"port = {MOUNTD_PORT}\n"
        "manage-gids = y\n\n"
        "[statd]\n"
        f"port = {STATD_PORT}\n"
        f"outgoing-port = {STATD_PORT + 1}\n\n"
        "[lockd]\n"
        f"port = {LOCKD_PORT}\n"
        f"udp-port = {LOCKD_PORT}\n"
    )
    NFS_CONF_DIR.mkdir(parents=True, exist_ok=True)
    current = ""
    if NFS_CONF_FILE.is_file():
        try:
            current = NFS_CONF_FILE.read_text(encoding="utf-8", errors="replace")
        except OSError:
            current = ""
    if current == desired:
        return False
    tmp = NFS_CONF_DIR / ".midio.conf.tmp"
    tmp.write_text(desired, encoding="utf-8")
    os.chmod(tmp, 0o644)
    tmp.replace(NFS_CONF_FILE)
    return True


def _apply_nfs_firewall(enabled: bool, access_mode: str, allowed_cidrs: list[str]) -> tuple[bool, str]:
    """Setter opp dedikert Zero Trust nftables-tabell (table inet midio_nfs) for NFS-portene."""
    if not NFT_BIN:
        return True, ""

    _run([NFT_BIN, "delete", "table", "inet", NFT_TABLE_NAME], timeout=4.0)
    ports_set = "{ " + ", ".join(str(p) for p in ALL_NFS_PORTS) + " }"

    if not enabled:
        script = f"""table inet {NFT_TABLE_NAME} {{
    chain input {{
        type filter hook input priority -5; policy accept;
        iifname "lo" accept
        tcp dport {{ {NFS_PORT}, {MOUNTD_PORT} }} drop
        udp dport {{ {NFS_PORT}, {MOUNTD_PORT} }} drop
    }}
}}
"""
        res = _run([NFT_BIN, "-f", "-"], timeout=6.0, input_text=script)
        if res.returncode != 0:
            return False, (res.stderr or res.stdout or "nftables låseregel for NFS feilet.").strip()[:200]
        return True, ""

    v4_list: list[str] = []
    v6_list: list[str] = []
    if access_mode == "allowlist":
        for cidr in allowed_cidrs:
            net = ipaddress.ip_network(cidr, strict=False)
            if net.version == 4:
                v4_list.append(str(net))
            else:
                v6_list.append(str(net))
    else:
        v4_list = list(DEFAULT_LAN_IPV4_CIDRS)
        v6_list = list(DEFAULT_LAN_IPV6_CIDRS)

    rules: list[str] = [
        '        iifname "lo" accept',
    ]
    if access_mode != "allowlist":
        rules.append(f'        iifname "midio-wg*" meta l4proto {{ tcp, udp }} th dport {ports_set} accept')
    if v4_list:
        v4_set = "{ " + ", ".join(v4_list) + " }"
        rules.append(f"        ip saddr {v4_set} tcp dport {ports_set} accept")
        rules.append(f"        ip saddr {v4_set} udp dport {ports_set} accept")
    if v6_list:
        v6_set = "{ " + ", ".join(v6_list) + " }"
        rules.append(f"        ip6 saddr {v6_set} tcp dport {ports_set} accept")
        rules.append(f"        ip6 saddr {v6_set} udp dport {ports_set} accept")
    rules.append("        ip6 saddr fe80::/10 tcp dport { 111, 2049, 20048 } accept")
    rules.append(f"        tcp dport {ports_set} drop")
    rules.append(f"        udp dport {ports_set} drop")

    joined_rules = "\n".join(rules)
    script = f"""table inet {NFT_TABLE_NAME} {{
    chain input {{
        type filter hook input priority -5; policy accept;
{joined_rules}
    }}
}}
"""
    res = _run([NFT_BIN, "-f", "-"], timeout=6.0, input_text=script)
    if res.returncode != 0:
        return False, (res.stderr or res.stdout or "Kunne ikke aktivere nftables-brannmur for NFS.").strip()[:200]
    return True, ""


def _build_export_client_specs(
    mode: str,
    access_mode: str,
    allowed_cidrs: list[str],
    uid: int,
    gid: int,
    export_path: str,
) -> str:
    rw_flag = "rw" if mode == "rw" else "ro"
    fsid = deterministic_fsid(export_path)
    opts = f"{rw_flag},sync,no_subtree_check,all_squash,anonuid={uid},anongid={gid},insecure,fsid={fsid}"
    if access_mode == "allowlist":
        targets = allowed_cidrs
    else:
        targets = [*DEFAULT_LAN_IPV4_CIDRS, *DEFAULT_LAN_IPV6_CIDRS]
    return " ".join(f"{cidr}({opts})" for cidr in targets)


def get_status() -> dict[str, Any]:
    installed = bool(EXPORTFS_BIN)
    local_shares, local_disk = list_local_shares_status()
    usb_devices = list_usb_storage_devices()
    return {
        "ok": True,
        "installed": installed,
        "service_running": _is_nfs_service_active(),
        "firewall_active": _is_firewall_active(),
        "nfs_port": NFS_PORT,
        "hostname": socket.gethostname(),
        "lan_ips": _detect_primary_lan_ips(),
        "local_disk": local_disk,
        "local_shares": local_shares,
        "usb_devices": usb_devices,
        "active_export_paths": sorted(_read_active_export_paths()),
    }


def apply_nfs_server(payload: dict[str, Any]) -> dict[str, Any]:
    enabled = bool(payload.get("enabled", False))
    access_mode = str(payload.get("access_mode") or "lan_wg").strip().lower()
    if access_mode not in {"lan_wg", "allowlist"}:
        return {"ok": False, "error": "Ugyldig tilgangsmodus (bruk 'lan_wg' eller 'allowlist')."}

    try:
        allowed_cidrs = normalize_allowed_cidrs(payload.get("allowed_cidrs") or [])
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}

    if enabled and access_mode == "allowlist" and not allowed_cidrs:
        return {"ok": False, "error": "Legg inn minst én gyldig IP-adresse eller CIDR i hvitelisten."}

    if enabled and not EXPORTFS_BIN:
        return {
            "ok": False,
            "error": "Systempakken 'nfs-kernel-server' er ikke installert ennå. Kjør systemoppdatering.",
        }

    uid, gid = _resolve_media_uid_gid()
    _ensure_local_source_dirs(uid, gid)

    raw_local_cfg = payload.get("local_shares") if isinstance(payload.get("local_shares"), dict) else {}
    raw_usb_cfg = payload.get("usb_shares") if isinstance(payload.get("usb_shares"), dict) else {}
    auto_share_usb = bool(payload.get("auto_share_usb", True))
    auto_usb_mode = "ro" if str(payload.get("auto_usb_mode") or "rw").lower() == "ro" else "rw"

    if not enabled:
        if EXPORTS_FILE.is_file():
            try:
                EXPORTS_FILE.unlink()
            except OSError:
                pass
        if EXPORTFS_BIN:
            _run([EXPORTFS_BIN, "-ra"], timeout=8.0)
        if SYSTEMCTL_BIN:
            _run([SYSTEMCTL_BIN, "stop", "nfs-server.service"], timeout=10.0)
        _cleanup_stale_nfs_bind_mounts(set())
        _apply_nfs_firewall(False, access_mode, allowed_cidrs)
        st = get_status()
        st["warnings"] = []
        return st

    NFS_EXPORT_ROOT.mkdir(parents=True, exist_ok=True)
    NFS_USB_EXPORT_ROOT.mkdir(parents=True, exist_ok=True)
    os.chmod(NFS_EXPORT_ROOT, 0o755)
    os.chmod(NFS_USB_EXPORT_ROOT, 0o755)

    warnings: list[str] = []
    desired_exports: list[tuple[str, str]] = []  # (export_path, mode)
    desired_paths_set: set[str] = set()

    # 1. Lokale mapper
    for share_id, defn in LOCAL_SHARES_BY_ID.items():
        scfg = raw_local_cfg.get(share_id) if isinstance(raw_local_cfg.get(share_id), dict) else {}
        if not bool(scfg.get("enabled", False)):
            continue
        mode = "rw" if str(scfg.get("mode") or defn["default_mode"]).lower() == "rw" else "ro"
        ok_b, err_b = _ensure_bind_mount(defn["source"], defn["export_path"])
        if not ok_b:
            warnings.append(err_b)
            continue
        exp_str = str(defn["export_path"])
        desired_exports.append((exp_str, mode))
        desired_paths_set.add(exp_str)

    # 2. Tilkoblede USB-lagringsenheter
    usb_devs = list_usb_storage_devices()
    for dev in usb_devs:
        vol_id = dev["id"]
        ucfg = raw_usb_cfg.get(vol_id) if isinstance(raw_usb_cfg.get(vol_id), dict) else None
        if ucfg is not None:
            want_share = bool(ucfg.get("enabled", False))
            mode = "rw" if str(ucfg.get("mode") or auto_usb_mode).lower() == "rw" else "ro"
        else:
            want_share = auto_share_usb
            mode = auto_usb_mode

        if not want_share:
            continue

        if not dev["mounted"]:
            ok_m, err_m, refreshed = mount_usb_volume(vol_id)
            if not ok_m or not refreshed or not refreshed.get("mountpoint"):
                warnings.append(f"{dev['label']}: {err_m or 'Kunne ikke montere USB-volum.'}")
                continue
            dev = refreshed

        if dev.get("read_only_hw"):
            mode = "ro"

        src_mp = Path(dev["mountpoint"])
        exp_target = Path(dev["export_path"])
        ok_b, err_b = _ensure_bind_mount(src_mp, exp_target)
        if not ok_b:
            warnings.append(f"{dev['label']}: {err_b}")
            continue
        exp_str = str(exp_target)
        desired_exports.append((exp_str, mode))
        desired_paths_set.add(exp_str)

    # Fjern utgåtte bind-mounts
    _cleanup_stale_nfs_bind_mounts(desired_paths_set)

    # 3. Skriv /etc/nfs.conf.d/midio.conf og /etc/exports.d/midio-nas.exports
    conf_changed = _ensure_pinned_nfs_conf()
    EXPORTS_DIR.mkdir(parents=True, exist_ok=True)

    if desired_exports:
        lines = ["# Administreres automatisk av Midio NFS NAS – ikke rediger manuelt"]
        for exp_str, mode in desired_exports:
            specs = _build_export_client_specs(mode, access_mode, allowed_cidrs, uid, gid, exp_str)
            lines.append(f"{exp_str} {specs}")
        tmp_exp = EXPORTS_DIR / ".midio-nas.exports.tmp"
        tmp_exp.write_text("\n".join(lines) + "\n", encoding="utf-8")
        os.chmod(tmp_exp, 0o644)
        tmp_exp.replace(EXPORTS_FILE)
    else:
        if EXPORTS_FILE.is_file():
            try:
                EXPORTS_FILE.unlink()
            except OSError:
                pass

    # 4. Aktiver Zero Trust-brannmur FØR NFS-tjenesten åpnes
    ok_fw, err_fw = _apply_nfs_firewall(bool(desired_exports), access_mode, allowed_cidrs)
    if not ok_fw:
        return {"ok": False, "error": err_fw}

    # 5. Start / oppdater nfs-server og exportfs
    if MODPROBE_BIN:
        _run([MODPROBE_BIN, "nfsd"], timeout=5.0)

    if SYSTEMCTL_BIN:
        if desired_exports:
            _run([SYSTEMCTL_BIN, "start", "rpcbind.service"], timeout=10.0)
            if conf_changed and _is_nfs_service_active():
                _run([SYSTEMCTL_BIN, "restart", "nfs-server.service"], timeout=16.0)
            else:
                _run([SYSTEMCTL_BIN, "start", "nfs-server.service"], timeout=16.0)
        else:
            _run([SYSTEMCTL_BIN, "stop", "nfs-server.service"], timeout=10.0)

    if EXPORTFS_BIN:
        exp_res = _run([EXPORTFS_BIN, "-ra"], timeout=10.0)
        if exp_res.returncode != 0:
            err_msg = (exp_res.stderr or exp_res.stdout or "exportfs -ra feilet.").strip()[:220]
            warnings.append(err_msg)

    st = get_status()
    st["warnings"] = warnings
    return st


def _read_stdin_json() -> dict[str, Any]:
    raw = sys.stdin.read(65536)
    if not raw.strip():
        return {}
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("JSON-payload må være et objekt.")
    return data


def main() -> int:
    parser = argparse.ArgumentParser(description="Midio NFS NAS & USB-lagringshook")
    parser.add_argument("action", choices=["status", "apply", "usb-mount", "usb-unmount"])
    args = parser.parse_args()

    try:
        if args.action == "status":
            out = get_status()
        elif args.action == "apply":
            out = apply_nfs_server(_read_stdin_json())
        elif args.action == "usb-mount":
            payload = _read_stdin_json()
            ok_m, err_m, dev = mount_usb_volume(str(payload.get("id") or payload.get("kname") or ""))
            st = get_status()
            out = {**st, "ok": ok_m, "error": err_m, "mounted_device": dev}
        elif args.action == "usb-unmount":
            payload = _read_stdin_json()
            ok_u, err_u = unmount_usb_volume(str(payload.get("id") or payload.get("kname") or ""))
            st = get_status()
            out = {**st, "ok": ok_u, "error": err_u}
        else:
            out = {"ok": False, "error": "Ukjent handling."}
    except Exception as exc:
        out = {"ok": False, "error": str(exc)[:240]}

    sys.stdout.write(json.dumps(out, ensure_ascii=False) + "\n")
    sys.stdout.flush()
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())

"""Dedikert Lydbok-motor for Midio (100 % isolert fra OwnTone/FLAC-musikkbiblioteket).

Funksjoner:
- Indekserer enkeltfils lydbøker (.m4b, .m4a, .mp3 med ID3 CHAP, .opus, .ogg, .flac, .aac, .wav)
  og mappebaserte lydbøker (inkl. CD1/CD2-undermapper, .cue, desc.txt, metadata.json og Calibre/EPUB .opf).
- Ekstraherer kapitler med kumulativ tidslinje, bokbeskrivelse, forfatter, innleser og omslagsbilde.
- Håndterer sikker SMB/CIFS og NFS NAS-montering på /var/lib/midio/audiobooks-nas via root-hook.
- Flerdisks Lydbok-CD -> .m4b-ripper (cdparanoia + FFMETADATA1 kapitler + faststart .m4b).
"""

from __future__ import annotations

import hashlib
import html
import json
import logging
import os
import re
import shutil
import subprocess
import threading
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Callable

logger = logging.getLogger("midio.audiobooks")

AUDIOBOOK_EXTS = {
    ".m4b",
    ".m4a",
    ".mp4",
    ".mp3",
    ".opus",
    ".ogg",
    ".oga",
    ".flac",
    ".aac",
    ".wav",
    ".wma",
    ".aa",
    ".aaxc",
}
COVER_FILENAMES = (
    "cover.jpg",
    "cover.jpeg",
    "cover.png",
    "cover.webp",
    "folder.jpg",
    "folder.jpeg",
    "folder.png",
    "front.jpg",
    "audiobook.jpg",
)
DESC_FILENAMES = ("desc.txt", "description.txt", "summary.txt", "about.txt", "info.txt")
READER_FILENAMES = ("reader.txt", "narrator.txt")

_DISC_DIR_RE = re.compile(r"^(cd|disc|disk|plate|del|part|bok|vol|volume)\s*[-_.]?\s*\d+$", re.IGNORECASE)
_PART_FILE_RE = re.compile(r"\b(cd|disc|disk|plate|del|part|kapittel|chapter|ch|track|spor)\s*[-_.]?\s*\d+\b", re.IGNORECASE)
_NAT_SPLIT_RE = re.compile(r"(\d+)")
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_UNSAFE_FS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
_COVER_ID_RE = re.compile(r"^ab_[a-f0-9]{20}$")


def _natural_key(text: str) -> list[Any]:
    return [int(tok) if tok.isdigit() else tok.lower() for tok in _NAT_SPLIT_RE.split(text or "")]


def _clean_description(raw: str) -> str:
    if not raw:
        return ""
    txt = html.unescape(str(raw))
    txt = re.sub(r"(?i)<br\s*/?>", "\n", txt)
    txt = re.sub(r"(?i)</p\s*>", "\n\n", txt)
    txt = _HTML_TAG_RE.sub("", txt)
    lines = [ln.strip() for ln in txt.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    out: list[str] = []
    blank = False
    for ln in lines:
        if not ln:
            if not blank and out:
                out.append("")
            blank = True
        else:
            out.append(ln)
            blank = False
    return "\n".join(out).strip()[:4000]


def _safe_folder_segment(text: str, fallback: str) -> str:
    cleaned = _UNSAFE_FS_RE.sub("-", (text or "").strip()).strip(" .-_")
    return (cleaned[:90] or fallback)


def _compute_book_uid(source_kind: str, rel_path: str) -> str:
    norm = rel_path.replace("\\", "/").strip("/")
    digest = hashlib.sha1(f"{source_kind}::{norm.lower()}".encode("utf-8")).hexdigest()[:20]
    return f"ab_{source_kind}_{digest}"


def _compute_content_sig(title: str, author: str) -> str:
    norm_t = re.sub(r"\s+", " ", (title or "").strip().lower())
    norm_a = re.sub(r"\s+", " ", (author or "").strip().lower())
    return hashlib.sha1(f"{norm_t}|{norm_a}".encode("utf-8")).hexdigest()[:16]


def _parse_opf_sidecar(opf_path: Path) -> dict[str, str]:
    """Leser Calibre / EPUB metadata.opf sikkert (avviser DTD / eksterne XML-entiteter)."""
    try:
        raw = opf_path.read_text(encoding="utf-8", errors="replace")[:131072]
    except OSError:
        return {}
    if "<!ENTITY" in raw.upper() or "<!DOCTYPE" in raw.upper():
        return {}
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        return {}

    out: dict[str, str] = {}
    creators: list[str] = []
    for elem in root.iter():
        tag = elem.tag.split("}")[-1].lower()
        val = (elem.text or "").strip()
        if not val:
            continue
        if tag == "title" and "title" not in out:
            out["title"] = val[:240]
        elif tag == "creator":
            role = ""
            for k, v in elem.attrib.items():
                if k.split("}")[-1].lower() == "role":
                    role = str(v).lower()
            if role == "nrt":
                out.setdefault("narrator", val[:180])
            else:
                creators.append(val)
        elif tag == "description" and "description" not in out:
            out["description"] = _clean_description(val)
        elif tag == "meta":
            m_name = str(elem.attrib.get("name") or "").lower()
            m_content = str(elem.attrib.get("content") or "").strip()
            if m_name == "calibre:series" and m_content:
                out.setdefault("series", m_content[:140])
            elif m_name == "calibre:series_index" and m_content:
                out.setdefault("series_part", m_content[:24])
    if creators:
        out["author"] = ", ".join(dict.fromkeys(creators))[:180]
    return out


def _parse_cue_chapters(cue_path: Path, total_dur_sec: float) -> list[dict[str, Any]]:
    """Parser .cue-fil ved siden av enkeltfils MP3/FLAC/M4A-lydbok."""
    try:
        raw = cue_path.read_text(encoding="utf-8", errors="replace")[:131072]
    except OSError:
        return []

    tracks: list[dict[str, Any]] = []
    cur_track: dict[str, Any] | None = None
    for line in raw.splitlines():
        s = line.strip()
        m_tr = re.match(r"^TRACK\s+(\d+)\s+AUDIO", s, re.IGNORECASE)
        if m_tr:
            if cur_track and "start_sec" in cur_track:
                tracks.append(cur_track)
            cur_track = {"num": int(m_tr.group(1)), "title": f"Kapittel {int(m_tr.group(1))}"}
            continue
        if cur_track is None:
            continue
        m_ti = re.match(r'^TITLE\s+"?([^"]+)"?$', s, re.IGNORECASE)
        if m_ti:
            cur_track["title"] = m_ti.group(1).strip()[:200]
            continue
        m_ix = re.match(r"^INDEX\s+01\s+(\d+):(\d+):(\d+)", s, re.IGNORECASE)
        if m_ix:
            mm, ss, ff = int(m_ix.group(1)), int(m_ix.group(2)), int(m_ix.group(3))
            cur_track["start_sec"] = round(mm * 60.0 + ss + (ff / 75.0), 2)
    if cur_track and "start_sec" in cur_track:
        tracks.append(cur_track)

    if not tracks:
        return []

    chapters: list[dict[str, Any]] = []
    for idx, tr in enumerate(tracks):
        st = float(tr["start_sec"])
        en = float(tracks[idx + 1]["start_sec"]) if idx + 1 < len(tracks) else max(st + 1.0, total_dur_sec)
        chapters.append(
            {
                "index": idx,
                "title": tr["title"],
                "start_sec": int(round(st)),
                "end_sec": int(round(en)),
                "duration_sec": max(1, int(round(en - st))),
            }
        )
    return chapters


class AudiobookEngine:
    """Skanner, metadata-/omslagsekstraktor, NAS-monteringsleder og flerdisks Lydbok-CD -> .m4b-ripper."""

    def __init__(
        self,
        *,
        run_dir: Path,
        state_dir: Path,
        local_root: Path | None = None,
        nas_root: Path | None = None,
        is_simulator: bool = False,
    ) -> None:
        self.run_dir = run_dir
        self.state_dir = state_dir
        self.is_simulator = is_simulator
        self.local_root = local_root or (
            (self.state_dir / "audiobooks") if is_simulator else Path("/var/lib/midio/audiobooks")
        )
        self.nas_root = nas_root or (
            (self.state_dir / "audiobooks-nas") if is_simulator else Path("/var/lib/midio/audiobooks-nas")
        )
        self.covers_store_dir = (self.state_dir / "ab-covers") if is_simulator else Path("/var/lib/midio/ab-covers")
        self.covers_run_dir = self.run_dir / "ab_covers"
        self.overrides_dir = self.state_dir / "ab_meta_overrides"
        self.index_cache_path = self.state_dir / "audiobooks_index_v1.json"

        for d in (self.local_root, self.covers_store_dir, self.covers_run_dir, self.overrides_dir):
            try:
                d.mkdir(parents=True, exist_ok=True)
            except OSError:
                pass

        self._lock = threading.Lock()
        self._books_by_uid: dict[str, dict[str, Any]] = {}
        self._file_probe_cache: dict[str, dict[str, Any]] = {}
        self._last_scan_ts = 0.0
        self._load_probe_cache()

        # Flerdisks Lydbok-CD -> .m4b staging-tilstand
        self._rip_lock = threading.Lock()
        self._rip_state: dict[str, Any] = {
            "active": False,
            "stage": "idle",  # idle | ripping_disc | awaiting_next_disc | muxing_m4b | done | error
            "session_id": "",
            "title": "",
            "author": "",
            "narrator": "",
            "description": "",
            "discs_completed": 0,
            "current_disc": 0,
            "current_track": 0,
            "total_tracks_on_disc": 0,
            "percent": 0,
            "tracks_staged": [],
            "error": "",
            "output_book_uid": "",
        }
        self._rip_cancel_flag = False

    def _load_probe_cache(self) -> None:
        if not self.index_cache_path.is_file():
            return
        try:
            raw = json.loads(self.index_cache_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and isinstance(raw.get("probes"), dict):
                self._file_probe_cache = raw["probes"]
                self._sync_cached_covers_to_run()
        except (OSError, ValueError):
            self._file_probe_cache = {}

    def _save_probe_cache(self) -> None:
        try:
            tmp = self.index_cache_path.with_suffix(".tmp")
            payload = {"saved_at": time.time(), "probes": self._file_probe_cache}
            tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self.index_cache_path)
        except OSError:
            pass

    def _sync_cached_covers_to_run(self) -> None:
        try:
            self.covers_run_dir.mkdir(parents=True, exist_ok=True)
            for src in self.covers_store_dir.glob("ab_*.jpg"):
                dst = self.covers_run_dir / src.name
                if not dst.is_file():
                    shutil.copyfile(src, dst)
        except OSError:
            pass

    # -------------------------------------------------------------------------
    # NAS SMB/CIFS & NFS Montering via Zero Trust root-hook
    # -------------------------------------------------------------------------
    def _hook_path(self) -> Path:
        cand = Path("/opt/midio/hostd/hooks/manage_audiobook_nas.py")
        if cand.is_file():
            return cand
        return Path(__file__).resolve().parent.parent / "hooks" / "manage_audiobook_nas.py"

    def get_nas_mount_status(self) -> dict[str, Any]:
        if self.is_simulator:
            has_files = self.nas_root.is_dir() and any(self.nas_root.iterdir())
            return {
                "ok": True,
                "mounted": has_files,
                "target": str(self.nas_root),
                "source": "simulator://nas/audiobooks" if has_files else "",
                "fstype": "sim",
            }
        hook = self._hook_path()
        if not hook.is_file():
            return {"ok": False, "mounted": False, "target": str(self.nas_root), "error": "NAS-hook mangler."}
        try:
            res = subprocess.run(
                ["sudo", "-n", "/usr/bin/python3", str(hook), "status"],
                capture_output=True,
                text=True,
                timeout=6.0,
                check=False,
            )
            data = json.loads((res.stdout or "{}").strip() or "{}")
            if isinstance(data, dict) and "mounted" in data:
                return data
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
        return {"ok": True, "mounted": os.path.ismount(self.nas_root), "target": str(self.nas_root), "source": "", "fstype": ""}

    def mount_nas_share(self, cfg: dict[str, Any]) -> dict[str, Any]:
        if self.is_simulator:
            self.nas_root.mkdir(parents=True, exist_ok=True)
            return {"ok": True, "mounted": True, "target": str(self.nas_root), "source": f"//{cfg.get('host','')}/{cfg.get('share','')}", "fstype": "sim"}
        hook = self._hook_path()
        payload = {
            "protocol": str(cfg.get("protocol") or "smb").strip().lower(),
            "host": str(cfg.get("host") or "").strip(),
            "share": str(cfg.get("share") or "").strip(),
            "username": str(cfg.get("username") or "").strip(),
            "password": str(cfg.get("password") or ""),
            "domain": str(cfg.get("domain") or "").strip(),
            "uid": os.getuid(),
            "gid": os.getgid(),
        }
        try:
            res = subprocess.run(
                ["sudo", "-n", "/usr/bin/python3", str(hook), "mount"],
                input=json.dumps(payload, ensure_ascii=False),
                capture_output=True,
                text=True,
                timeout=18.0,
                check=False,
            )
            data = json.loads((res.stdout or "{}").strip() or "{}")
            if isinstance(data, dict):
                if data.get("ok"):
                    self.scan_library(force=True)
                return data
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            return {"ok": False, "error": f"Kunne ikke montere NAS-mappe: {exc}"}
        return {"ok": False, "error": "Ukjent feil ved NAS-montering."}

    def unmount_nas_share(self) -> dict[str, Any]:
        if self.is_simulator:
            return {"ok": True, "mounted": False, "target": str(self.nas_root)}
        hook = self._hook_path()
        try:
            res = subprocess.run(
                ["sudo", "-n", "/usr/bin/python3", str(hook), "unmount"],
                capture_output=True,
                text=True,
                timeout=10.0,
                check=False,
            )
            data = json.loads((res.stdout or "{}").strip() or "{}")
            self.scan_library(force=True)
            if isinstance(data, dict):
                return data
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            return {"ok": False, "error": f"Kunne ikke avmontere NAS: {exc}"}
        return {"ok": True, "mounted": False}

    # -------------------------------------------------------------------------
    # Metadata, Kapittel- og Omslagsskanning
    # -------------------------------------------------------------------------
    def _probe_audio_file(self, path: Path) -> dict[str, Any]:
        try:
            st = path.stat()
        except OSError:
            return {"duration_sec": 0.0, "tags": {}, "chapters": [], "has_embedded_art": False, "codec": ""}

        cache_key = str(path)
        sig = f"{int(st.st_mtime)}:{st.st_size}"
        cached = self._file_probe_cache.get(cache_key)
        if isinstance(cached, dict) and cached.get("sig") == sig:
            return cached

        ffprobe_bin = shutil.which("ffprobe")
        duration = 0.0
        tags: dict[str, str] = {}
        chapters: list[dict[str, Any]] = []
        has_pic = False
        codec_name = path.suffix.lstrip(".").upper()

        if ffprobe_bin:
            try:
                res = subprocess.run(
                    [
                        ffprobe_bin,
                        "-v",
                        "quiet",
                        "-print_format",
                        "json",
                        "-show_format",
                        "-show_chapters",
                        "-show_streams",
                        str(path),
                    ],
                    capture_output=True,
                    text=True,
                    timeout=9.0,
                    check=False,
                )
                if res.returncode == 0 and res.stdout:
                    pdata = json.loads(res.stdout)
                    fmt = pdata.get("format") or {}
                    duration = max(0.0, float(fmt.get("duration") or 0.0))
                    raw_tags = fmt.get("tags") or {}
                    if isinstance(raw_tags, dict):
                        for k, v in raw_tags.items():
                            if v is not None:
                                tags[str(k).strip().lower()] = str(v).strip()

                    for stream in pdata.get("streams") or []:
                        if not isinstance(stream, dict):
                            continue
                        stype = str(stream.get("codec_type") or "")
                        if stype == "audio" and not codec_name:
                            codec_name = str(stream.get("codec_name") or "").upper()
                        elif stype == "audio" and stream.get("codec_name"):
                            codec_name = str(stream.get("codec_name")).upper()
                        if stype == "video":
                            disp = stream.get("disposition") or {}
                            if disp.get("attached_pic") or str(stream.get("codec_name") or "") in {"mjpeg", "png", "webp"}:
                                has_pic = True
                        st_tags = stream.get("tags") or {}
                        if isinstance(st_tags, dict):
                            for k, v in st_tags.items():
                                kl = str(k).strip().lower()
                                if v is not None and kl not in tags:
                                    tags[kl] = str(v).strip()

                    raw_chaps = pdata.get("chapters") or []
                    for idx, ch in enumerate(raw_chaps):
                        if not isinstance(ch, dict):
                            continue
                        c_start = max(0.0, float(ch.get("start_time") or 0.0))
                        c_end = max(c_start, float(ch.get("end_time") or duration or c_start))
                        c_tags = ch.get("tags") or {}
                        c_title = ""
                        if isinstance(c_tags, dict):
                            c_title = str(c_tags.get("title") or c_tags.get("TITLE") or "").strip()
                        chapters.append(
                            {
                                "index": idx,
                                "title": (c_title or f"Kapittel {idx + 1}")[:220],
                                "start_sec": int(round(c_start)),
                                "end_sec": int(round(c_end)),
                                "duration_sec": max(1, int(round(c_end - c_start))),
                            }
                        )
            except (OSError, ValueError, subprocess.SubprocessError):
                pass

        # Sjekk Vorbis CHAPTERxxx-tags (brukes ofte i .ogg / .opus lydbøker) dersom ffprobe chapters var tom
        if not chapters and tags:
            vorbis_ch: list[tuple[str, float]] = []
            for k, v in tags.items():
                m = re.match(r"^chapter(\d{2,4})$", k)
                if m:
                    num_s = m.group(1)
                    t_parts = v.split(":")
                    try:
                        if len(t_parts) == 3:
                            sec = int(t_parts[0]) * 3600 + int(t_parts[1]) * 60 + float(t_parts[2])
                            nm = tags.get(f"chapter{num_s}name") or f"Kapittel {int(num_s)}"
                            vorbis_ch.append((nm, sec))
                    except ValueError:
                        continue
            if vorbis_ch:
                vorbis_ch.sort(key=lambda x: x[1])
                for idx, (nm, st_s) in enumerate(vorbis_ch):
                    en_s = vorbis_ch[idx + 1][1] if idx + 1 < len(vorbis_ch) else max(st_s + 1.0, duration)
                    chapters.append(
                        {
                            "index": idx,
                            "title": nm[:220],
                            "start_sec": int(round(st_s)),
                            "end_sec": int(round(en_s)),
                            "duration_sec": max(1, int(round(en_s - st_s))),
                        }
                    )

        # Sjekk .cue-fil med samme filstammenavn
        if not chapters:
            cue_cand = path.with_suffix(".cue")
            if cue_cand.is_file():
                chapters = _parse_cue_chapters(cue_cand, duration)

        probed = {
            "sig": sig,
            "duration_sec": round(duration, 2),
            "tags": tags,
            "chapters": chapters,
            "has_embedded_art": has_pic,
            "codec": codec_name[:16] or path.suffix.lstrip(".").upper(),
        }
        self._file_probe_cache[cache_key] = probed
        return probed

    def _ensure_book_cover(self, book_uid: str, book_dir: Path, first_audio: Path, has_embedded: bool) -> str:
        uid_hash = hashlib.sha1(book_uid.encode("utf-8")).hexdigest()[:20]
        cover_id = f"ab_{uid_hash}"
        store_jpg = self.covers_store_dir / f"{cover_id}.jpg"
        run_jpg = self.covers_run_dir / f"{cover_id}.jpg"

        # 1. Egendefinert opplastet cover-override har høyeste prioritet
        override_img = self.overrides_dir / f"{cover_id}.jpg"
        if override_img.is_file() and override_img.stat().st_size > 256:
            try:
                shutil.copyfile(override_img, store_jpg)
                shutil.copyfile(override_img, run_jpg)
                return cover_id
            except OSError:
                pass

        if store_jpg.is_file() and store_jpg.stat().st_size > 256:
            if not run_jpg.is_file():
                try:
                    shutil.copyfile(store_jpg, run_jpg)
                except OSError:
                    pass
            return cover_id

        # 2. Sidecar cover.jpg / folder.jpg i bokmappen
        ffmpeg_bin = shutil.which("ffmpeg")
        if book_dir.is_dir():
            for cname in COVER_FILENAMES:
                cand = book_dir / cname
                if cand.is_file() and 256 < cand.stat().st_size <= 10 * 1024 * 1024:
                    try:
                        if cand.suffix.lower() in {".jpg", ".jpeg"} or not ffmpeg_bin:
                            shutil.copyfile(cand, store_jpg)
                        else:
                            subprocess.run(
                                [ffmpeg_bin, "-y", "-loglevel", "error", "-i", str(cand), "-vf", "scale='min(640,iw)':-2", str(store_jpg)],
                                timeout=4.0,
                                check=False,
                                stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL,
                            )
                        if store_jpg.is_file() and store_jpg.stat().st_size > 256:
                            shutil.copyfile(store_jpg, run_jpg)
                            return cover_id
                    except (OSError, subprocess.SubprocessError):
                        break

        # 3. Innebygd omslag i .m4b / .mp3 / .flac
        if has_embedded and ffmpeg_bin and first_audio.is_file():
            try:
                subprocess.run(
                    [
                        ffmpeg_bin,
                        "-y",
                        "-loglevel",
                        "error",
                        "-i",
                        str(first_audio),
                        "-an",
                        "-vf",
                        "scale='min(640,iw)':-2",
                        "-vframes",
                        "1",
                        str(store_jpg),
                    ],
                    timeout=5.0,
                    check=False,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                if store_jpg.is_file() and store_jpg.stat().st_size > 256:
                    shutil.copyfile(store_jpg, run_jpg)
                    return cover_id
            except (OSError, subprocess.SubprocessError):
                pass
        return ""

    def _read_folder_sidecars(self, folder: Path) -> dict[str, Any]:
        meta: dict[str, Any] = {}
        if not folder.is_dir():
            return meta

        # 1. Audiobookshelf / Midio metadata.json
        for jname in ("midio_book.json", "metadata.json"):
            jp = folder / jname
            if jp.is_file() and jp.stat().st_size <= 262_144:
                try:
                    jdata = json.loads(jp.read_text(encoding="utf-8", errors="replace"))
                    if isinstance(jdata, dict):
                        if jdata.get("title"):
                            meta.setdefault("title", str(jdata["title"]).strip()[:240])
                        if jdata.get("subtitle"):
                            meta.setdefault("subtitle", str(jdata["subtitle"]).strip()[:240])
                        authors = jdata.get("authors") or jdata.get("author")
                        if isinstance(authors, list) and authors:
                            a_names = [
                                (str(a.get("name") if isinstance(a, dict) else a).strip())
                                for a in authors
                            ]
                            meta.setdefault("author", ", ".join([x for x in a_names if x])[:180])
                        elif isinstance(authors, str) and authors.strip():
                            meta.setdefault("author", authors.strip()[:180])
                        narrators = jdata.get("narrators") or jdata.get("narrator")
                        if isinstance(narrators, list) and narrators:
                            meta.setdefault("narrator", ", ".join(str(x).strip() for x in narrators if x)[:180])
                        elif isinstance(narrators, str) and narrators.strip():
                            meta.setdefault("narrator", narrators.strip()[:180])
                        if jdata.get("description"):
                            meta.setdefault("description", _clean_description(str(jdata["description"])))
                except (OSError, ValueError):
                    pass

        # 2. Calibre / EPUB .opf
        for opf in sorted(folder.glob("*.opf"))[:2]:
            opf_meta = _parse_opf_sidecar(opf)
            for k, v in opf_meta.items():
                if v:
                    meta.setdefault(k, v)

        # 3. desc.txt / reader.txt
        if "description" not in meta:
            for dname in DESC_FILENAMES:
                dp = folder / dname
                if dp.is_file() and dp.stat().st_size <= 131_072:
                    try:
                        txt = _clean_description(dp.read_text(encoding="utf-8", errors="replace"))
                        if txt:
                            meta["description"] = txt
                            break
                    except OSError:
                        pass
        if "narrator" not in meta:
            for rname in READER_FILENAMES:
                rp = folder / rname
                if rp.is_file() and rp.stat().st_size <= 4096:
                    try:
                        rtxt = rp.read_text(encoding="utf-8", errors="replace").strip()
                        if rtxt:
                            meta["narrator"] = rtxt.splitlines()[0].strip()[:180]
                            break
                    except OSError:
                        pass
        return meta

    def _load_override_meta(self, book_uid: str) -> dict[str, Any]:
        uid_hash = hashlib.sha1(book_uid.encode("utf-8")).hexdigest()[:20]
        ov_file = self.overrides_dir / f"ab_{uid_hash}.json"
        if not ov_file.is_file():
            return {}
        try:
            data = json.loads(ov_file.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def save_book_override_metadata(
        self,
        book_uid: str,
        *,
        title: str | None = None,
        author: str | None = None,
        narrator: str | None = None,
        description: str | None = None,
        cover_bytes: bytes | None = None,
    ) -> dict[str, Any] | None:
        with self._lock:
            existing = self._books_by_uid.get(book_uid)
        if not existing:
            self.scan_library(force=True)
            with self._lock:
                existing = self._books_by_uid.get(book_uid)
        if not existing:
            return None

        uid_hash = hashlib.sha1(book_uid.encode("utf-8")).hexdigest()[:20]
        cover_id = f"ab_{uid_hash}"
        ov = self._load_override_meta(book_uid)
        if title is not None and title.strip():
            ov["title"] = title.strip()[:240]
        if author is not None:
            ov["author"] = author.strip()[:180]
        if narrator is not None:
            ov["narrator"] = narrator.strip()[:180]
        if description is not None:
            ov["description"] = _clean_description(description)

        self.overrides_dir.mkdir(parents=True, exist_ok=True)
        ov_file = self.overrides_dir / f"{cover_id}.json"
        ov_file.write_text(json.dumps(ov, ensure_ascii=False, indent=2), encoding="utf-8")

        if cover_bytes and len(cover_bytes) > 256:
            ov_img = self.overrides_dir / f"{cover_id}.jpg"
            ffmpeg_bin = shutil.which("ffmpeg")
            raw_tmp = self.overrides_dir / f"{cover_id}.upload"
            raw_tmp.write_bytes(cover_bytes)
            try:
                if ffmpeg_bin:
                    subprocess.run(
                        [ffmpeg_bin, "-y", "-loglevel", "error", "-i", str(raw_tmp), "-vf", "scale='min(640,iw)':-2", str(ov_img)],
                        timeout=5.0,
                        check=False,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                if not ov_img.is_file() or ov_img.stat().st_size <= 256:
                    shutil.copyfile(raw_tmp, ov_img)
            finally:
                raw_tmp.unlink(missing_ok=True)

        self.scan_library(force=True)
        return self.get_book(book_uid)

    def _collect_book_units_in_root(self, root: Path, source_kind: str) -> list[dict[str, Any]]:
        if not root.is_dir():
            return []

        dir_audio_map: dict[Path, list[Path]] = {}
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            # Hopp over skjulte mapper og midlertidige staging-mapper
            dirnames[:] = sorted(
                [d for d in dirnames if not d.startswith(".") and d != "__pycache__"],
                key=_natural_key,
            )
            cur_dir = Path(dirpath)
            audio_files = [
                cur_dir / fn
                for fn in filenames
                if not fn.startswith(".") and Path(fn).suffix.lower() in AUDIOBOOK_EXTS
            ]
            if audio_files:
                audio_files.sort(key=lambda p: _natural_key(p.name))
                dir_audio_map[cur_dir] = audio_files

        if not dir_audio_map:
            return []

        # Slå sammen undermapper som heter CD1, CD2, Disc 1, Del 1 osv. opp til sin foreldrebokmappe
        grouped_dirs: dict[Path, list[Path]] = {}
        for folder, files in sorted(dir_audio_map.items(), key=lambda kv: _natural_key(str(kv[0]))):
            if folder != root and _DISC_DIR_RE.match(folder.name) and folder.parent != root:
                grouped_dirs.setdefault(folder.parent, []).extend(files)
            elif folder != root and _DISC_DIR_RE.match(folder.name) and folder.parent == root:
                grouped_dirs.setdefault(folder, []).extend(files)
            else:
                grouped_dirs.setdefault(folder, []).extend(files)

        books: list[dict[str, Any]] = []
        for book_dir, files in grouped_dirs.items():
            files.sort(key=lambda p: _natural_key(str(p.relative_to(book_dir))))
            # Filer rett i rotmappen (eller flere separate .m4b-romaner i samme forfatter-/seriemappe) behandles som egne bøker
            m4b_only = all(f.suffix.lower() == ".m4b" for f in files)
            looks_multipart = any(_PART_FILE_RE.search(f.stem) for f in files)
            split_each_file = (book_dir == root) or (len(files) > 1 and m4b_only and not looks_multipart)

            if split_each_file:
                for single_file in files:
                    built = self._build_book_record(
                        root=root,
                        source_kind=source_kind,
                        book_dir=single_file.parent,
                        files=[single_file],
                        rel_key=str(single_file.relative_to(root)),
                    )
                    if built:
                        books.append(built)
            else:
                built = self._build_book_record(
                    root=root,
                    source_kind=source_kind,
                    book_dir=book_dir,
                    files=files,
                    rel_key=str(book_dir.relative_to(root)),
                )
                if built:
                    books.append(built)
        return books

    def _build_book_record(
        self,
        *,
        root: Path,
        source_kind: str,
        book_dir: Path,
        files: list[Path],
        rel_key: str,
    ) -> dict[str, Any] | None:
        if not files:
            return None

        book_uid = _compute_book_uid(source_kind, rel_key)
        probes = [self._probe_audio_file(f) for f in files]
        first_tags = probes[0].get("tags") or {}
        sidecar = self._read_folder_sidecars(book_dir) if book_dir != root else {}
        override = self._load_override_meta(book_uid)

        # Utled boktittel (prioriter override -> sidecar -> album/title tag -> mappenavn/filnavn)
        fallback_title = files[0].stem if len(files) == 1 else book_dir.name
        if len(files) == 1:
            raw_title = (
                override.get("title")
                or sidecar.get("title")
                or first_tags.get("album")
                or first_tags.get("title")
                or fallback_title
            )
        else:
            raw_title = (
                override.get("title")
                or sidecar.get("title")
                or first_tags.get("album")
                or fallback_title
            )
        title = str(raw_title).strip()[:240] or fallback_title[:240]

        # Utled forfatter (fallback til overordnet mappenavn dersom strukturen er Forfatter/Boktittel)
        parent_author = ""
        if book_dir != root and book_dir.parent != root:
            parent_author = book_dir.parent.name
        author = str(
            override.get("author")
            or sidecar.get("author")
            or first_tags.get("album_artist")
            or first_tags.get("artist")
            or first_tags.get("author")
            or parent_author
            or ""
        ).strip()[:180]

        narrator = str(
            override.get("narrator")
            or sidecar.get("narrator")
            or first_tags.get("composer")
            or first_tags.get("narrator")
            or first_tags.get("performer")
            or first_tags.get("read_by")
            or ""
        ).strip()[:180]
        if narrator and narrator.lower() == author.lower():
            # Mange eldre MP3-filer kopierer forfatter inn i composer; behold kun hvis eksplisitt satt eller ulik
            if not (override.get("narrator") or sidecar.get("narrator") or first_tags.get("narrator")):
                narrator = ""

        raw_desc = (
            override.get("description")
            or sidecar.get("description")
            or first_tags.get("description")
            or first_tags.get("synopsis")
            or first_tags.get("comment")
            or first_tags.get("longdescription")
            or ""
        )
        description = _clean_description(str(raw_desc))

        series = str(sidecar.get("series") or first_tags.get("series") or first_tags.get("movement") or "").strip()[:140]
        series_part = str(sidecar.get("series_part") or first_tags.get("series-part") or first_tags.get("movement_index") or "").strip()[:24]

        # Bygg samlet kapittel-tidslinje på tvers av enkeltfil eller flere kapittelfiler
        chapters: list[dict[str, Any]] = []
        file_entries: list[dict[str, Any]] = []
        cum_sec = 0.0

        for f_idx, (f_path, pr) in enumerate(zip(files, probes)):
            f_dur = max(1.0, float(pr.get("duration_sec") or 0.0))
            f_rel = str(f_path.relative_to(root)).replace("\\", "/")
            f_start = int(round(cum_sec))
            f_end = int(round(cum_sec + f_dur))
            file_entries.append(
                {
                    "file_index": f_idx,
                    "file_rel_path": f_rel,
                    "abs_path": str(f_path),
                    "start_sec": f_start,
                    "end_sec": f_end,
                    "duration_sec": max(1, int(round(f_dur))),
                }
            )

            emb_chaps = pr.get("chapters") or []
            if len(files) == 1 and emb_chaps:
                for ch in emb_chaps:
                    c_st = max(0, int(ch.get("start_sec") or 0))
                    c_en = max(c_st + 1, int(ch.get("end_sec") or f_end))
                    chapters.append(
                        {
                            "index": len(chapters),
                            "title": str(ch.get("title") or f"Kapittel {len(chapters) + 1}")[:220],
                            "start_sec": c_st,
                            "end_sec": c_en,
                            "duration_sec": max(1, c_en - c_st),
                            "file_index": 0,
                            "file_rel_path": f_rel,
                            "file_offset_sec": c_st,
                        }
                    )
            elif len(files) > 1 and len(emb_chaps) > 1:
                for ch in emb_chaps:
                    loc_st = max(0, int(ch.get("start_sec") or 0))
                    loc_en = max(loc_st + 1, int(ch.get("end_sec") or int(round(f_dur))))
                    chapters.append(
                        {
                            "index": len(chapters),
                            "title": str(ch.get("title") or f"Kapittel {len(chapters) + 1}")[:220],
                            "start_sec": f_start + loc_st,
                            "end_sec": f_start + loc_en,
                            "duration_sec": max(1, loc_en - loc_st),
                            "file_index": f_idx,
                            "file_rel_path": f_rel,
                            "file_offset_sec": loc_st,
                        }
                    )
            else:
                f_tags = pr.get("tags") or {}
                ch_label = str(f_tags.get("title") or "").strip()
                if not ch_label or (len(files) == 1 and ch_label.lower() == title.lower()):
                    ch_label = "Hele lydboken" if len(files) == 1 else f_path.stem
                chapters.append(
                    {
                        "index": len(chapters),
                        "title": ch_label[:220],
                        "start_sec": f_start,
                        "end_sec": f_end,
                        "duration_sec": max(1, f_end - f_start),
                        "file_index": f_idx,
                        "file_rel_path": f_rel,
                        "file_offset_sec": 0,
                    }
                )
            cum_sec += f_dur

        total_duration_sec = max(1, int(round(cum_sec)))
        has_any_embedded_art = any(bool(p.get("has_embedded_art")) for p in probes)
        cover_id = self._ensure_book_cover(book_uid, book_dir, files[0], has_any_embedded_art)
        cover_url = f"/artwork/audiobook/{cover_id}" if cover_id else ""

        latest_mtime = max((f.stat().st_mtime for f in files if f.exists()), default=0.0)
        return {
            "book_uid": book_uid,
            "content_sig": _compute_content_sig(title, author),
            "source_kind": source_kind,
            "rel_path": rel_key.replace("\\", "/"),
            "title": title,
            "author": author or "Ukjent forfatter",
            "narrator": narrator,
            "description": description,
            "series": series,
            "series_part": series_part,
            "codec": str(probes[0].get("codec") or files[0].suffix.lstrip(".").upper()),
            "file_count": len(files),
            "chapter_count": len(chapters),
            "duration_sec": total_duration_sec,
            "cover_id": cover_id,
            "cover_url": cover_url,
            "added_ts": int(latest_mtime),
            "chapters": chapters,
            "files": file_entries,
        }

    def scan_library(self, force: bool = False) -> list[dict[str, Any]]:
        now = time.time()
        with self._lock:
            if not force and self._books_by_uid and (now - self._last_scan_ts) < 8.0:
                return [self._summary_view(b) for b in self._books_by_uid.values()]

        books_list: list[dict[str, Any]] = []
        books_list.extend(self._collect_book_units_in_root(self.local_root, "local"))
        if self.nas_root.is_dir():
            books_list.extend(self._collect_book_units_in_root(self.nas_root, "nas"))

        books_list.sort(key=lambda b: (_natural_key(b["author"]), _natural_key(b["series"] or ""), _natural_key(b["title"])))
        by_uid = {b["book_uid"]: b for b in books_list}
        self._save_probe_cache()

        with self._lock:
            self._books_by_uid = by_uid
            self._last_scan_ts = time.time()
            return [self._summary_view(b) for b in books_list]

    @staticmethod
    def _summary_view(book: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in book.items() if k not in {"chapters", "files"}}

    def list_books(self, query: str = "", force_rescan: bool = False) -> list[dict[str, Any]]:
        items = self.scan_library(force=force_rescan)
        q = (query or "").strip().lower()
        if not q:
            return items
        return [
            b
            for b in items
            if q in b["title"].lower()
            or q in b["author"].lower()
            or q in (b.get("narrator") or "").lower()
            or q in (b.get("series") or "").lower()
            or q in (b.get("description") or "").lower()
        ]

    def get_book(self, book_uid: str) -> dict[str, Any] | None:
        with self._lock:
            b = self._books_by_uid.get(book_uid)
        if b is None:
            self.scan_library(force=True)
            with self._lock:
                b = self._books_by_uid.get(book_uid)
        if b is None:
            return None
        # Returner offentlig kopi uten interne abs_path i files
        copy_b = dict(b)
        copy_b["chapters"] = [dict(c) for c in b.get("chapters", [])]
        return copy_b

    def resolve_playback_target(self, book_uid: str, book_position_sec: int = 0) -> dict[str, Any] | None:
        """Oversetter ønsket bok-posisjon (sekunder i hele boka) til riktig kapittelfil, lokal offset og aktivt kapittel."""
        with self._lock:
            b = self._books_by_uid.get(book_uid)
        if b is None:
            self.scan_library(force=True)
            with self._lock:
                b = self._books_by_uid.get(book_uid)
        if b is None:
            return None

        files = b.get("files") or []
        chapters = b.get("chapters") or []
        if not files:
            return None

        clamped_pos = max(0, min(max(0, int(b["duration_sec"]) - 1), int(book_position_sec)))
        chosen_file = files[-1]
        for fe in files:
            if fe["start_sec"] <= clamped_pos < fe["end_sec"]:
                chosen_file = fe
                break

        file_offset_sec = max(0, clamped_pos - int(chosen_file["start_sec"]))

        chosen_chap = chapters[0] if chapters else {"index": 0, "title": b["title"], "start_sec": 0, "end_sec": b["duration_sec"]}
        for ch in chapters:
            if ch["start_sec"] <= clamped_pos < ch["end_sec"]:
                chosen_chap = ch
                break
        else:
            if chapters and clamped_pos >= chapters[-1]["start_sec"]:
                chosen_chap = chapters[-1]

        cover_file = ""
        if b.get("cover_id") and _COVER_ID_RE.match(str(b["cover_id"])):
            src_cov = self.covers_store_dir / f"{b['cover_id']}.jpg"
            if src_cov.is_file():
                active_cov = self.run_dir / "ab_cover.jpg"
                try:
                    shutil.copyfile(src_cov, active_cov)
                    airplay_art_dir = self.run_dir / "artwork"
                    airplay_art_dir.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(src_cov, airplay_art_dir / "airplay_cover.bin")
                    cover_file = str(active_cov)
                except OSError:
                    pass

        return {
            "book": b,
            "abs_path": chosen_file["abs_path"],
            "file_index": chosen_file["file_index"],
            "file_rel_path": chosen_file["file_rel_path"],
            "file_start_sec": chosen_file["start_sec"],
            "file_offset_sec": file_offset_sec,
            "book_position_sec": clamped_pos,
            "chapter": chosen_chap,
            "artwork_file": cover_file,
        }

    # -------------------------------------------------------------------------
    # Flerdisks Lydbok-CD -> én samlet .m4b med kapitler
    # -------------------------------------------------------------------------
    def get_cd_rip_status(self) -> dict[str, Any]:
        with self._rip_lock:
            st = dict(self._rip_state)
            st["tracks_staged_count"] = len(self._rip_state.get("tracks_staged") or [])
            st.pop("tracks_staged", None)
            return st

    def cancel_cd_rip(self) -> dict[str, Any]:
        with self._rip_lock:
            self._rip_cancel_flag = True
            sid = str(self._rip_state.get("session_id") or "")
            if not self._rip_state.get("active"):
                self._reset_rip_locked(sid)
        return self.get_cd_rip_status()

    def _reset_rip_locked(self, sid: str) -> None:
        if sid:
            stage_dir = self.local_root / ".cd_staging" / sid
            shutil.rmtree(stage_dir, ignore_errors=True)
        self._rip_state = {
            "active": False,
            "stage": "idle",
            "session_id": "",
            "title": "",
            "author": "",
            "narrator": "",
            "description": "",
            "discs_completed": 0,
            "current_disc": 0,
            "current_track": 0,
            "total_tracks_on_disc": 0,
            "percent": 0,
            "tracks_staged": [],
            "error": "",
            "output_book_uid": "",
        }
        self._rip_cancel_flag = False

    def start_cd_disc_rip(
        self,
        *,
        usb_cd: Any,
        meta: dict[str, Any],
        on_done_cb: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        disc = usb_cd.get_current_disc() if usb_cd else None
        if not disc and not self.is_simulator:
            return {"ok": False, "error": "Ingen lyd-CD funnet i USB CD-spilleren."}

        with self._rip_lock:
            if self._rip_state.get("active") and self._rip_state.get("stage") in {"ripping_disc", "muxing_m4b"}:
                return {"ok": False, "error": "En lydbok-CD rippes allerede."}

            sid = self._rip_state.get("session_id") or hashlib.sha1(f"{time.time()}".encode()).hexdigest()[:12]
            next_disc_no = int(self._rip_state.get("discs_completed") or 0) + 1
            title = str(meta.get("title") or self._rip_state.get("title") or (disc or {}).get("album") or "Lydbok fra CD").strip()[:200]
            author = str(meta.get("author") or self._rip_state.get("author") or (disc or {}).get("artist") or "Ukjent forfatter").strip()[:160]
            narrator = str(meta.get("narrator") or self._rip_state.get("narrator") or "").strip()[:160]
            desc = _clean_description(str(meta.get("description") or self._rip_state.get("description") or ""))

            tracks = list((disc or {}).get("tracks") or [{"num": 1, "title": "Kapittel 1", "duration_sec": 120}])
            self._rip_cancel_flag = False
            self._rip_state.update(
                {
                    "active": True,
                    "stage": "ripping_disc",
                    "session_id": sid,
                    "title": title,
                    "author": author,
                    "narrator": narrator,
                    "description": desc,
                    "current_disc": next_disc_no,
                    "current_track": 1,
                    "total_tracks_on_disc": len(tracks),
                    "percent": 2,
                    "error": "",
                }
            )

        threading.Thread(
            target=self._rip_disc_worker,
            args=(sid, next_disc_no, tracks, usb_cd, on_done_cb),
            name="audiobook-cd-rip",
            daemon=True,
        ).start()
        return {"ok": True, "cd_rip": self.get_cd_rip_status()}

    def _rip_disc_worker(
        self,
        sid: str,
        disc_no: int,
        tracks: list[dict[str, Any]],
        usb_cd: Any,
        on_done_cb: Callable[[], None] | None,
    ) -> None:
        stage_dir = self.local_root / ".cd_staging" / sid
        stage_dir.mkdir(parents=True, exist_ok=True)
        ffmpeg_bin = shutil.which("ffmpeg")
        cdparanoia_bin = shutil.which("cdparanoia")
        dev_path = getattr(usb_cd, "device_path", "/dev/sr0") if usb_cd else "/dev/sr0"

        try:
            for idx, tr in enumerate(tracks):
                with self._rip_lock:
                    if self._rip_cancel_flag:
                        self._reset_rip_locked(sid)
                        return
                    self._rip_state["current_track"] = idx + 1
                    self._rip_state["percent"] = max(3, int(round((idx / max(1, len(tracks))) * 95)))

                t_num = int(tr.get("num") or (idx + 1))
                out_m4a = stage_dir / f"d{disc_no:02d}_t{t_num:03d}.m4a"

                if self.is_simulator:
                    if ffmpeg_bin:
                        subprocess.run(
                            [
                                ffmpeg_bin,
                                "-y",
                                "-loglevel",
                                "error",
                                "-f",
                                "lavfi",
                                "-i",
                                "sine=frequency=440:duration=2",
                                "-c:a",
                                "aac",
                                "-b:a",
                                "96k",
                                str(out_m4a),
                            ],
                            timeout=10.0,
                            check=True,
                        )
                else:
                    if not cdparanoia_bin or not ffmpeg_bin:
                        raise RuntimeError("Mangler cdparanoia eller ffmpeg på systemet.")
                    p_cd = subprocess.Popen(
                        [cdparanoia_bin, "-q", "-Z", "-S", "4", "-d", str(dev_path), str(t_num), "-"],
                        stdout=subprocess.PIPE,
                        stderr=subprocess.DEVNULL,
                    )
                    p_ff = subprocess.Popen(
                        [
                            ffmpeg_bin,
                            "-y",
                            "-loglevel",
                            "error",
                            "-i",
                            "pipe:0",
                            "-vn",
                            "-c:a",
                            "aac",
                            "-b:a",
                            "96k",
                            "-ar",
                            "44100",
                            str(out_m4a),
                        ],
                        stdin=p_cd.stdout,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.PIPE,
                    )
                    if p_cd.stdout:
                        p_cd.stdout.close()
                    _out, ff_err = p_ff.communicate(timeout=900)
                    p_cd.wait(timeout=15)
                    if p_ff.returncode != 0 or not out_m4a.is_file() or out_m4a.stat().st_size < 512:
                        raise RuntimeError(f"Feil ved ripping av spor {t_num}: {(ff_err or b'').decode('utf-8', 'replace')[:140]}")

                probe = self._probe_audio_file(out_m4a)
                dur_ms = max(1000, int(round(float(probe.get("duration_sec") or tr.get("duration_sec") or 60.0) * 1000)))
                raw_tr_title = str(tr.get("title") or "").strip()
                if not raw_tr_title or re.match(r"^(track|spor)\s*\d+$", raw_tr_title, re.IGNORECASE):
                    ch_title = f"Plate {disc_no} – Kapittel {t_num}" if disc_no > 1 else f"Kapittel {t_num}"
                else:
                    ch_title = f"Plate {disc_no} – {raw_tr_title}" if disc_no > 1 else raw_tr_title

                with self._rip_lock:
                    self._rip_state["tracks_staged"].append(
                        {
                            "disc": disc_no,
                            "track": t_num,
                            "title": ch_title[:200],
                            "path": str(out_m4a),
                            "duration_ms": dur_ms,
                        }
                    )

            # Løs ut platen pent slik at brukeren kan sette inn Plate 2 eller trykke «Fullfør .m4b»
            if usb_cd and hasattr(usb_cd, "eject_disc") and not self.is_simulator:
                try:
                    usb_cd.eject_disc()
                except Exception:
                    pass

            with self._rip_lock:
                self._rip_state["discs_completed"] = disc_no
                self._rip_state["stage"] = "awaiting_next_disc"
                self._rip_state["percent"] = 100
        except Exception as exc:
            logger.warning("Lydbok-CD-ripping feilet: %s", exc)
            with self._rip_lock:
                self._rip_state["stage"] = "error"
                self._rip_state["active"] = False
                self._rip_state["error"] = str(exc)[:220]
        finally:
            if on_done_cb:
                try:
                    on_done_cb()
                except Exception:
                    pass

    def finalize_cd_m4b(self, meta: dict[str, Any] | None = None) -> dict[str, Any]:
        """Syr alle rippede lydbok-CD-plater sammen til én ekte .m4b-fil med FFMETADATA1-kapitler."""
        ffmpeg_bin = shutil.which("ffmpeg")
        if not ffmpeg_bin:
            return {"ok": False, "error": "Mangler ffmpeg for å bygge .m4b-lydbok."}

        with self._rip_lock:
            sid = str(self._rip_state.get("session_id") or "")
            staged = list(self._rip_state.get("tracks_staged") or [])
            if not sid or not staged:
                return {"ok": False, "error": "Ingen rippede CD-spor klare til å ferdigstilles."}
            if meta:
                if meta.get("title"):
                    self._rip_state["title"] = str(meta["title"]).strip()[:200]
                if meta.get("author"):
                    self._rip_state["author"] = str(meta["author"]).strip()[:160]
                if meta.get("narrator") is not None:
                    self._rip_state["narrator"] = str(meta["narrator"]).strip()[:160]
                if meta.get("description") is not None:
                    self._rip_state["description"] = _clean_description(str(meta["description"]))
            title = self._rip_state["title"] or "Lydbok"
            author = self._rip_state["author"] or "Ukjent forfatter"
            narrator = self._rip_state["narrator"] or ""
            description = self._rip_state["description"] or ""
            self._rip_state["stage"] = "muxing_m4b"
            self._rip_state["percent"] = 96

        stage_dir = self.local_root / ".cd_staging" / sid
        concat_txt = stage_dir / "concat.txt"
        ffmeta_txt = stage_dir / "ffmetadata.txt"

        def _esc_ffmeta(val: str) -> str:
            return (
                val.replace("\\", "\\\\")
                .replace("=", "\\=")
                .replace(";", "\\;")
                .replace("#", "\\#")
                .replace("\n", "\\\n")
            )

        concat_lines: list[str] = []
        meta_lines: list[str] = [
            ";FFMETADATA1",
            f"title={_esc_ffmeta(title)}",
            f"album={_esc_ffmeta(title)}",
            f"artist={_esc_ffmeta(author)}",
            f"album_artist={_esc_ffmeta(author)}",
            "genre=Audiobook",
        ]
        if narrator:
            meta_lines.append(f"composer={_esc_ffmeta(narrator)}")
        if description:
            meta_lines.append(f"description={_esc_ffmeta(description)}")
            meta_lines.append(f"comment={_esc_ffmeta(description)}")

        cur_ms = 0
        for item in staged:
            p_esc = str(item["path"]).replace("'", "'\\''")
            concat_lines.append(f"file '{p_esc}'")
            end_ms = cur_ms + max(1000, int(item["duration_ms"]))
            meta_lines.extend(
                [
                    "",
                    "[CHAPTER]",
                    "TIMEBASE=1/1000",
                    f"START={cur_ms}",
                    f"END={end_ms}",
                    f"title={_esc_ffmeta(item['title'])}",
                ]
            )
            cur_ms = end_ms

        concat_txt.write_text("\n".join(concat_lines) + "\n", encoding="utf-8")
        ffmeta_txt.write_text("\n".join(meta_lines) + "\n", encoding="utf-8")

        dest_dir = self.local_root / _safe_folder_segment(author, "Lydboker") / _safe_folder_segment(title, "Lydbok")
        dest_dir.mkdir(parents=True, exist_ok=True)
        out_m4b = dest_dir / f"{_safe_folder_segment(title, 'Lydbok')}.m4b"

        res = subprocess.run(
            [
                ffmpeg_bin,
                "-y",
                "-loglevel",
                "error",
                "-f",
                "concat",
                "-safe",
                "0",
                "-i",
                str(concat_txt),
                "-i",
                str(ffmeta_txt),
                "-map_metadata",
                "1",
                "-map_chapters",
                "1",
                "-c:a",
                "copy",
                "-movflags",
                "+faststart",
                str(out_m4b),
            ],
            capture_output=True,
            text=True,
            timeout=300.0,
            check=False,
        )
        if res.returncode != 0 or not out_m4b.is_file():
            err_s = (res.stderr or "Muxing til .m4b feilet.").strip()[:200]
            with self._rip_lock:
                self._rip_state["stage"] = "error"
                self._rip_state["active"] = False
                self._rip_state["error"] = err_s
            return {"ok": False, "error": err_s}

        if description:
            (dest_dir / "desc.txt").write_text(description, encoding="utf-8")
        if narrator:
            (dest_dir / "reader.txt").write_text(narrator, encoding="utf-8")

        shutil.rmtree(stage_dir, ignore_errors=True)
        self.scan_library(force=True)
        rel_key = str(dest_dir.relative_to(self.local_root))
        out_uid = _compute_book_uid("local", rel_key)
        if not self.get_book(out_uid):
            out_uid = _compute_book_uid("local", str(out_m4b.relative_to(self.local_root)))

        with self._rip_lock:
            self._reset_rip_locked("")
            self._rip_state["stage"] = "done"
            self._rip_state["output_book_uid"] = out_uid
            self._rip_state["percent"] = 100

        return {"ok": True, "book_uid": out_uid, "book": self.get_book(out_uid), "cd_rip": self.get_cd_rip_status()}

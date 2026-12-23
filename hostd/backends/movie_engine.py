"""Dedikert Film- og DVD-motor for Midio («TV & Film»).

Funksjoner:
- Multi-format indeks og metadata-skanner for lokale filmer (/var/lib/midio/movies),
  nettverksdelt filmbibliotek via SMB/NFS (/var/lib/midio/movies-nas) og USB-lagring (/media, /mnt).
- Støtter Matroska (.mkv), AVI (.avi/.divx), MPEG-1/2 (.mpg/.mpeg/.vob/.ts/.m2ts),
  MP4/M4V/MOV (.mp4/.m4v/.mov), WebM (.webm), Windows Media (.wmv/.asf), Flash/OGG (.flv/.ogv),
  DVD-avbildninger (.iso) og utpakkede DVD-mapper (VIDEO_TS).
- Smart tittel-, årstall- og TV-serie-gjenkjenning (S01E02 / 1x02 / Sesong) med sesonggruppering.
- Undertekster (.srt, .vtt, .ass, innebygde MKV/MP4-tekstspor -> WebVTT med tidsforskyvning ved spoling,
  samt innebygde DVD VobSub/PGS bitmap-undertekster med valgfri FFmpeg-innbygging for nettleser).
- Fysisk USB DVD-ROM (/dev/sr0): skånsom sameksistens med lyd-CD (UsbCdController),
  støtte for krypterte kommersielle DVD-er (libdvdcss2), hovedfilm + tittel-/kapittelvalg,
  og 1-klikks tapsfri DVD -> .mkv-ripping rett til filmbiblioteket.
- Sanntids nettleserstrømming over UNIX-socket (/run/midio/movie_stream.sock):
  lynrask tapsfri H.264-remux (-c:v copy -c:a aac) når mulig, og automatisk transkoding
  til fragmentert MP4 for AVI, MPEG-2, DVD, HEVC, WMV m.m.
"""

from __future__ import annotations

import errno
import fcntl
import hashlib
import ipaddress
import json
import logging
import os
import re
import shutil
import socket
import subprocess
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable

logger = logging.getLogger("midio.movies")

MOVIE_EXTS = {
    ".mkv",
    ".avi",
    ".divx",
    ".mpg",
    ".mpeg",
    ".mp4",
    ".m4v",
    ".mov",
    ".webm",
    ".ts",
    ".m2ts",
    ".vob",
    ".iso",
    ".wmv",
    ".asf",
    ".flv",
    ".ogv",
    ".3gp",
}

SUBTITLE_EXTS = {".srt", ".vtt", ".ass", ".ssa"}
TEXT_SUB_CODECS = {"subrip", "srt", "ass", "ssa", "mov_text", "webvtt", "text", "utf8"}
BITMAP_SUB_CODECS = {"dvd_subtitle", "hdmv_pgs_subtitle", "xsub", "dvb_subtitle"}

POSTER_FILENAMES = (
    "poster.jpg",
    "poster.jpeg",
    "poster.png",
    "poster.webp",
    "folder.jpg",
    "folder.jpeg",
    "folder.png",
    "cover.jpg",
    "cover.jpeg",
    "cover.png",
    "movie.jpg",
    "front.jpg",
)

_IGNORED_DIRS = {
    "__pycache__",
    "__macosx",
    "@eadir",
    "@recycle",
    "#recycle",
    ".@__thumb",
    "$recycle.bin",
    "system volume information",
    "lost+found",
    ".trash",
    ".trashes",
}

_GENERIC_MOVIE_DIRS = {
    "movies",
    "movie",
    "filmer",
    "film",
    "video",
    "videos",
    "videoer",
    "tv",
    "series",
    "serier",
    "tv-serier",
    "shows",
    "media",
    "nas",
    "smb",
    "usb",
    "downloads",
    "barn",
    "barnefilmer",
    "voksen",
    "familie",
    "hd",
    "4k",
    "dvd",
}

# Linux cdrom.h ioctl-konstanter (deler /dev/sr0 høflig med UsbCdController)
_CDROM_DRIVE_STATUS = 0x5326
_CDROM_DISC_STATUS = 0x5327
_CDROMEJECT = 0x5309
_CDS_DISC_OK = 4
_CDS_AUDIO = 100
_CDS_DATA_1 = 101
_CDS_DATA_2 = 102
_CDS_XA_2_1 = 103
_CDS_XA_2_2 = 104
_CDS_MIXED = 105

_LANG_NAMES: dict[str, str] = {
    "no": "Norsk",
    "nor": "Norsk",
    "nb": "Norsk (Bokmål)",
    "nob": "Norsk (Bokmål)",
    "nn": "Norsk (Nynorsk)",
    "nno": "Norsk (Nynorsk)",
    "en": "Engelsk",
    "eng": "Engelsk",
    "sv": "Svensk",
    "swe": "Svensk",
    "da": "Dansk",
    "dan": "Dansk",
    "de": "Tysk",
    "ger": "Tysk",
    "deu": "Tysk",
    "fr": "Fransk",
    "fre": "Fransk",
    "fra": "Fransk",
    "es": "Spansk",
    "spa": "Spansk",
    "it": "Italiensk",
    "ita": "Italiensk",
    "fi": "Finsk",
    "fin": "Finsk",
    "nl": "Nederlandsk",
    "dut": "Nederlandsk",
    "nld": "Nederlandsk",
    "ja": "Japansk",
    "jpn": "Japansk",
    "ko": "Koreansk",
    "kor": "Koreansk",
    "zh": "Kinesisk",
    "chi": "Kinesisk",
    "zho": "Kinesisk",
    "pl": "Polsk",
    "pol": "Polsk",
    "ru": "Russisk",
    "rus": "Russisk",
}

_SERIES_SXXEYY_RE = re.compile(
    r"(?:^|[\s._\-(\[])[Ss](\d{1,2})[\s._\-]?[Ee](\d{1,3})(?:[\s._\-]?[Ee]\d{1,3})?(?=$|[\s._\-)\]])"
)
_SERIES_X_RE = re.compile(r"(?:^|[\s._\-(\[])(\d{1,2})x(\d{2,3})(?=$|[\s._\-)\]])", re.IGNORECASE)
_SEASON_DIR_RE = re.compile(r"^(?:season|sesong|s)\s*0*(\d{1,2})$", re.IGNORECASE)
_EPISODE_ONLY_RE = re.compile(r"^(?:episode|ep|avsnitt|e)?\s*0*(\d{1,3})(?:[\s._\-]+(.+))?$", re.IGNORECASE)
_YEAR_TOKEN_RE = re.compile(r"(?:^|[\s._\-(\[])((?:19[2-9]\d|20[0-3]\d))(?=$|[\s._\-)\]])")

_QUALITY_NOISE_RE = re.compile(
    r"\b(?:"
    r"2160p|1080p|1080i|720p|576p|480p|4k|uhd|hdr|hdr10|dolby\.?vision|dv|"
    r"bluray|blu-ray|bdrip|brrip|dvdrip|dvdscr|dvd-r|dvdr|web-dl|webdl|webrip|hdtv|pdtv|hdrip|remux|"
    r"x264|x265|h\.?264|h\.?265|hevc|avc|xvid|divx|mpeg2|vc-1|vp9|av1|10bit|8bit|"
    r"aac|ac3|eac3|dd5\.?1|dts|dts-hd|truehd|atmos|flac|mp3|5\.1|7\.1|2\.0|"
    r"proper|repack|extended|unrated|directors\.?cut|remastered|multi|nordic|subs?|subbed|"
    r"yify|yts|rarbg|etrg|evo|ntb|amzn|nf|dsnp|hmax|atvp"
    r")\b.*$",
    re.IGNORECASE,
)
_BRACKET_NOISE_RE = re.compile(
    r"[\[(]\s*(?:2160p|1080p|720p|480p|4k|dvd|dvdrip|bluray|brrip|webrip|x264|x265|h264|hevc|xvid|eng|nor|nordic|multi)[^)\]]*[\])]",
    re.IGNORECASE,
)
_VTS_CHUNK_RE = re.compile(r"^vts_\d{2}_[0-9]\.(?:vob|ifo|bup)$", re.IGNORECASE)
_SRT_TIME_RE = re.compile(
    r"(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})\s*-->\s*(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})(.*)"
)
_LSDVD_TITLE_RE = re.compile(
    r"Title:\s*(\d+),\s*Length:\s*(\d+):(\d+):(\d+)(?:\.\d+)?\s*Chapters:\s*(\d+).*?Audio streams:\s*(\d+).*?Subpictures:\s*(\d+)",
    re.IGNORECASE,
)
_LSDVD_LONGEST_RE = re.compile(r"Longest track:\s*(\d+)", re.IGNORECASE)
_LSDVD_DISC_TITLE_RE = re.compile(r"Disc Title:\s*(.+)", re.IGNORECASE)
_MOVIE_UID_SAFE_RE = re.compile(r"^[a-zA-Z0-9_-]{6,80}$")
_UNSAFE_FILENAME_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')


def _human_lang(code: str) -> str:
    clean = (code or "").strip().lower().split("-")[0].split("_")[0]
    if not clean or clean in {"und", "unk", "unknown"}:
        return ""
    return _LANG_NAMES.get(clean, clean.upper())


def _is_public_https_url(url: str) -> bool:
    """SSRF-vern for valgfritt oppslag av filmplakat (kun offentlig HTTPS)."""
    try:
        sp = urllib.parse.urlsplit(url)
        if sp.scheme != "https" or not sp.hostname:
            return False
        infos = socket.getaddrinfo(sp.hostname, sp.port or 443, type=socket.SOCK_STREAM)
        if not infos:
            return False
        for info in infos:
            ip = ipaddress.ip_address(info[4][0])
            if (
                ip.is_private
                or ip.is_loopback
                or ip.is_link_local
                or ip.is_multicast
                or ip.is_reserved
                or ip.is_unspecified
            ):
                return False
        return True
    except (OSError, ValueError):
        return False


def parse_movie_filename(file_path: Path, root_path: Path | None = None) -> dict[str, Any]:
    """Rydder filnavn og mappenavn til lesbar tittel, årstall, oppløsning og ev. TV-serie (S01E02)."""
    is_dvd_folder = file_path.is_dir()
    if is_dvd_folder:
        raw_stem = file_path.parent.name if file_path.name.upper() == "VIDEO_TS" else file_path.name
        ext_badge = "DVD"
    else:
        raw_stem = file_path.stem
        ext_low = file_path.suffix.lower().lstrip(".")
        ext_map = {
            "mkv": "MKV",
            "avi": "AVI",
            "divx": "AVI",
            "mpg": "MPEG",
            "mpeg": "MPEG",
            "vob": "DVD/VOB",
            "ts": "MPEG-TS",
            "m2ts": "M2TS",
            "mp4": "MP4",
            "m4v": "MP4",
            "mov": "MOV",
            "webm": "WEBM",
            "wmv": "WMV",
            "asf": "WMV",
            "iso": "DVD-ISO",
            "flv": "FLV",
            "ogv": "OGV",
        }
        ext_badge = ext_map.get(ext_low, ext_low.upper() or "VIDEO")

    parent_name = ""
    grandparent_name = ""
    try:
        rel = file_path.relative_to(root_path) if root_path else file_path
        parts = rel.parts
        if len(parts) >= 2:
            p_cand = parts[-2]
            if p_cand.upper() == "VIDEO_TS" and len(parts) >= 3:
                p_cand = parts[-3]
            if p_cand.lower() not in _GENERIC_MOVIE_DIRS:
                parent_name = p_cand
        if len(parts) >= 3:
            gp_cand = parts[-3]
            if gp_cand.lower() not in _GENERIC_MOVIE_DIRS:
                grandparent_name = gp_cand
    except ValueError:
        pass

    combined_check = f"{parent_name} {raw_stem}".strip()
    quality_badge = ""
    low_check = combined_check.lower()
    if "2160p" in low_check or "4k" in low_check or "uhd" in low_check:
        quality_badge = "4K"
    elif "1080p" in low_check or "1080i" in low_check:
        quality_badge = "1080p"
    elif "720p" in low_check:
        quality_badge = "720p"
    elif "dvd" in low_check or is_dvd_folder or ext_badge.startswith("DVD"):
        quality_badge = "DVD"

    # 1. Sjekk om dette er en TV-serie (S01E02 / 1x02 / Sesong-mappe)
    season_num: int | None = None
    episode_num: int | None = None
    series_raw = ""
    ep_title_raw = ""

    m_se = _SERIES_SXXEYY_RE.search(raw_stem) or _SERIES_X_RE.search(raw_stem)
    if m_se:
        season_num = int(m_se.group(1))
        episode_num = int(m_se.group(2))
        series_raw = raw_stem[: m_se.start()].strip(" ._-([")
        ep_title_raw = raw_stem[m_se.end() :].strip(" ._-)]")
        if not series_raw and parent_name:
            if _SEASON_DIR_RE.match(parent_name) and grandparent_name:
                series_raw = grandparent_name
            else:
                series_raw = parent_name
    elif parent_name:
        m_sdir = _SEASON_DIR_RE.match(parent_name.replace("_", " ").strip())
        if m_sdir and grandparent_name:
            m_ep = _EPISODE_ONLY_RE.match(raw_stem)
            if m_ep:
                season_num = int(m_sdir.group(1))
                episode_num = int(m_ep.group(1))
                series_raw = grandparent_name
                ep_title_raw = (m_ep.group(2) or "").strip()

    def _clean_text(raw: str) -> tuple[str, int | None]:
        txt = _BRACKET_NOISE_RE.sub(" ", raw or "")
        txt = txt.replace(".", " ").replace("_", " ")
        year_found: int | None = None
        for m_yr in _YEAR_TOKEN_RE.finditer(txt):
            yr = int(m_yr.group(1))
            # Hvis årstallet ikke står aller først i tittelen (f.eks. "2001 A Space Odyssey")
            if m_yr.start() > 1:
                year_found = yr
                txt = txt[: m_yr.start()]
                break
        txt = _QUALITY_NOISE_RE.sub("", txt)
        txt = re.sub(r"\s*[\[(]\s*[\])]\s*", " ", txt)
        txt = re.sub(r"\s+", " ", txt).strip(" -–—._([")
        return txt, year_found

    if season_num is not None and episode_num is not None and series_raw:
        clean_series, yr = _clean_text(series_raw)
        clean_ep, _ = _clean_text(ep_title_raw)
        clean_series = clean_series or series_raw.replace(".", " ").replace("_", " ").strip()
        ep_code = f"S{season_num:02d}E{episode_num:02d}"
        disp_title = f"{clean_series} – {ep_code}" + (f" · {clean_ep}" if clean_ep else "")
        s_key = re.sub(r"[^a-z0-9æøå]+", "-", clean_series.lower()).strip("-") or "serie"
        return {
            "title": disp_title,
            "clean_name": clean_series,
            "year": yr,
            "is_series": True,
            "series_key": s_key,
            "series_title": clean_series,
            "season_num": season_num,
            "episode_num": episode_num,
            "episode_title": clean_ep or f"Episode {episode_num}",
            "format_badge": ext_badge,
            "quality_badge": quality_badge,
        }

    # Vanlig spillefilm: bruk mappenavn dersom selve filnavnet er generisk (f.eks. "movie.mkv" eller "VIDEO_TS")
    source_label = raw_stem
    if (
        raw_stem.lower() in {"movie", "film", "video", "video_ts", "disc1", "cd1", "feature", "main"}
        and parent_name
    ):
        source_label = parent_name

    clean_title, year = _clean_text(source_label)
    if not year and parent_name and parent_name != source_label:
        _, parent_year = _clean_text(parent_name)
        if parent_year:
            year = parent_year
    if not clean_title:
        clean_title = source_label.replace(".", " ").replace("_", " ").strip() or "Ukjent film"

    return {
        "title": clean_title,
        "clean_name": clean_title,
        "year": year,
        "is_series": False,
        "series_key": "",
        "series_title": "",
        "season_num": None,
        "episode_num": None,
        "episode_title": "",
        "format_badge": ext_badge,
        "quality_badge": quality_badge,
    }


def _decode_subtitle_bytes(raw: bytes) -> str:
    """Dekoder undertekstfiler (.srt/.vtt/.ass) trygt med støtte for UTF-8 BOM og nordisk Latin-1/CP1252."""
    for enc in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _fmt_vtt_ts(total_sec: float) -> str:
    clamped = max(0.0, total_sec)
    hrs = int(clamped // 3600)
    rem = clamped - (hrs * 3600)
    mins = int(rem // 60)
    secs = rem - (mins * 60)
    whole = int(secs)
    ms = int(round((secs - whole) * 1000))
    if ms >= 1000:
        whole += 1
        ms -= 1000
    return f"{hrs:02d}:{mins:02d}:{whole:02d}.{ms:03d}"


def _parse_ts_sec(h: str, m: str, s: str, ms: str) -> float:
    ms_clean = (ms + "000")[:3]
    return int(h) * 3600 + int(m) * 60 + int(s) + (int(ms_clean) / 1000.0)


def convert_srt_or_vtt_to_webvtt(text: str, start_offset_sec: float = 0.0) -> str:
    """Konverterer .srt eller .vtt til gyldig WebVTT og forskyver tidskoder med -start_offset_sec."""
    norm = text.replace("\r\n", "\n").replace("\r", "\n").lstrip("\ufeff")
    lines = norm.split("\n")
    out_blocks: list[str] = ["WEBVTT", ""]
    offset = max(0.0, float(start_offset_sec or 0.0))

    i = 0
    n = len(lines)
    # Hopp over eksisterende WEBVTT-header
    if i < n and lines[i].strip().upper().startswith("WEBVTT"):
        i += 1
        while i < n and lines[i].strip():
            i += 1

    while i < n:
        line = lines[i].strip()
        if not line:
            i += 1
            continue
        m_ts = _SRT_TIME_RE.match(line)
        if not m_ts and (i + 1) < n:
            m_next = _SRT_TIME_RE.match(lines[i + 1].strip())
            if m_next and line.isdigit():
                i += 1
                m_ts = m_next
        if not m_ts:
            i += 1
            continue

        t_start = _parse_ts_sec(m_ts.group(1), m_ts.group(2), m_ts.group(3), m_ts.group(4))
        t_end = _parse_ts_sec(m_ts.group(5), m_ts.group(6), m_ts.group(7), m_ts.group(8))
        trailing_settings = (m_ts.group(9) or "").rstrip()
        i += 1
        cue_lines: list[str] = []
        while i < n and lines[i].strip() != "":
            cue_lines.append(lines[i])
            i += 1

        adj_end = t_end - offset
        if adj_end <= 0.05 or not cue_lines:
            continue
        adj_start = max(0.0, t_start - offset)
        header = f"{_fmt_vtt_ts(adj_start)} --> {_fmt_vtt_ts(adj_end)}"
        if trailing_settings:
            header = f"{header}{trailing_settings}"
        out_blocks.append(header)
        out_blocks.extend(cue_lines)
        out_blocks.append("")

    return "\n".join(out_blocks) + "\n"


def convert_ass_to_webvtt(text: str, start_offset_sec: float = 0.0) -> str:
    """Lettvekts ASS/SSA -> WebVTT-konvertering for eldre anime-/MKV-sidecar-undertekster."""
    out: list[str] = ["WEBVTT", ""]
    offset = max(0.0, float(start_offset_sec or 0.0))
    ass_ts_re = re.compile(r"^(\d+):(\d{2}):(\d{2})\.(\d{1,2})$")
    tag_strip_re = re.compile(r"\{[^}]*\}")

    for raw_line in text.splitlines():
        if not raw_line.startswith("Dialogue:"):
            continue
        parts = raw_line[len("Dialogue:") :].split(",", 9)
        if len(parts) < 10:
            continue
        m1 = ass_ts_re.match(parts[1].strip())
        m2 = ass_ts_re.match(parts[2].strip())
        if not m1 or not m2:
            continue
        s1 = int(m1.group(1)) * 3600 + int(m1.group(2)) * 60 + int(m1.group(3)) + int(m1.group(4).ljust(2, "0")) / 100.0
        s2 = int(m2.group(1)) * 3600 + int(m2.group(2)) * 60 + int(m2.group(3)) + int(m2.group(4).ljust(2, "0")) / 100.0
        if (s2 - offset) <= 0.05:
            continue
        body = tag_strip_re.sub("", parts[9]).replace("\\N", "\n").replace("\\n", "\n").strip()
        if not body:
            continue
        out.append(f"{_fmt_vtt_ts(max(0.0, s1 - offset))} --> {_fmt_vtt_ts(s2 - offset)}")
        out.append(body)
        out.append("")
    return "\n".join(out) + "\n"


class MovieEngine:
    """Kjerneklasse for filmkatalog, DVD-ROM, undertekster, fremdrift og nettleserstrømming."""

    def __init__(
        self,
        *,
        run_dir: Path,
        state_dir: Path,
        local_root: Path | None = None,
        nas_root: Path | None = None,
        posters_dir: Path | None = None,
        extra_roots: list[Path] | None = None,
        dvd_device: str = "/dev/sr0",
        is_simulator: bool = False,
        enable_stream_server: bool = True,
        enable_dvd_poller: bool = True,
        is_cd_busy_cb: Callable[[], bool] | None = None,
        on_state_change_cb: Callable[[], None] | None = None,
    ) -> None:
        self.run_dir = run_dir
        self.state_dir = state_dir
        self.local_root = local_root or (
            (state_dir / "movies") if is_simulator else Path("/var/lib/midio/movies")
        )
        self.nas_root = nas_root or (
            (state_dir / "movies-nas") if is_simulator else Path("/var/lib/midio/movies-nas")
        )
        self.posters_dir = posters_dir or (
            (state_dir / "movie-posters") if is_simulator else Path("/var/lib/midio/movie-posters")
        )
        self.extra_roots = list(extra_roots or [])
        self.dvd_device = dvd_device
        self.is_simulator = is_simulator
        self._is_cd_busy_cb = is_cd_busy_cb
        self._on_state_change_cb = on_state_change_cb

        self.local_root.mkdir(parents=True, exist_ok=True)
        self.nas_root.mkdir(parents=True, exist_ok=True)
        self.posters_dir.mkdir(parents=True, exist_ok=True)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.run_dir.mkdir(parents=True, exist_ok=True)

        self.index_cache_path = self.state_dir / "movie_index_cache.json"
        self.progress_path = self.state_dir / "movie_progress.json"
        self.config_path = self.state_dir / "movie_config.json"
        self.stream_sock_path = self.run_dir / "movie_stream.sock"

        self._lock = threading.RLock()
        self._scan_lock = threading.Lock()
        self._scanning = False
        self._last_scan_ts = 0.0
        self._probe_cache: dict[str, dict[str, Any]] = {}
        self._movies_by_uid: dict[str, dict[str, Any]] = {}
        self._catalog_list: list[dict[str, Any]] = []
        self._series_list: list[dict[str, Any]] = []
        self._progress_by_profile: dict[str, dict[str, dict[str, Any]]] = {}
        self._sim_nas_mounted = False

        self._cfg: dict[str, Any] = {
            "cinema_lights_enabled": True,
            "cinema_brightness_pct": 18,
            "pause_brightness_pct": 38,
            "tv_audio_mode": "hdmi",  # "hdmi" | "airplay_lipsync"
            "airplay_lipsync_delay_sec": -2.15,
            "online_posters_enabled": False if is_simulator else True,
        }

        # Fysisk DVD-ROM og ripper-tilstand
        self._dvd_lock = threading.Lock()
        self._dvd_drive_present = False
        self._dvd_probing = False
        self._dvd_disc: dict[str, Any] | None = None
        self._dvd_playing_tv = False
        self._dvd_active_streams = 0
        self._rip_cancel_ev = threading.Event()
        self._rip_proc: subprocess.Popen[str] | None = None
        self._rip_state: dict[str, Any] = {
            "active": False,
            "title_num": 0,
            "disc_title": "",
            "output_name": "",
            "dest_path": "",
            "percent": 0,
            "elapsed_sec": 0,
            "duration_sec": 0,
            "error": "",
            "completed_at": 0.0,
        }

        self._stop_ev = threading.Event()
        self._active_stream_procs: list[subprocess.Popen[bytes]] = []
        self._stream_srv_sock: socket.socket | None = None

        self._load_config()
        self._load_progress()
        self._load_index_cache()

        if enable_stream_server:
            self._start_stream_socket_server()
        if enable_dvd_poller and not self.is_simulator:
            threading.Thread(target=self._dvd_poll_loop, name="midio-dvd-poll", daemon=True).start()

    def close(self) -> None:
        self._stop_ev.set()
        self.cancel_dvd_rip()
        with self._lock:
            procs = list(self._active_stream_procs)
            self._active_stream_procs.clear()
        for p in procs:
            try:
                p.terminate()
            except OSError:
                pass
        if self._stream_srv_sock is not None:
            try:
                self._stream_srv_sock.close()
            except OSError:
                pass

    # -------------------------------------------------------------------------
    # Konfigurasjon & Lagring
    # -------------------------------------------------------------------------
    def _load_config(self) -> None:
        if not self.config_path.is_file():
            return
        try:
            raw = json.loads(self.config_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                self.update_config(raw, persist=False)
        except (OSError, ValueError):
            pass

    def update_config(self, updates: dict[str, Any], *, persist: bool = True) -> dict[str, Any]:
        with self._lock:
            if "cinema_lights_enabled" in updates:
                self._cfg["cinema_lights_enabled"] = bool(updates["cinema_lights_enabled"])
            if "cinema_brightness_pct" in updates:
                self._cfg["cinema_brightness_pct"] = max(5, min(70, int(updates["cinema_brightness_pct"])))
            if "pause_brightness_pct" in updates:
                self._cfg["pause_brightness_pct"] = max(10, min(90, int(updates["pause_brightness_pct"])))
            if "tv_audio_mode" in updates:
                mode = str(updates["tv_audio_mode"] or "hdmi").strip().lower()
                if mode in {"hdmi", "airplay_lipsync"}:
                    self._cfg["tv_audio_mode"] = mode
            if "airplay_lipsync_delay_sec" in updates:
                try:
                    self._cfg["airplay_lipsync_delay_sec"] = max(
                        -4.5, min(2.0, round(float(updates["airplay_lipsync_delay_sec"]), 2))
                    )
                except (TypeError, ValueError):
                    pass
            if "online_posters_enabled" in updates:
                self._cfg["online_posters_enabled"] = bool(updates["online_posters_enabled"])
            snap = dict(self._cfg)
        if persist:
            try:
                tmp = self.config_path.with_suffix(".tmp")
                tmp.write_text(json.dumps(snap, ensure_ascii=False, indent=2), encoding="utf-8")
                tmp.replace(self.config_path)
            except OSError:
                pass
        return snap

    def get_config(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._cfg)

    def _load_progress(self) -> None:
        if not self.progress_path.is_file():
            return
        try:
            raw = json.loads(self.progress_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                with self._lock:
                    self._progress_by_profile = {
                        str(k): dict(v) for k, v in raw.items() if isinstance(v, dict)
                    }
        except (OSError, ValueError):
            pass

    def _persist_progress(self) -> None:
        with self._lock:
            payload = json.dumps(self._progress_by_profile, ensure_ascii=False)
        try:
            tmp = self.progress_path.with_suffix(".tmp")
            tmp.write_text(payload, encoding="utf-8")
            tmp.replace(self.progress_path)
        except OSError:
            pass

    def save_progress(
        self,
        *,
        profile_slug: str,
        movie_uid: str,
        position_sec: float,
        duration_sec: float = 0.0,
        audio_idx: int | None = None,
        sub_key: str | None = None,
    ) -> dict[str, Any]:
        pslug = re.sub(r"[^a-z0-9_-]+", "", (profile_slug or "felles").strip().lower())[:48] or "felles"
        uid = (movie_uid or "").strip()
        if not _MOVIE_UID_SAFE_RE.match(uid):
            return {"ok": False, "error": "Ugyldig film-ID."}

        pos = max(0, int(round(float(position_sec or 0.0))))
        with self._lock:
            mov = self._movies_by_uid.get(uid)
            known_dur = int(mov.get("duration_sec") or 0) if mov else 0
            dur = max(known_dur, int(round(float(duration_sec or 0.0))))
            completed = bool(dur >= 45 and pos >= int(dur * 0.93))
            prof_map = self._progress_by_profile.setdefault(pslug, {})
            prev = prof_map.get(uid) or {}
            entry = {
                "movie_uid": uid,
                "position_sec": 0 if completed else pos,
                "last_position_sec": pos,
                "duration_sec": dur,
                "completed": completed,
                "audio_idx": int(audio_idx) if audio_idx is not None else int(prev.get("audio_idx") or 0),
                "sub_key": str(sub_key) if sub_key is not None else str(prev.get("sub_key") or ""),
                "updated_at": int(time.time()),
            }
            prof_map[uid] = entry
        self._persist_progress()
        return {"ok": True, "progress": entry}

    def get_profile_progress(self, profile_slug: str) -> dict[str, dict[str, Any]]:
        pslug = re.sub(r"[^a-z0-9_-]+", "", (profile_slug or "felles").strip().lower())[:48] or "felles"
        with self._lock:
            return {k: dict(v) for k, v in (self._progress_by_profile.get(pslug) or {}).items()}

    # -------------------------------------------------------------------------
    # NAS-montering (SMB/NFS via manage_audiobook_nas.py --target movies)
    # -------------------------------------------------------------------------
    def _nas_hook_path(self) -> Path:
        cand = Path("/opt/midio/hostd/hooks/manage_audiobook_nas.py")
        if cand.is_file():
            return cand
        return Path(__file__).resolve().parent.parent / "hooks" / "manage_audiobook_nas.py"

    def get_nas_mount_status(self) -> dict[str, Any]:
        if self.is_simulator:
            has_files = self.nas_root.is_dir() and any(self.nas_root.iterdir())
            return {
                "ok": True,
                "mounted": bool(self._sim_nas_mounted or has_files),
                "source": "//nas.local/movies" if self._sim_nas_mounted else "",
                "target": str(self.nas_root),
                "fstype": "cifs" if self._sim_nas_mounted else "",
            }
        target = str(self.nas_root)
        try:
            for ln in Path("/proc/mounts").read_text(encoding="utf-8", errors="replace").splitlines():
                parts = ln.split()
                if len(parts) >= 3 and parts[1].replace("\\040", " ") == target:
                    return {
                        "ok": True,
                        "mounted": True,
                        "source": parts[0].replace("\\040", " "),
                        "target": target,
                        "fstype": parts[2],
                    }
        except OSError:
            pass
        return {"ok": True, "mounted": False, "source": "", "target": target, "fstype": ""}

    def mount_nas_share(self, cfg: dict[str, Any]) -> dict[str, Any]:
        if self.is_simulator:
            self._sim_nas_mounted = True
            self.start_background_scan(force=True, reason="nas_mount")
            return self.get_nas_mount_status()
        hook = self._nas_hook_path()
        payload = {
            "target": "movies",
            "protocol": str(cfg.get("protocol") or "smb").strip().lower(),
            "host": str(cfg.get("host") or "").strip(),
            "share": str(cfg.get("share") or "").strip(),
            "subdir": str(cfg.get("subdir") or "").strip(),
            "auth_mode": str(cfg.get("auth_mode") or "").strip().lower(),
            "username": str(cfg.get("username") or "").strip(),
            "password": str(cfg.get("password") or ""),
            "domain": str(cfg.get("domain") or "").strip(),
            "smb_version": str(cfg.get("smb_version") or "auto").strip(),
            "uid": os.getuid(),
            "gid": os.getgid(),
        }
        try:
            res = subprocess.run(
                ["sudo", "-n", "/usr/bin/python3", str(hook), "mount"],
                input=json.dumps(payload, ensure_ascii=False),
                capture_output=True,
                text=True,
                timeout=35.0,
                check=False,
            )
            parsed = json.loads(res.stdout.strip() or "{}")
            if parsed.get("ok"):
                self.start_background_scan(force=True, reason="nas_mount")
                return parsed
            return {"ok": False, "error": str(parsed.get("error") or "Kunne ikke montere film-NAS.")}
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            return {"ok": False, "error": f"Montering av film-NAS feilet: {exc}"}

    def unmount_nas_share(self) -> dict[str, Any]:
        if self.is_simulator:
            self._sim_nas_mounted = False
            self.start_background_scan(force=True, reason="nas_unmount")
            return self.get_nas_mount_status()
        hook = self._nas_hook_path()
        try:
            res = subprocess.run(
                ["sudo", "-n", "/usr/bin/python3", str(hook), "unmount", "--target", "movies"],
                capture_output=True,
                text=True,
                timeout=12.0,
                check=False,
            )
            parsed = json.loads(res.stdout.strip() or "{}")
            self.start_background_scan(force=True, reason="nas_unmount")
            return parsed if isinstance(parsed, dict) else {"ok": True, "mounted": False}
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            return {"ok": False, "error": f"Frakobling feilet: {exc}"}

    # -------------------------------------------------------------------------
    # Katalogskanning, ffprobe-analyse og plakat-uthenting
    # -------------------------------------------------------------------------
    def _discover_usb_roots(self) -> list[Path]:
        if self.is_simulator:
            return []
        roots: list[Path] = []
        for base in (Path("/media"), Path("/mnt")):
            if not base.is_dir():
                continue
            try:
                for child in sorted(base.iterdir()):
                    if not child.is_dir() or child.name.startswith("."):
                        continue
                    # /media/pi/<USB_LABEL> eller direkte /mnt/<USB_LABEL>
                    if base.name == "media":
                        has_direct_media = any(
                            p.suffix.lower() in MOVIE_EXTS for p in child.iterdir() if p.is_file()
                        )
                        if has_direct_media:
                            roots.append(child)
                        else:
                            for sub in sorted(child.iterdir()):
                                if sub.is_dir() and not sub.name.startswith("."):
                                    roots.append(sub)
                    else:
                        roots.append(child)
            except OSError:
                continue
        return roots

    def get_allowed_roots(self) -> list[tuple[str, Path]]:
        out: list[tuple[str, Path]] = [
            ("local", self.local_root),
            ("nas", self.nas_root),
        ]
        for idx, extra in enumerate(self.extra_roots):
            if extra.is_dir():
                out.append((f"extra_{idx}", extra))
        for idx, usb_p in enumerate(self._discover_usb_roots()):
            out.append((f"usb_{idx}", usb_p))
        return out

    def is_safe_media_path(self, candidate: Path) -> bool:
        try:
            resolved = candidate.resolve(strict=True)
        except OSError:
            return False
        for _, root in self.get_allowed_roots():
            try:
                if resolved.is_relative_to(root.resolve()):
                    return True
            except OSError:
                continue
        return False

    def _load_index_cache(self) -> None:
        if not self.index_cache_path.is_file():
            return
        try:
            raw = json.loads(self.index_cache_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                self._probe_cache = dict(raw.get("probes") or {})
                items = raw.get("movies") or []
                if isinstance(items, list):
                    self._apply_scanned_movies(items, last_scan_ts=float(raw.get("scanned_at") or 0.0))
        except (OSError, ValueError):
            pass

    def _save_index_cache(self) -> None:
        with self._lock:
            payload = {
                "scanned_at": self._last_scan_ts,
                "probes": self._probe_cache,
                "movies": self._catalog_list,
            }
        try:
            tmp = self.index_cache_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self.index_cache_path)
        except OSError:
            pass

    def start_background_scan(self, *, force: bool = False, reason: str = "manual") -> bool:
        if self._scanning:
            return False
        if not force and (time.time() - self._last_scan_ts) < 8.0 and self._catalog_list:
            return False
        t = threading.Thread(
            target=self.scan_now,
            kwargs={"reason": reason},
            name=f"movie-scan-{reason}",
            daemon=True,
        )
        t.start()
        return True

    def scan_now(self, *, reason: str = "manual") -> list[dict[str, Any]]:
        if not self._scan_lock.acquire(blocking=False):
            with self._lock:
                return list(self._catalog_list)
        self._scanning = True
        try:
            discovered: list[tuple[str, Path, Path]] = []
            seen_resolved: set[str] = set()

            for source_kind, root_dir in self.get_allowed_roots():
                if not root_dir.is_dir():
                    continue
                try:
                    resolved_root = root_dir.resolve()
                except OSError:
                    continue
                self._walk_movie_tree(source_kind, resolved_root, resolved_root, discovered, seen_resolved)

            movies: list[dict[str, Any]] = []
            missing_posters: list[dict[str, Any]] = []

            for source_kind, root_dir, media_path in discovered:
                entry = self._build_movie_entry(source_kind, root_dir, media_path)
                if entry is not None:
                    movies.append(entry)
                    if not entry.get("has_poster"):
                        missing_posters.append(entry)

            movies.sort(
                key=lambda m: (
                    str(m.get("series_title") or m.get("title") or "").lower(),
                    int(m.get("season_num") or 0),
                    int(m.get("episode_num") or 0),
                    int(m.get("year") or 0),
                )
            )
            now_ts = time.time()
            self._apply_scanned_movies(movies, last_scan_ts=now_ts)
            self._save_index_cache()

            if missing_posters:
                threading.Thread(
                    target=self._generate_posters_worker,
                    args=(missing_posters[:80],),
                    name="movie-posters",
                    daemon=True,
                ).start()

            return movies
        finally:
            self._scanning = False
            self._scan_lock.release()

    def _walk_movie_tree(
        self,
        source_kind: str,
        root_dir: Path,
        cur_dir: Path,
        out: list[tuple[str, Path, Path]],
        seen: set[str],
        depth: int = 0,
    ) -> None:
        if depth > 7:
            return
        try:
            entries = sorted(cur_dir.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            return

        # Sjekk om cur_dir selv er en DVD-mappe (inneholder VIDEO_TS.IFO eller VIDEO_TS/VIDEO_TS.IFO)
        if (cur_dir / "VIDEO_TS.IFO").is_file() or (cur_dir / "video_ts.ifo").is_file():
            r_str = str(cur_dir)
            if r_str not in seen:
                seen.add(r_str)
                out.append((source_kind, root_dir, cur_dir))
            return
        vts_sub = cur_dir / "VIDEO_TS"
        if vts_sub.is_dir() and ((vts_sub / "VIDEO_TS.IFO").is_file() or (vts_sub / "video_ts.ifo").is_file()):
            r_str = str(cur_dir)
            if r_str not in seen:
                seen.add(r_str)
                out.append((source_kind, root_dir, cur_dir))
            return

        # Finn videofiler i mappen (ignorer løse VTS_01_1.VOB hvis VIDEO_TS.IFO fantes, og hopp over "sample"-klipp hvis hovedfilm finnes)
        local_videos: list[Path] = []
        for item in entries:
            name_low = item.name.lower()
            if item.name.startswith(".") or name_low in _IGNORED_DIRS:
                continue
            try:
                resolved_item = item.resolve(strict=True)
                if not resolved_item.is_relative_to(root_dir):
                    continue
            except OSError:
                continue

            if resolved_item.is_dir():
                if name_low in {"subs", "subtitles", "undertekster", "sample", "extras", "featurettes"}:
                    continue
                self._walk_movie_tree(source_kind, root_dir, resolved_item, out, seen, depth + 1)
            elif resolved_item.is_file() and resolved_item.suffix.lower() in MOVIE_EXTS:
                if _VTS_CHUNK_RE.match(name_low) and name_low.endswith("_0.vob"):
                    continue
                local_videos.append(resolved_item)

        has_large_main = any((p.stat().st_size > 150 * 1024 * 1024) for p in local_videos if p.exists())
        for vp in local_videos:
            stem_low = vp.stem.lower()
            try:
                sz = vp.stat().st_size
            except OSError:
                continue
            if has_large_main and sz < 90 * 1024 * 1024 and ("sample" in stem_low or stem_low == "rarbg"):
                continue
            r_str = str(vp)
            if r_str not in seen:
                seen.add(r_str)
                out.append((source_kind, root_dir, vp))

    def _build_movie_entry(self, source_kind: str, root_dir: Path, media_path: Path) -> dict[str, Any] | None:
        try:
            st = media_path.stat()
        except OSError:
            return None
        rel_str = str(media_path.relative_to(root_dir))
        kind_prefix = "nas" if source_kind == "nas" else ("usb" if source_kind.startswith("usb") else "local")
        uid_hash = hashlib.sha256(f"{kind_prefix}::{rel_str}".encode("utf-8")).hexdigest()[:20]
        uid = f"mov_{uid_hash}"

        parsed = parse_movie_filename(media_path, root_dir)
        probe = self._probe_media_cached(media_path, st.st_size, st.st_mtime_ns)
        ext_subs = self._discover_external_subtitles(media_path)
        all_subs = [*ext_subs, *(probe.get("embedded_subtitles") or [])]

        poster_file = self.posters_dir / f"{uid}.jpg"
        if not poster_file.is_file():
            self._copy_local_poster_if_present(media_path, poster_file)

        v_codec = str(probe.get("video_codec") or "").lower()
        a_tracks = list(probe.get("audio_tracks") or [])
        first_acodec = str(a_tracks[0].get("codec") or "").lower() if a_tracks else ""
        pix_fmt = str(probe.get("pix_fmt") or "").lower()
        ext_low = "" if media_path.is_dir() else media_path.suffix.lower()
        browser_direct_ok = bool(
            not media_path.is_dir()
            and ext_low in {".mp4", ".m4v"}
            and v_codec == "h264"
            and pix_fmt in {"yuv420p", "yuvj420p", ""}
            and (not first_acodec or first_acodec in {"aac", "mp3"})
        )

        height = int(probe.get("height") or 0)
        q_badge = parsed["quality_badge"]
        if not q_badge and height:
            if height >= 2000:
                q_badge = "4K"
            elif height >= 1000:
                q_badge = "1080p"
            elif height >= 680:
                q_badge = "720p"
            elif height > 0:
                q_badge = f"{height}p"

        return {
            "uid": uid,
            "source_kind": kind_prefix,
            "path": str(media_path),
            "rel_path": rel_str,
            "is_dvd_folder": media_path.is_dir(),
            "size_bytes": int(st.st_size),
            "mtime": int(st.st_mtime),
            "title": parsed["title"],
            "clean_name": parsed["clean_name"],
            "year": parsed["year"],
            "is_series": parsed["is_series"],
            "series_key": parsed["series_key"],
            "series_title": parsed["series_title"],
            "season_num": parsed["season_num"],
            "episode_num": parsed["episode_num"],
            "episode_title": parsed["episode_title"],
            "format_badge": parsed["format_badge"],
            "quality_badge": q_badge,
            "duration_sec": int(probe.get("duration_sec") or 0),
            "video_codec": v_codec,
            "pix_fmt": pix_fmt,
            "width": int(probe.get("width") or 0),
            "height": height,
            "audio_tracks": a_tracks,
            "subtitle_tracks": all_subs,
            "chapters": list(probe.get("chapters") or []),
            "browser_direct_ok": browser_direct_ok,
            "has_poster": poster_file.is_file(),
        }

    def _probe_media_cached(self, media_path: Path, size: int, mtime_ns: int) -> dict[str, Any]:
        cache_key = str(media_path)
        sig = f"{size}:{mtime_ns}"
        with self._lock:
            cached = self._probe_cache.get(cache_key)
            if isinstance(cached, dict) and cached.get("sig") == sig:
                return cached

        result = self._run_ffprobe(media_path)
        result["sig"] = sig
        with self._lock:
            self._probe_cache[cache_key] = result
        return result

    def _run_ffprobe(self, media_path: Path) -> dict[str, Any]:
        ffprobe_bin = shutil.which("ffprobe")
        if not ffprobe_bin:
            return {
                "duration_sec": 0,
                "video_codec": "",
                "pix_fmt": "",
                "width": 0,
                "height": 0,
                "audio_tracks": [],
                "embedded_subtitles": [],
                "chapters": [],
            }

        cmd = [
            ffprobe_bin,
            "-v",
            "quiet",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            "-show_chapters",
        ]
        if media_path.is_dir():
            cmd.extend(["-f", "dvdvideo", str(media_path)])
        else:
            cmd.append(str(media_path))

        try:
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=12.0, check=False)
            data = json.loads(res.stdout or "{}") if res.returncode == 0 else {}
        except (OSError, subprocess.SubprocessError, ValueError):
            data = {}

        fmt = data.get("format") or {}
        try:
            duration_sec = max(0, int(round(float(fmt.get("duration") or 0.0))))
        except (TypeError, ValueError):
            duration_sec = 0

        v_codec = ""
        pix_fmt = ""
        width = 0
        height = 0
        audio_tracks: list[dict[str, Any]] = []
        embedded_subs: list[dict[str, Any]] = []

        a_pos = 0
        s_pos = 0
        for stream in data.get("streams") or []:
            if not isinstance(stream, dict):
                continue
            stype = str(stream.get("codec_type") or "").lower()
            cname = str(stream.get("codec_name") or "").lower()
            tags = stream.get("tags") if isinstance(stream.get("tags"), dict) else {}
            raw_lang = str(tags.get("language") or tags.get("LANGUAGE") or "").strip()
            raw_title = str(tags.get("title") or tags.get("TITLE") or "").strip()

            if stype == "video" and not v_codec and cname not in {"mjpeg", "png", "webp"}:
                v_codec = cname
                pix_fmt = str(stream.get("pix_fmt") or "").lower()
                width = int(stream.get("width") or 0)
                height = int(stream.get("height") or 0)
                if not duration_sec and stream.get("duration"):
                    try:
                        duration_sec = max(0, int(round(float(stream["duration"]))))
                    except (TypeError, ValueError):
                        pass
            elif stype == "audio":
                ch = int(stream.get("channels") or 2)
                ch_label = "5.1" if ch == 6 else ("7.1" if ch >= 8 else ("Mono" if ch == 1 else "Stereo"))
                lang_h = _human_lang(raw_lang) or f"Lydspor {a_pos + 1}"
                label_parts = [lang_h]
                if raw_title and raw_title.lower() != lang_h.lower():
                    label_parts.append(raw_title[:36])
                label_parts.append(f"({cname.upper()} {ch_label})")
                audio_tracks.append(
                    {
                        "idx": a_pos,
                        "mpv_aid": a_pos + 1,
                        "ff_stream_index": int(stream.get("index") or 0),
                        "codec": cname,
                        "channels": ch,
                        "lang": raw_lang.lower() or "und",
                        "label": " ".join(label_parts),
                    }
                )
                a_pos += 1
            elif stype == "subtitle":
                is_bmp = cname in BITMAP_SUB_CODECS
                is_txt = cname in TEXT_SUB_CODECS
                if is_bmp or is_txt:
                    lang_h = _human_lang(raw_lang) or f"Undertekst {s_pos + 1}"
                    suffix = " (DVD/bilde)" if is_bmp else ""
                    if raw_title and raw_title.lower() != lang_h.lower():
                        disp = f"{lang_h} · {raw_title[:32]}{suffix}"
                    else:
                        disp = f"{lang_h}{suffix}"
                    key_prefix = "bmp" if is_bmp else "emb"
                    embedded_subs.append(
                        {
                            "key": f"{key_prefix}_{s_pos}",
                            "kind": "embedded_bitmap" if is_bmp else "embedded_text",
                            "ff_sub_pos": s_pos,
                            "ff_stream_index": int(stream.get("index") or 0),
                            "mpv_sid": s_pos + 1,
                            "codec": cname,
                            "lang": raw_lang.lower() or "und",
                            "label": disp,
                            "is_bitmap": is_bmp,
                        }
                    )
                s_pos += 1

        chapters: list[dict[str, Any]] = []
        for idx, ch in enumerate((data.get("chapters") or [])[:99]):
            if not isinstance(ch, dict):
                continue
            try:
                c_start = max(0, int(round(float(ch.get("start_time") or 0.0))))
                c_end = max(c_start, int(round(float(ch.get("end_time") or c_start))))
            except (TypeError, ValueError):
                continue
            ctags = ch.get("tags") if isinstance(ch.get("tags"), dict) else {}
            ctitle = str(ctags.get("title") or f"Kapittel {idx + 1}").strip()[:80]
            chapters.append({"index": idx, "title": ctitle, "start_sec": c_start, "end_sec": c_end})

        return {
            "duration_sec": duration_sec,
            "video_codec": v_codec,
            "pix_fmt": pix_fmt,
            "width": width,
            "height": height,
            "audio_tracks": audio_tracks,
            "embedded_subtitles": embedded_subs,
            "chapters": chapters,
        }

    def _discover_external_subtitles(self, media_path: Path) -> list[dict[str, Any]]:
        if media_path.is_dir():
            return []
        parent = media_path.parent
        stem = media_path.stem
        stem_low = stem.lower()
        candidates: list[Path] = []
        search_dirs = [parent]
        for sub_d in ("Subs", "subs", "Subtitles", "subtitles", "Undertekster"):
            sd = parent / sub_d
            if sd.is_dir():
                search_dirs.append(sd)

        for sdir in search_dirs:
            try:
                for f in sorted(sdir.iterdir(), key=lambda p: p.name.lower()):
                    if not f.is_file() or f.suffix.lower() not in SUBTITLE_EXTS:
                        continue
                    if not self.is_safe_media_path(f):
                        continue
                    f_stem_low = f.stem.lower()
                    if f_stem_low == stem_low or f_stem_low.startswith(stem_low + ".") or f_stem_low.startswith(stem_low + "_"):
                        candidates.append(f)
            except OSError:
                continue

        out: list[dict[str, Any]] = []
        for idx, sub_p in enumerate(candidates[:16]):
            rem = sub_p.stem[len(stem) :].strip("._- ")
            lang_h = _human_lang(rem) if rem else ""
            label = f"{lang_h or 'Ekstern'} ({sub_p.suffix.lower()})"
            if rem and not lang_h:
                label = f"{rem[:24]} ({sub_p.suffix.lower()})"
            out.append(
                {
                    "key": f"ext_{idx}",
                    "kind": "external",
                    "path": str(sub_p),
                    "codec": sub_p.suffix.lower().lstrip("."),
                    "lang": rem.lower()[:8] or "und",
                    "label": label,
                    "is_bitmap": False,
                }
            )
        return out

    def _copy_local_poster_if_present(self, media_path: Path, dest_jpg: Path) -> bool:
        search_dir = media_path if media_path.is_dir() else media_path.parent
        candidates: list[Path] = []
        if not media_path.is_dir():
            for ext in (".jpg", ".jpeg", ".png", ".webp"):
                candidates.append(search_dir / f"{media_path.stem}{ext}")
                candidates.append(search_dir / f"{media_path.stem}-poster{ext}")
        # Kun bruk folder.jpg / poster.jpg når mappen ikke er selve topp-roten
        if search_dir not in {self.local_root, self.nas_root, *self.extra_roots}:
            for fn in POSTER_FILENAMES:
                candidates.append(search_dir / fn)

        for cand in candidates:
            if cand.is_file() and self.is_safe_media_path(cand):
                try:
                    shutil.copyfile(cand, dest_jpg)
                    return True
                except OSError:
                    continue
        return False

    def _generate_posters_worker(self, entries: list[dict[str, Any]]) -> None:
        ffmpeg_bin = shutil.which("ffmpeg")
        online_ok = bool(self.get_config().get("online_posters_enabled"))
        updated_any = False

        for entry in entries:
            if self._stop_ev.is_set():
                break
            uid = str(entry.get("uid") or "")
            poster_file = self.posters_dir / f"{uid}.jpg"
            if poster_file.is_file():
                continue

            # 1. Valgfritt HTTPS-plakatoppslag for spillefilmer (kun offentlig IP, kort tidsavbrudd)
            if online_ok and not entry.get("is_series") and self._fetch_online_poster(entry, poster_file):
                self._mark_poster_ready(uid)
                updated_any = True
                continue

            # 2. Automatisk bildeutsnitt fra selve videofilen med FFmpeg (~15 % inn i filmen)
            if ffmpeg_bin and not entry.get("is_dvd_folder"):
                dur = int(entry.get("duration_sec") or 0)
                seek_t = min(max(2, int(dur * 0.15)), 180) if dur > 12 else 0
                src = str(entry.get("path") or "")
                tmp_jpg = poster_file.with_suffix(".tmp.jpg")
                cmd = [
                    ffmpeg_bin,
                    "-nostdin",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                ]
                if seek_t > 0:
                    cmd.extend(["-ss", str(seek_t)])
                cmd.extend(
                    [
                        "-i",
                        src,
                        "-frames:v",
                        "1",
                        "-vf",
                        "scale='min(480,iw)':-2",
                        "-q:v",
                        "4",
                        "-y",
                        str(tmp_jpg),
                    ]
                )
                try:
                    subprocess.run(cmd, capture_output=True, timeout=10.0, check=False)
                    if tmp_jpg.is_file() and tmp_jpg.stat().st_size > 400:
                        tmp_jpg.replace(poster_file)
                        self._mark_poster_ready(uid)
                        updated_any = True
                    else:
                        tmp_jpg.unlink(missing_ok=True)
                except (OSError, subprocess.SubprocessError):
                    tmp_jpg.unlink(missing_ok=True)

        if updated_any:
            self._save_index_cache()

    def _fetch_online_poster(self, entry: dict[str, Any], dest_jpg: Path) -> bool:
        title = str(entry.get("clean_name") or "").strip()
        if len(title) < 2:
            return False
        year = entry.get("year")
        term = f"{title} {year}" if year else title
        q = urllib.parse.urlencode({"term": term, "media": "movie", "limit": "3"})
        api_url = f"https://itunes.apple.com/search?{q}"
        if not _is_public_https_url(api_url):
            return False
        try:
            req = urllib.request.Request(api_url, headers={"User-Agent": "Midio-Cinema/2.1"})
            with urllib.request.urlopen(req, timeout=2.5) as resp:
                data = json.loads(resp.read(65536).decode("utf-8", errors="replace"))
            results = data.get("results") or []
            if not results:
                return False
            art_url = str(results[0].get("artworkUrl100") or "").strip()
            if not art_url:
                return False
            hi_url = re.sub(r"/\d+x\d+bb\.", "/600x900bb.", art_url)
            if not _is_public_https_url(hi_url):
                return False
            art_req = urllib.request.Request(hi_url, headers={"User-Agent": "Midio-Cinema/2.1"})
            with urllib.request.urlopen(art_req, timeout=3.0) as aresp:
                img_bytes = aresp.read(1_500_000)
            if len(img_bytes) > 1500 and img_bytes[:3] in {b"\xff\xd8\xff", b"\x89PN"}:
                tmp = dest_jpg.with_suffix(".dl.tmp")
                tmp.write_bytes(img_bytes)
                tmp.replace(dest_jpg)
                return True
        except Exception:
            return False
        return False

    def _mark_poster_ready(self, uid: str) -> None:
        with self._lock:
            mov = self._movies_by_uid.get(uid)
            if mov:
                mov["has_poster"] = True

    def _apply_scanned_movies(self, movies: list[dict[str, Any]], *, last_scan_ts: float) -> None:
        by_uid: dict[str, dict[str, Any]] = {}
        series_groups: dict[str, dict[str, Any]] = {}

        for m in movies:
            uid = str(m.get("uid") or "")
            if not uid:
                continue
            by_uid[uid] = m
            if m.get("is_series") and m.get("series_key"):
                skey = str(m["series_key"])
                grp = series_groups.setdefault(
                    skey,
                    {
                        "series_key": skey,
                        "title": str(m.get("series_title") or m.get("clean_name") or "Serie"),
                        "year": m.get("year"),
                        "poster_uid": uid,
                        "episodes": [],
                    },
                )
                if m.get("has_poster") and not by_uid.get(grp["poster_uid"], {}).get("has_poster"):
                    grp["poster_uid"] = uid
                grp["episodes"].append(
                    {
                        "uid": uid,
                        "title": m.get("title"),
                        "episode_title": m.get("episode_title"),
                        "season_num": m.get("season_num"),
                        "episode_num": m.get("episode_num"),
                        "duration_sec": m.get("duration_sec"),
                        "format_badge": m.get("format_badge"),
                        "quality_badge": m.get("quality_badge"),
                    }
                )

        series_list = sorted(series_groups.values(), key=lambda g: str(g["title"]).lower())
        with self._lock:
            self._movies_by_uid = by_uid
            self._catalog_list = movies
            self._series_list = series_list
            if last_scan_ts > 0:
                self._last_scan_ts = last_scan_ts

    def get_movie(self, movie_uid: str) -> dict[str, Any] | None:
        with self._lock:
            m = self._movies_by_uid.get((movie_uid or "").strip())
            return dict(m) if m else None

    def get_poster_path(self, movie_uid: str) -> Path | None:
        uid = (movie_uid or "").strip()
        if not _MOVIE_UID_SAFE_RE.match(uid):
            return None
        p = (self.posters_dir / f"{uid}.jpg").resolve()
        try:
            if p.is_file() and p.is_relative_to(self.posters_dir.resolve()):
                return p
        except OSError:
            pass
        return None

    def get_catalog_snapshot(self, *, profile_slug: str = "felles") -> dict[str, Any]:
        if not self._catalog_list and self._last_scan_ts == 0.0 and not self._scanning:
            self.scan_now(reason="initial")
        prof_prog = self.get_profile_progress(profile_slug)
        with self._lock:
            public_movies: list[dict[str, Any]] = []
            continue_watching: list[dict[str, Any]] = []
            for m in self._catalog_list:
                uid = m["uid"]
                prog = prof_prog.get(uid)
                item = {
                    k: v
                    for k, v in m.items()
                    if k != "path"
                }
                # Fjern interne filstier på eksterne undertekster i API-svaret
                item["subtitle_tracks"] = [
                    {sk: sv for sk, sv in s.items() if sk != "path"}
                    for s in (m.get("subtitle_tracks") or [])
                ]
                item["progress"] = prog or None
                public_movies.append(item)
                if prog and not prog.get("completed") and int(prog.get("position_sec") or 0) >= 15:
                    continue_watching.append({**item, "_updated_at": int(prog.get("updated_at") or 0)})

            continue_watching.sort(key=lambda x: int(x.get("_updated_at") or 0), reverse=True)
            for cw in continue_watching:
                cw.pop("_updated_at", None)

            return {
                "ok": True,
                "scanning": self._scanning,
                "last_scan_ts": int(self._last_scan_ts),
                "movies": public_movies,
                "series": list(self._series_list),
                "continue_watching": continue_watching[:20],
                "dvd": self.get_dvd_status(),
                "dvd_rip": self.get_dvd_rip_status(),
                "nas_mount": self.get_nas_mount_status(),
                "config": dict(self._cfg),
            }

    # -------------------------------------------------------------------------
    # WebVTT Undertekst-uthenting (med tidsforskyvning for transkodede strømmer)
    # -------------------------------------------------------------------------
    def extract_subtitle_vtt(self, movie_uid: str, sub_key: str, start_sec: float = 0.0) -> str | None:
        mov = self.get_movie(movie_uid)
        if not mov:
            return None
        target_sub: dict[str, Any] | None = None
        for s in mov.get("subtitle_tracks") or []:
            if str(s.get("key")) == str(sub_key):
                target_sub = s
                break
        if not target_sub or target_sub.get("is_bitmap"):
            return None

        offset = max(0.0, float(start_sec or 0.0))
        if target_sub.get("kind") == "external":
            sub_path = Path(str(target_sub.get("path") or ""))
            if not sub_path.is_file() or not self.is_safe_media_path(sub_path):
                return None
            try:
                raw_bytes = sub_path.read_bytes()[:4_000_000]
            except OSError:
                return None
            txt = _decode_subtitle_bytes(raw_bytes)
            if sub_path.suffix.lower() in {".ass", ".ssa"}:
                return convert_ass_to_webvtt(txt, start_offset_sec=offset)
            return convert_srt_or_vtt_to_webvtt(txt, start_offset_sec=offset)

        # Innebygd tekst-undertekst i MKV / MP4 / MOV via FFmpeg -> WebVTT
        ffmpeg_bin = shutil.which("ffmpeg")
        src_path = Path(str(mov.get("path") or ""))
        if not ffmpeg_bin or not self.is_safe_media_path(src_path):
            return None
        stream_idx = int(target_sub.get("ff_stream_index") or 0)
        cmd = [ffmpeg_bin, "-nostdin", "-hide_banner", "-loglevel", "error", "-fflags", "+genpts"]
        if offset > 0.05:
            cmd.extend(["-ss", f"{offset:.2f}"])
        cmd.extend(["-i", str(src_path), "-map", f"0:{stream_idx}", "-f", "webvtt", "pipe:1"])
        try:
            res = subprocess.run(cmd, capture_output=True, timeout=20.0, check=False)
            if res.returncode == 0 and res.stdout:
                vtt_txt = _decode_subtitle_bytes(res.stdout)
                if "WEBVTT" in vtt_txt:
                    return vtt_txt
        except (OSError, subprocess.SubprocessError):
            pass
        return None

    # -------------------------------------------------------------------------
    # Fysisk USB DVD-ROM (/dev/sr0) & 1-klikks DVD -> .mkv Ripper
    # -------------------------------------------------------------------------
    def _notify_state_changed(self) -> None:
        if self._on_state_change_cb is not None:
            try:
                self._on_state_change_cb()
            except Exception:
                pass

    def is_dvd_drive_busy(self) -> bool:
        with self._dvd_lock:
            return bool(self._dvd_playing_tv or self._dvd_active_streams > 0 or self._rip_state.get("active"))

    def is_optical_dvd_active(self) -> bool:
        """Sann når en DVD-plate leses, står klar i skuffen, spilles av eller rippes (hindrer at UsbCd spinner opp platen)."""
        with self._dvd_lock:
            return bool(
                self._dvd_playing_tv
                or self._dvd_active_streams > 0
                or self._rip_state.get("active")
                or self._dvd_probing
                or self._dvd_disc is not None
            )

    def set_dvd_tv_playing(self, active: bool) -> None:
        with self._dvd_lock:
            changed = self._dvd_playing_tv != bool(active)
            self._dvd_playing_tv = bool(active)
        if changed:
            self._notify_state_changed()

    def get_dvd_status(self) -> dict[str, Any]:
        with self._dvd_lock:
            return {
                "drive_present": self._dvd_drive_present,
                "device": self.dvd_device,
                "probing": self._dvd_probing,
                "disc_present": self._dvd_disc is not None,
                "disc": dict(self._dvd_disc) if self._dvd_disc else None,
                "playing_tv": self._dvd_playing_tv,
                "streaming_browser": self._dvd_active_streams > 0,
                "libdvdcss_ready": self._has_libdvdcss(),
            }

    def get_dvd_rip_status(self) -> dict[str, Any]:
        with self._dvd_lock:
            return dict(self._rip_state)

    @staticmethod
    def _has_libdvdcss() -> bool:
        for d in ("/usr/lib/aarch64-linux-gnu", "/usr/lib/arm-linux-gnueabihf", "/usr/lib/x86_64-linux-gnu", "/usr/lib"):
            if (Path(d) / "libdvdcss.so.2").is_file():
                return True
        return False

    def _dvd_poll_loop(self) -> None:
        last_sig = ""
        while not self._stop_ev.wait(1.8):
            if self.is_dvd_drive_busy():
                continue
            if self._is_cd_busy_cb and self._is_cd_busy_cb():
                continue

            dev_path = Path(self.dvd_device)
            if not dev_path.exists():
                changed = False
                with self._dvd_lock:
                    if self._dvd_drive_present or self._dvd_disc is not None or self._dvd_probing:
                        changed = True
                    self._dvd_drive_present = False
                    self._dvd_probing = False
                    self._dvd_disc = None
                last_sig = ""
                if changed:
                    self._notify_state_changed()
                continue

            drive_st, disc_st = self._query_optical_ioctl(dev_path)
            drv_changed = False
            with self._dvd_lock:
                if not self._dvd_drive_present:
                    self._dvd_drive_present = True
                    drv_changed = True

            if drive_st != _CDS_DISC_OK:
                cleared = False
                with self._dvd_lock:
                    if self._dvd_disc is not None or self._dvd_probing:
                        cleared = True
                    self._dvd_probing = False
                    self._dvd_disc = None
                last_sig = ""
                if drv_changed or cleared:
                    self._notify_state_changed()
                continue

            # Lyd-CD og Mixed-CD eies 100 % av UsbCdController
            if disc_st in {_CDS_AUDIO, _CDS_MIXED}:
                cleared = False
                with self._dvd_lock:
                    if self._dvd_disc is not None or self._dvd_probing:
                        cleared = True
                    self._dvd_probing = False
                    self._dvd_disc = None
                last_sig = "audio_cd"
                if drv_changed or cleared:
                    self._notify_state_changed()
                continue

            vol_label = self._read_iso_volume_label(dev_path)
            cur_sig = f"data:{disc_st}:{vol_label}"
            if cur_sig == last_sig and self._dvd_disc is not None:
                if drv_changed:
                    self._notify_state_changed()
                continue

            with self._dvd_lock:
                self._dvd_probing = True
            self._notify_state_changed()

            probed = self.probe_dvd_source(dev_path, fallback_label=vol_label)
            last_sig = cur_sig
            with self._dvd_lock:
                self._dvd_probing = False
                self._dvd_disc = probed
            self._notify_state_changed()

    @staticmethod
    def _query_optical_ioctl(dev_path: Path) -> tuple[int, int]:
        fd = -1
        try:
            fd = os.open(str(dev_path), os.O_RDONLY | os.O_NONBLOCK)
            drive_st = fcntl.ioctl(fd, _CDROM_DRIVE_STATUS, 0)
            if drive_st != _CDS_DISC_OK:
                return drive_st, 0
            disc_st = fcntl.ioctl(fd, _CDROM_DISC_STATUS, 0)
            return drive_st, disc_st
        except OSError:
            return 0, 0
        finally:
            if fd >= 0:
                try:
                    os.close(fd)
                except OSError:
                    pass

    @staticmethod
    def _read_iso_volume_label(dev_path: Path) -> str:
        """Leser ISO-9660/UDF Primary Volume Descriptor-navn ved byte 32808 uten eksterne prosesser."""
        try:
            with open(dev_path, "rb") as fh:
                fh.seek(32768)
                pvd = fh.read(128)
            if len(pvd) >= 72 and pvd[1:6] in {b"CD001", b"BEA01", b"NSR02", b"NSR03"}:
                raw_label = pvd[40:72].decode("latin-1", errors="ignore").strip()
                if raw_label:
                    return raw_label
        except OSError:
            pass
        return ""

    @classmethod
    def parse_lsdvd_output(cls, stdout_text: str, fallback_label: str = "") -> dict[str, Any] | None:
        """Parser utdata fra `lsdvd` til strukturert DVD-titteloversikt."""
        titles: list[dict[str, Any]] = []
        longest_num = 1
        disc_label = fallback_label.strip()

        for line in (stdout_text or "").splitlines():
            m_dt = _LSDVD_DISC_TITLE_RE.search(line)
            if m_dt:
                cand = m_dt.group(1).strip()
                if cand and cand.lower() not in {"unknown", "untitled"}:
                    disc_label = cand
                continue
            m_long = _LSDVD_LONGEST_RE.search(line)
            if m_long:
                longest_num = int(m_long.group(1))
                continue
            m_t = _LSDVD_TITLE_RE.search(line)
            if m_t:
                t_num = int(m_t.group(1))
                dur = int(m_t.group(2)) * 3600 + int(m_t.group(3)) * 60 + int(m_t.group(4))
                chaps = int(m_t.group(5))
                auds = int(m_t.group(6))
                subs = int(m_t.group(7))
                if dur >= 20:
                    titles.append(
                        {
                            "title_num": t_num,
                            "duration_sec": dur,
                            "chapters": chaps,
                            "audio_count": auds,
                            "subtitle_count": subs,
                            "label": f"Tittel {t_num} ({dur // 60} min · {chaps} kap.)",
                        }
                    )

        if not titles:
            return None
        if not any(t["title_num"] == longest_num for t in titles):
            longest_num = max(titles, key=lambda t: t["duration_sec"])["title_num"]

        pretty_title = (
            disc_label.replace("_", " ").strip().title()
            if disc_label and disc_label.isupper()
            else (disc_label.replace("_", " ").strip() or "DVD-Film")
        )
        main_t = next((t for t in titles if t["title_num"] == longest_num), titles[0])
        return {
            "raw_label": disc_label or "DVD_VIDEO",
            "title": pretty_title,
            "main_title_num": longest_num,
            "main_duration_sec": main_t["duration_sec"],
            "titles": titles,
        }

    def probe_dvd_source(self, source_path: Path, fallback_label: str = "") -> dict[str, Any] | None:
        lsdvd_bin = shutil.which("lsdvd")
        if lsdvd_bin:
            try:
                res = subprocess.run(
                    [lsdvd_bin, str(source_path)],
                    capture_output=True,
                    text=True,
                    timeout=18.0,
                    check=False,
                )
                parsed = self.parse_lsdvd_output(res.stdout, fallback_label=fallback_label)
                if parsed:
                    self._enrich_dvd_main_tracks(source_path, parsed)
                    return parsed
            except (OSError, subprocess.SubprocessError):
                pass

        # Fallback: ffprobe -f dvdvideo direkte (fungerer med FFmpeg 7.1 dvdvideo-demuxer!)
        ffprobe_bin = shutil.which("ffprobe")
        if not ffprobe_bin:
            return None
        try:
            res = subprocess.run(
                [
                    ffprobe_bin,
                    "-v",
                    "quiet",
                    "-f",
                    "dvdvideo",
                    "-print_format",
                    "json",
                    "-show_format",
                    "-show_streams",
                    "-show_chapters",
                    str(source_path),
                ],
                capture_output=True,
                text=True,
                timeout=20.0,
                check=False,
            )
            if res.returncode != 0 or not res.stdout.strip():
                return None
            data = json.loads(res.stdout)
            dur = max(1, int(round(float((data.get("format") or {}).get("duration") or 0.0))))
            chaps = len(data.get("chapters") or []) or 1
            raw_lbl = fallback_label or (source_path.name if source_path.is_dir() else "DVD_VIDEO")
            pretty = raw_lbl.replace("_", " ").strip().title() if raw_lbl.isupper() else (raw_lbl or "DVD-Film")
            info: dict[str, Any] = {
                "raw_label": raw_lbl,
                "title": pretty,
                "main_title_num": 1,
                "main_duration_sec": dur,
                "titles": [
                    {
                        "title_num": 1,
                        "duration_sec": dur,
                        "chapters": chaps,
                        "audio_count": 1,
                        "subtitle_count": 0,
                        "label": f"Hovedfilm ({max(1, dur // 60)} min · {chaps} kap.)",
                    }
                ],
            }
            self._enrich_dvd_main_tracks(source_path, info, preloaded_ffprobe=data)
            return info
        except (OSError, subprocess.SubprocessError, ValueError):
            return None

    def _enrich_dvd_main_tracks(
        self,
        source_path: Path,
        dvd_info: dict[str, Any],
        preloaded_ffprobe: dict[str, Any] | None = None,
    ) -> None:
        data = preloaded_ffprobe
        if data is None:
            ffprobe_bin = shutil.which("ffprobe")
            if not ffprobe_bin:
                dvd_info["audio_tracks"] = []
                dvd_info["subtitle_tracks"] = []
                return
            try:
                res = subprocess.run(
                    [
                        ffprobe_bin,
                        "-v",
                        "quiet",
                        "-f",
                        "dvdvideo",
                        "-title",
                        str(int(dvd_info.get("main_title_num") or 1)),
                        "-print_format",
                        "json",
                        "-show_streams",
                        str(source_path),
                    ],
                    capture_output=True,
                    text=True,
                    timeout=15.0,
                    check=False,
                )
                data = json.loads(res.stdout or "{}") if res.returncode == 0 else {}
            except (OSError, subprocess.SubprocessError, ValueError):
                data = {}

        auds: list[dict[str, Any]] = []
        subs: list[dict[str, Any]] = []
        a_i = 0
        s_i = 0
        for st in data.get("streams") or []:
            if not isinstance(st, dict):
                continue
            st_type = str(st.get("codec_type") or "").lower()
            cname = str(st.get("codec_name") or "").lower()
            tags = st.get("tags") if isinstance(st.get("tags"), dict) else {}
            lang = str(tags.get("language") or "").strip()
            if st_type == "audio":
                ch = int(st.get("channels") or 2)
                ch_l = "5.1" if ch == 6 else "Stereo"
                auds.append(
                    {
                        "idx": a_i,
                        "mpv_aid": a_i + 1,
                        "codec": cname,
                        "lang": lang.lower() or "und",
                        "label": f"{_human_lang(lang) or f'Lydspor {a_i + 1}'} ({cname.upper()} {ch_l})",
                    }
                )
                a_i += 1
            elif st_type == "subtitle":
                subs.append(
                    {
                        "key": f"bmp_{s_i}",
                        "kind": "embedded_bitmap",
                        "ff_sub_pos": s_i,
                        "mpv_sid": s_i + 1,
                        "codec": cname,
                        "lang": lang.lower() or "und",
                        "label": f"{_human_lang(lang) or f'Undertekst {s_i + 1}'} (DVD)",
                        "is_bitmap": True,
                    }
                )
                s_i += 1
        dvd_info["audio_tracks"] = auds
        dvd_info["subtitle_tracks"] = subs

    def eject_dvd(self) -> dict[str, Any]:
        if self.is_dvd_drive_busy():
            return {"ok": False, "error": "Stopp DVD-avspilling eller ripping før platen løses ut."}
        if self.is_simulator:
            with self._dvd_lock:
                self._dvd_probing = False
                self._dvd_disc = None
            self._notify_state_changed()
            return {"ok": True}
        eject_bin = shutil.which("eject")
        if eject_bin:
            res = subprocess.run([eject_bin, self.dvd_device], capture_output=True, text=True, timeout=8.0, check=False)
            if res.returncode == 0:
                with self._dvd_lock:
                    self._dvd_probing = False
                    self._dvd_disc = None
                self._notify_state_changed()
                return {"ok": True}
        fd = -1
        try:
            fd = os.open(self.dvd_device, os.O_RDONLY | os.O_NONBLOCK)
            fcntl.ioctl(fd, _CDROMEJECT, 0)
            with self._dvd_lock:
                self._dvd_probing = False
                self._dvd_disc = None
            self._notify_state_changed()
            return {"ok": True}
        except OSError as exc:
            return {"ok": False, "error": f"Kunne ikke løse ut DVD-platen: {exc}"}
        finally:
            if fd >= 0:
                try:
                    os.close(fd)
                except OSError:
                    pass

    def start_dvd_rip(
        self,
        *,
        title_num: int | None = None,
        custom_title: str = "",
        source_override: Path | None = None,
        duration_override_sec: int | None = None,
    ) -> dict[str, Any]:
        with self._dvd_lock:
            if self._rip_state.get("active"):
                return {"ok": False, "error": "En DVD-ripping pågår allerede."}
            if self._dvd_playing_tv or self._dvd_active_streams > 0:
                return {"ok": False, "error": "Stopp DVD-avspilling før du starter ripping til .mkv."}
            disc = dict(self._dvd_disc) if self._dvd_disc else None

        src_device = str(source_override) if source_override is not None else self.dvd_device
        if source_override is None and not disc:
            return {"ok": False, "error": "Ingen DVD-film funnet i DVD-spilleren."}

        t_num = max(1, int(title_num or (disc.get("main_title_num") if disc else 1) or 1))
        dur_sec = int(duration_override_sec or 0)
        if not dur_sec and disc:
            for t in disc.get("titles") or []:
                if int(t.get("title_num") or 0) == t_num:
                    dur_sec = int(t.get("duration_sec") or 0)
                    break
            if not dur_sec:
                dur_sec = int(disc.get("main_duration_sec") or 0)

        base_name = (custom_title or (disc.get("title") if disc else "") or f"DVD_Film_{t_num}").strip()
        safe_name = _UNSAFE_FILENAME_RE.sub(" ", base_name).strip(" ._-")[:120] or f"DVD_Film_{t_num}"

        try:
            free_bytes = shutil.disk_usage(self.local_root).free
            if free_bytes < 700 * 1024 * 1024:
                return {"ok": False, "error": "For lite ledig lagringsplass (krever minst 700 MB ledig)."}
        except OSError:
            pass

        dest_path = self.local_root / f"{safe_name}.mkv"
        if dest_path.exists():
            suffix = 2
            while (self.local_root / f"{safe_name} ({suffix}).mkv").exists():
                suffix += 1
            dest_path = self.local_root / f"{safe_name} ({suffix}).mkv"

        self._rip_cancel_ev.clear()
        with self._dvd_lock:
            self._rip_state = {
                "active": True,
                "title_num": t_num,
                "disc_title": safe_name,
                "output_name": dest_path.name,
                "dest_path": str(dest_path),
                "percent": 1,
                "elapsed_sec": 0,
                "duration_sec": dur_sec,
                "error": "",
                "completed_at": 0.0,
            }

        threading.Thread(
            target=self._dvd_rip_worker,
            args=(src_device, t_num, dur_sec, dest_path, source_override is not None and source_override.is_file()),
            name="midio-dvd-rip",
            daemon=True,
        ).start()
        return {"ok": True, "rip": self.get_dvd_rip_status()}

    def cancel_dvd_rip(self) -> dict[str, Any]:
        self._rip_cancel_ev.set()
        with self._dvd_lock:
            proc = self._rip_proc
        if proc is not None:
            try:
                proc.terminate()
            except OSError:
                pass
        return {"ok": True}

    def _dvd_rip_worker(
        self,
        src_device: str,
        title_num: int,
        dur_sec: int,
        dest_path: Path,
        is_plain_file_fixture: bool = False,
    ) -> None:
        ffmpeg_bin = shutil.which("ffmpeg")
        if not ffmpeg_bin:
            with self._dvd_lock:
                self._rip_state["active"] = False
                self._rip_state["error"] = "FFmpeg mangler på systemet."
            return

        part_path = dest_path.with_suffix(".part.mkv")
        part_path.unlink(missing_ok=True)
        started = time.monotonic()

        def _build_cmd(flac_audio_fallback: bool = False) -> list[str]:
            cmd = [
                ffmpeg_bin,
                "-nostdin",
                "-hide_banner",
                "-loglevel",
                "error",
                "-progress",
                "pipe:1",
                "-fflags",
                "+genpts+igndts",
            ]
            if not is_plain_file_fixture:
                cmd.extend(["-f", "dvdvideo", "-title", str(title_num)])
            cmd.extend(["-i", src_device, "-map", "0:v:0", "-map", "0:a?", "-map", "0:s?"])
            if flac_audio_fallback:
                cmd.extend(["-c:v", "copy", "-c:a", "flac", "-c:s", "copy"])
            else:
                cmd.extend(["-c", "copy"])
            cmd.extend(["-avoid_negative_ts", "make_zero", "-f", "matroska", "-y", str(part_path)])
            return cmd

        rc, err_msg = self._run_rip_ffmpeg(_build_cmd(False), dur_sec, started)
        if rc != 0 and not self._rip_cancel_ev.is_set() and ("pcm_dvd" in err_msg.lower() or "codec not currently supported" in err_msg.lower()):
            part_path.unlink(missing_ok=True)
            rc, err_msg = self._run_rip_ffmpeg(_build_cmd(True), dur_sec, started)

        if self._rip_cancel_ev.is_set():
            part_path.unlink(missing_ok=True)
            with self._dvd_lock:
                self._rip_state["active"] = False
                self._rip_state["error"] = "Ripping ble avbrutt."
                self._rip_proc = None
            return

        if rc == 0 and part_path.is_file() and part_path.stat().st_size > 1024:
            part_path.replace(dest_path)
            with self._dvd_lock:
                self._rip_state["active"] = False
                self._rip_state["percent"] = 100
                self._rip_state["completed_at"] = time.time()
                self._rip_proc = None
            self.start_background_scan(force=True, reason="dvd_rip_done")
        else:
            part_path.unlink(missing_ok=True)
            with self._dvd_lock:
                self._rip_state["active"] = False
                self._rip_state["error"] = (err_msg or "DVD-ripping feilet. Sjekk at platen er ren og lesbar.")[:220]
                self._rip_proc = None

    def _run_rip_ffmpeg(self, cmd: list[str], dur_sec: int, started_mono: float) -> tuple[int, str]:
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
            )
        except OSError as exc:
            return 1, str(exc)

        with self._dvd_lock:
            self._rip_proc = proc

        assert proc.stdout is not None
        for line in proc.stdout:
            if self._rip_cancel_ev.is_set():
                try:
                    proc.terminate()
                except OSError:
                    pass
                break
            if line.startswith("out_time_us=") or line.startswith("out_time_ms="):
                raw_val = line.split("=", 1)[1].strip()
                if raw_val.lstrip("-").isdigit():
                    cur_s = max(0.0, int(raw_val) / 1_000_000.0)
                    pct = min(99, max(1, int(round((cur_s / max(1, dur_sec)) * 100)))) if dur_sec > 0 else 50
                    with self._dvd_lock:
                        self._rip_state["percent"] = pct
                        self._rip_state["elapsed_sec"] = int(time.monotonic() - started_mono)

        stderr_txt = ""
        if proc.stderr is not None:
            try:
                stderr_txt = proc.stderr.read()
            except OSError:
                pass
        rc = proc.wait()
        return rc, stderr_txt.strip()

    # -------------------------------------------------------------------------
    # Nettleserstrømming over UNIX-socket (/run/midio/movie_stream.sock)
    # -------------------------------------------------------------------------
    def _start_stream_socket_server(self) -> None:
        try:
            self.stream_sock_path.unlink(missing_ok=True)
        except OSError:
            pass
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(str(self.stream_sock_path))
        try:
            os.chmod(self.stream_sock_path, 0o666)
        except OSError:
            pass
        srv.listen(8)
        self._stream_srv_sock = srv
        threading.Thread(target=self._stream_accept_loop, args=(srv,), name="movie-stream-srv", daemon=True).start()

    def _stream_accept_loop(self, srv: socket.socket) -> None:
        while not self._stop_ev.is_set():
            try:
                conn, _ = srv.accept()
            except OSError:
                break
            threading.Thread(
                target=self._handle_stream_client,
                args=(conn,),
                name="movie-stream-worker",
                daemon=True,
            ).start()

    def build_ffmpeg_stream_command(
        self,
        *,
        kind: str,
        movie: dict[str, Any] | None = None,
        dvd_title: int = 1,
        start_sec: float = 0.0,
        audio_idx: int = 0,
        burn_sub_key: str = "",
    ) -> tuple[list[str], str]:
        """Bygger optimalisert FFmpeg-kommando for remux eller sanntids transkoding til fragmentert MP4."""
        ffmpeg_bin = shutil.which("ffmpeg") or "/usr/bin/ffmpeg"
        seek = max(0.0, float(start_sec or 0.0))
        a_idx = max(0, int(audio_idx or 0))

        cmd = [ffmpeg_bin, "-nostdin", "-hide_banner", "-loglevel", "error", "-fflags", "+genpts"]

        if kind == "dvd":
            if seek > 0.5:
                cmd.extend(["-ss", f"{seek:.2f}"])
            cmd.extend(["-f", "dvdvideo", "-title", str(max(1, int(dvd_title or 1))), "-i", self.dvd_device])
            burn_pos: int | None = None
            if burn_sub_key.startswith("bmp_"):
                try:
                    burn_pos = int(burn_sub_key.split("_", 1)[1])
                except ValueError:
                    burn_pos = None
            if burn_pos is not None:
                cmd.extend(
                    [
                        "-filter_complex",
                        f"[0:v:0][0:s:{burn_pos}]overlay,scale='min(1280,iw)':-2,format=yuv420p[v]",
                        "-map",
                        "[v]",
                    ]
                )
            else:
                cmd.extend(["-map", "0:v:0", "-vf", "scale='min(1280,iw)':-2,format=yuv420p"])
            cmd.extend(
                [
                    "-map",
                    f"0:a:{a_idx}?",
                    "-c:v",
                    "libx264",
                    "-preset",
                    "ultrafast",
                    "-crf",
                    "22",
                    "-maxrate",
                    "4500k",
                    "-bufsize",
                    "9000k",
                    "-g",
                    "48",
                    "-c:a",
                    "aac",
                    "-ac",
                    "2",
                    "-b:a",
                    "192k",
                    "-f",
                    "mp4",
                    "-movflags",
                    "frag_keyframe+empty_moov+default_base_moof",
                    "pipe:1",
                ]
            )
            return cmd, "transcode"

        assert movie is not None
        src_path = str(movie["path"])
        is_dvd_folder = bool(movie.get("is_dvd_folder"))
        v_codec = str(movie.get("video_codec") or "").lower()
        pix_fmt = str(movie.get("pix_fmt") or "").lower()

        burn_sub_pos: int | None = None
        if burn_sub_key:
            for s in movie.get("subtitle_tracks") or []:
                if str(s.get("key")) == burn_sub_key and s.get("is_bitmap"):
                    burn_sub_pos = int(s.get("ff_sub_pos") or 0)
                    break

        can_remux_video = bool(
            not is_dvd_folder
            and v_codec == "h264"
            and pix_fmt in {"yuv420p", "yuvj420p", ""}
            and burn_sub_pos is None
        )

        if seek > 0.5:
            cmd.extend(["-ss", f"{seek:.2f}"])
        if is_dvd_folder:
            cmd.extend(["-f", "dvdvideo", "-i", src_path])
        else:
            cmd.extend(["-i", src_path])

        if can_remux_video:
            cmd.extend(
                [
                    "-map",
                    "0:v:0",
                    "-map",
                    f"0:a:{a_idx}?",
                    "-c:v",
                    "copy",
                    "-c:a",
                    "aac",
                    "-ac",
                    "2",
                    "-b:a",
                    "192k",
                    "-f",
                    "mp4",
                    "-movflags",
                    "frag_keyframe+empty_moov+default_base_moof",
                    "pipe:1",
                ]
            )
            return cmd, "remux"

        if burn_sub_pos is not None:
            cmd.extend(
                [
                    "-filter_complex",
                    f"[0:v:0][0:s:{burn_sub_pos}]overlay,scale='min(1280,iw)':-2,format=yuv420p[v]",
                    "-map",
                    "[v]",
                ]
            )
        else:
            cmd.extend(["-map", "0:v:0", "-vf", "scale='min(1280,iw)':-2,format=yuv420p"])

        cmd.extend(
            [
                "-map",
                f"0:a:{a_idx}?",
                "-c:v",
                "libx264",
                "-preset",
                "ultrafast",
                "-crf",
                "22",
                "-maxrate",
                "4500k",
                "-bufsize",
                "9000k",
                "-g",
                "48",
                "-c:a",
                "aac",
                "-ac",
                "2",
                "-b:a",
                "192k",
                "-f",
                "mp4",
                "-movflags",
                "frag_keyframe+empty_moov+default_base_moof",
                "pipe:1",
            ]
        )
        return cmd, "transcode"

    def _handle_stream_client(self, conn: socket.socket) -> None:
        proc: subprocess.Popen[bytes] | None = None
        is_dvd_stream = False
        try:
            conn.settimeout(8.0)
            buf = b""
            while b"\n" not in buf and len(buf) < 4096:
                chunk = conn.recv(1024)
                if not chunk:
                    return
                buf += chunk
            raw_line = buf.split(b"\n", 1)[0].decode("utf-8", errors="replace")
            req = json.loads(raw_line or "{}")
            kind = str(req.get("kind") or "movie").strip().lower()
            start_sec = max(0.0, float(req.get("start_sec") or 0.0))
            audio_idx = max(0, int(req.get("audio_idx") or 0))
            burn_sub_key = str(req.get("burn_sub_key") or "").strip()[:32]

            mov: dict[str, Any] | None = None
            dvd_title = max(1, int(req.get("dvd_title") or 1))

            if kind == "dvd":
                with self._dvd_lock:
                    if self._rip_state.get("active"):
                        conn.sendall(b'{"ok":false,"error":"DVD-platen rippes akkurat na."}\n')
                        return
                    if not self._dvd_disc and not Path(self.dvd_device).exists():
                        conn.sendall(b'{"ok":false,"error":"Ingen DVD-plate tilgjengelig."}\n')
                        return
                    self._dvd_active_streams += 1
                    is_dvd_stream = True
            else:
                uid = str(req.get("movie_uid") or "").strip()
                mov = self.get_movie(uid)
                if not mov or not self.is_safe_media_path(Path(mov["path"])):
                    conn.sendall(b'{"ok":false,"error":"Fant ikke filmen."}\n')
                    return

            cmd, mode = self.build_ffmpeg_stream_command(
                kind=kind,
                movie=mov,
                dvd_title=dvd_title,
                start_sec=start_sec,
                audio_idx=audio_idx,
                burn_sub_key=burn_sub_key,
            )

            # Høyst 2 samtidige FFmpeg-strømmer (frigjør umiddelbart forrige ved spoling)
            with self._lock:
                while len(self._active_stream_procs) >= 2:
                    old_p = self._active_stream_procs.pop(0)
                    try:
                        old_p.terminate()
                    except OSError:
                        pass

            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                bufsize=65536,
            )
            with self._lock:
                self._active_stream_procs.append(proc)

            conn.settimeout(30.0)
            hdr = json.dumps({"ok": True, "mode": mode, "content_type": "video/mp4"}) + "\n"
            conn.sendall(hdr.encode("utf-8"))

            assert proc.stdout is not None
            while not self._stop_ev.is_set():
                data = proc.stdout.read(65536)
                if not data:
                    break
                conn.sendall(data)
        except (BrokenPipeError, ConnectionResetError, TimeoutError, OSError, ValueError):
            pass
        finally:
            if is_dvd_stream:
                with self._dvd_lock:
                    self._dvd_active_streams = max(0, self._dvd_active_streams - 1)
            if proc is not None:
                with self._lock:
                    if proc in self._active_stream_procs:
                        self._active_stream_procs.remove(proc)
                if proc.poll() is None:
                    try:
                        proc.terminate()
                        proc.wait(timeout=1.5)
                    except (OSError, subprocess.TimeoutExpired):
                        try:
                            proc.kill()
                        except OSError:
                            pass
            try:
                conn.close()
            except OSError:
                pass

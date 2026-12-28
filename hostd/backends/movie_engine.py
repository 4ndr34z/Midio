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

import concurrent.futures
import difflib
import errno
import fcntl
import hashlib
import html
import ipaddress
import json
import logging
import os
import re
import shutil
import signal
import socket
import subprocess
import threading
import time
import unicodedata
import urllib.parse
import urllib.request
from collections import defaultdict
from pathlib import Path
from typing import Any, Callable

from hostd.backends.dvd_nav_pipe import (
    has_libdvdnav,
    resolve_dvd_audio_stream_hex,
    resolve_dvd_sub_stream_int,
    spawn_dvd_nav_pipe_process,
)
from hostd.backends.video_player import _lock_optical_dvd_speed

from hostd.backends.scan_governor import (
    SHARED_PUBLIC_SSL_CTX,
    adaptive_scan_pace_sleep,
    low_priority_subprocess_preexec,
    throttled_media_probe_slot,
)

logger = logging.getLogger("midio.movies")

DVD_IMAGE_EXTS = {".iso", ".img"}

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
    ".img",
    ".wmv",
    ".asf",
    ".flv",
    ".ogv",
    ".3gp",
}

SUBTITLE_EXTS = {".srt", ".vtt", ".ass", ".ssa", ".idx"}
TEXT_SUB_CODECS = {"subrip", "srt", "ass", "ssa", "mov_text", "webvtt", "text", "utf8"}
BITMAP_SUB_CODECS = {"dvd_subtitle", "hdmv_pgs_subtitle", "xsub", "dvb_subtitle"}
_NAS_SLOT_DIR_RE = re.compile(r"^nas_[a-z0-9]{1,16}$")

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
    "action",
    "drama",
    "thriller",
    "horror",
    "skrekk",
    "comedy",
    "komedie",
    "crime",
    "krim",
    "scifi",
    "sci-fi",
    "sifi",
    "fantasy",
    "adventure",
    "eventyr",
    "animation",
    "animasjon",
    "tegnefilm",
    "tegnefilmer",
    "documentary",
    "dokumentar",
    "dokumentarer",
    "western",
    "war",
    "krig",
    "romance",
    "romantikk",
    "musical",
    "musikal",
    "sport",
    "mystery",
    "mystikk",
    "standup",
    "xvid",
    "divx",
    "bluray",
    "blu-ray",
}

# Linux cdrom.h ioctl-konstanter (deler /dev/sr0 høflig med UsbCdController)
_CDROM_DRIVE_STATUS = 0x5326
_CDROM_DISC_STATUS = 0x5327
_CDROMEJECT = 0x5309
_CDS_NO_DISC = 1
_CDS_TRAY_OPEN = 2
_CDS_DRIVE_NOT_READY = 3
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
    "cs": "Tsjekkisk",
    "cze": "Tsjekkisk",
    "ces": "Tsjekkisk",
    "ar": "Arabisk",
    "ara": "Arabisk",
    "bg": "Bulgarsk",
    "bul": "Bulgarsk",
    "hr": "Kroatisk",
    "hrv": "Kroatisk",
    "el": "Gresk",
    "gre": "Gresk",
    "ell": "Gresk",
    "hi": "Hindi",
    "hin": "Hindi",
    "is": "Islandsk",
    "ice": "Islandsk",
    "isl": "Islandsk",
    "sr": "Serbisk",
    "srp": "Serbisk",
    "sl": "Slovensk",
    "slv": "Slovensk",
    "tr": "Tyrkisk",
    "tur": "Tyrkisk",
    "hu": "Ungarsk",
    "hun": "Ungarsk",
    "he": "Hebraisk",
    "heb": "Hebraisk",
    "pt": "Portugisisk",
    "por": "Portugisisk",
    "ro": "Rumensk",
    "ron": "Rumensk",
    "rum": "Rumensk",
    "th": "Thai",
    "tha": "Thai",
    "uk": "Ukrainsk",
    "ukr": "Ukrainsk",
}

_GENERIC_DVD_LABELS = {
    "",
    "dvd",
    "dvd_video",
    "dvdvideo",
    "dvd_rom",
    "dvdrom",
    "dvdvolume",
    "video_ts",
    "disc",
    "disc1",
    "disc_1",
    "disc2",
    "disc_2",
    "cdrom",
    "untitled",
    "unknown",
    "logical_volume_id",
    "new",
}


def _is_generic_dvd_label(raw_label: str) -> bool:
    norm = re.sub(r"[\s\-]+", "_", (raw_label or "").strip().lower()).strip("_")
    return norm in _GENERIC_DVD_LABELS


def _fmt_dur_human(dur_sec: int) -> str:
    s = max(0, int(dur_sec or 0))
    if s >= 3600:
        hrs = s // 3600
        mins = (s % 3600) // 60
        return f"{hrs} t {mins} min" if mins > 0 else f"{hrs} t"
    if s >= 180:
        return f"{s // 60} min"
    if s >= 60:
        mins = s // 60
        rem = s % 60
        return f"{mins} min {rem} s" if rem > 0 else f"{mins} min"
    return f"{max(1, s)} sek"


def _safe_is_dir(p: Path) -> bool:
    try:
        return p.is_dir()
    except OSError:
        return False


def _safe_is_file(p: Path) -> bool:
    try:
        return p.is_file()
    except OSError:
        return False


def _safe_exists(p: Path) -> bool:
    try:
        return p.exists()
    except OSError:
        return False


def is_optical_disc_image(p: Path) -> bool:
    """Verifiserer på <0,1 ms at en .iso/.img-fil er en ISO-9660/UDF DVD-avbildning (offset 0x8000) og ikke et rått OS/SD-image."""
    try:
        with open(p, "rb") as fh:
            fh.seek(32768)
            pvd = fh.read(64)
        if len(pvd) >= 16 and pvd[1:6] in {b"CD001", b"BEA01", b"NSR02", b"NSR03"}:
            return True
        # Enkelte eldre UDF-only DVD-images har BEA01/NSR02 i sektor 16..20 (32768..40960)
        with open(p, "rb") as fh:
            fh.seek(32768)
            span = fh.read(16384)
        return any(sig in span for sig in (b"\x01CD001", b"\x00BEA01", b"\x00NSR02", b"\x00NSR03"))
    except OSError:
        return False


_INDEX_SCHEMA_VERSION = 4
_META_SCHEMA_VERSION = 2

_SERIES_SXXEYY_RE = re.compile(
    r"(?:(?:^|[\s._\-(\[])|(?<=[A-Za-z0-9æøåÆØÅ]))[Ss](\d{1,2})[\s._\-]?[Ee](\d{1,3})(?:[\s._\-]?[Ee]?\d{1,3})?(?=$|[\s._\-)\]]|[A-Za-z]{2,5}$)"
)
_SERIES_VERBOSE_SE_RE = re.compile(
    r"(?:^|[\s._\-(\[])(?:season|sesong|s)\s*0*(\d{1,2})[\s._\-,:]*(?:episode|ep|avsnitt|del|part|e)\s*0*(\d{1,3})(?=$|[\s._\-)\]])",
    re.IGNORECASE,
)
_SERIES_X_RE = re.compile(r"(?:^|[\s._\-(\[])(\d{1,2})x(\d{2,3})(?=$|[\s._\-)\]])", re.IGNORECASE)
_SERIES_EP_PREFIX_RE = re.compile(
    r"^(?:ep|episode|avsnitt|e)\.?\s*0*(\d{1,3})\s*[-–—._:]+\s*(.+)$",
    re.IGNORECASE,
)
_SERIES_EP_INFIX_RE = re.compile(
    r"(?:^|[\s._\-(\[])(?:(?:ep|episode|avsnitt)\.?\s*0*(\d{1,3})|[Ee]0(\d{1,2}))(?=$|[\s._\-)\]])",
    re.IGNORECASE,
)
_SERIES_SHORT_E_END_RE = re.compile(
    r"^(.{3,}?)[\s._\-]+[Ee]([1-9])(?=$|[\s._\-])"
)
_SERIES_COMPACT_NUM_RE = re.compile(
    r"(?:^|[\s._\-])0?([1-9]|1[0-8])(0[1-9]|[12]\d|3[0-9])(?=$|[\s._\-])"
)
_TV_BROADCAST_HINT_RE = re.compile(r"\b(?:hdtv|pdtv|dsr|tvrip|dvb|hjemmekino)\b", re.IGNORECASE)
_SEASON_DIR_RE = re.compile(
    r"^(?:.+?[\s._\-]+)?(?:season|sesong|s)\s*0*(\d{1,2})$",
    re.IGNORECASE,
)
_PURE_SEASON_DIR_RE = re.compile(r"^(?:season|sesong|s)\s*0*(\d{1,2})$", re.IGNORECASE)
_EPISODE_ONLY_RE = re.compile(r"^(?:episode|ep|avsnitt|e)?\s*0*(\d{1,3})(?:[\s._\-]+(.+))?$", re.IGNORECASE)
_LEADING_EP_NUM_RE = re.compile(r"^0*(\d{1,2})\.\s+([A-Za-zÆØÅæøå0-9].+)$")
_TRAILING_EP_NUM_RE = re.compile(r"^(.+?)[._\s]+0*(\d{1,2})$")
_TRAILING_D_NUM_RE = re.compile(r"^(.+?)[._\s\-]+d0*([1-9])$", re.IGNORECASE)
_YEAR_TOKEN_RE = re.compile(
    r"(?:(?:^|[\s._\-(\[])|(?<=[A-Za-zæøåÆØÅ]{3}))((?:19[2-9]\d|20[0-3]\d))(?=$|[\s._\-)\]])"
)
_COLLECTION_DIR_RE = re.compile(
    r"(?:\b(?:trilogy|quadrilogy|pentology|hexalogy|anthology|collection|boxset|box[\s._\-]*set|complete|pack|duology|saga)\b"
    r"|\b(?:19|20)\d\d\s*[-–]\s*(?:19|20)\d\d\b)",
    re.IGNORECASE,
)
_TRAILING_DISC_PART_RE = re.compile(
    r"(?:^|[\s._\-(\[])(cd|disc|disk|dvd)\s*0*([1-9])(?=$|[\s._\-)\]]|\s+\d+$)",
    re.IGNORECASE,
)
_DUP_MOVIE_COPY_RE = re.compile(
    r"^(.*?\b(?:cd|disc|disk|dvd)\s*0*[1-9])(?:\s+[1-9]|\s*\([1-9]\))$"
    r"|^(.*?)(?:\s*\([12]\)|\s+-\s*copy)$",
    re.IGNORECASE,
)
_RAR_PART_NUM_RE = re.compile(r"\.part0*(\d+)\.rar$", re.IGNORECASE)

_QUALITY_NOISE_RE = re.compile(
    r"\b(?:"
    r"2160p|1080p|1080i|720p|576p|480p|4k|uhd|hdr|hdr10|dolby\.?vision|dv|full\.?hd|hq|"
    r"bluray|blu-ray|bdrip|brrip|dvdrip|dvdscr|dvd-r|dvdr|dvd5|dvd9|web-dl|webdl|webrip|hdtv|pdtv|hdrip|remux|r5|hdts|"
    r"x264|x265|h\.?264|h\.?265|hevc|avc|xvid|divx|mpeg2|vc-1|vp9|av1|10bit|8bit|"
    r"aac|ac3|eac3|dd5\.?1|dts|dts-hd|truehd|atmos|flac|mp3|5\.1|7\.1|2\.0|"
    r"proper|repack|extended(?:\s+edition|\s+cut)?|unrated|directors\.?cut|remastered|internal|custom|pal|ntsc|"
    r"multi|multisubs?|nordic|swesubs?|swesu|swedish|norwegian|norsk|norsubs?|dansubs?|finsubs?|korsubs?|subs?|subbed|"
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
_HLS_SID_SAFE_RE = re.compile(r"^[a-zA-Z0-9_-]{8,48}$")
_HLS_SEG_SAFE_RE = re.compile(r"^seg_(\d{5})\.ts$")
_UNSAFE_FILENAME_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
_IMDB_ID_RE = re.compile(r"^tt\d{6,10}$")
_DISC_PART_SUFFIX_RE = re.compile(
    r"(?:\s*[-–—._(\[]*\b(?:cd|disc|disk|dvd|part|pt|del)\s*0*[1-9]\b(?:\s+[1-9])?[\])]*)+$",
    re.IGNORECASE,
)
_D_PART_ONLY_SUFFIX_RE = re.compile(r"\s*[-–—._(\[]+\bd0*([1-4])\b[\])]*$", re.IGNORECASE)
_CIFS_PUA_RE = re.compile(r"[\uf000-\uf8ff]+")
_REDUNDANT_VIDEO_EXT_RE = re.compile(
    r"(?:\.(?:mkv|avi|divx|mp4|m4v|mpg|mpeg|mov|wmv|iso|img))+$",
    re.IGNORECASE,
)
_GLUED_SE_EXT_RE = re.compile(r"([Ss]\d{1,2}[Ee]\d{1,3})(?:mkv|avi|mp4|m4v|mpg)$", re.IGNORECASE)
_INVERTED_ARTICLE_RE = re.compile(r"^(.+?),\s*(The|A|An|Den|Det|De|En|Et)$", re.IGNORECASE)
_SPAM_CONTAINER_COMMENT_RE = re.compile(
    r"(?:\brarbg\b|\byts\b|\byify\b|\betrg\b|\btorrent\b|https?://|www\.|encoded\s+by|ripped\s+by|mkvmerge|handbrake)",
    re.IGNORECASE,
)
_WIKIMEDIA_UA = (
    "MidioHomeCinema/2.4 (https://github.com/midio-audio/midio; local-home-cinema) Python-urllib/3"
)

_ROMAN_TO_INT_MAP = {
    "i": "1",
    "ii": "2",
    "iii": "3",
    "iv": "4",
    "v": "5",
    "vi": "6",
    "vii": "7",
    "viii": "8",
    "ix": "9",
}
_PRESERVE_UPPER_WORDS = {"II", "III", "IV", "VI", "VII", "VIII", "IX", "TV", "UK", "US", "FBI", "CIA", "CSI", "NCIS", "NY", "LA", "SG-1"}
_SMALL_TITLE_WORDS = {"a", "an", "and", "as", "at", "by", "for", "from", "in", "into", "of", "on", "or", "the", "to", "with", "og", "i", "på", "av", "til", "for", "om", "med", "mot"}


def _sanitize_cifs_label(raw: str) -> str:
    s = unicodedata.normalize("NFC", raw or "")
    s = _CIFS_PUA_RE.sub(" - ", s)
    s = _REDUNDANT_VIDEO_EXT_RE.sub("", s)
    s = _GLUED_SE_EXT_RE.sub(r"\1", s)
    return s.strip()


def _uninvert_article(title: str) -> str:
    m = _INVERTED_ARTICLE_RE.match((title or "").strip())
    if m:
        art = m.group(2).strip()
        art_cap = art[:1].upper() + art[1:].lower()
        return f"{art_cap} {m.group(1).strip()}"
    return (title or "").strip()


def _smart_display_case(text: str) -> str:
    s = re.sub(r"\s+", " ", (text or "").strip())
    if not s:
        return ""
    alpha = [ch for ch in s if ch.isalpha()]
    if not alpha:
        return s
    # Kun rett opp strenger som er 100 % STORE BOKSTAVER (len >= 3) eller 100 % små bokstaver
    is_all_upper = len(alpha) >= 3 and all(ch.isupper() for ch in alpha)
    is_all_lower = all(ch.islower() for ch in alpha)
    if not (is_all_upper or is_all_lower):
        return s
    words = s.split(" ")
    out: list[str] = []
    for idx, w in enumerate(words):
        up = w.upper()
        if up in _PRESERVE_UPPER_WORDS:
            out.append(up)
            continue
        low = w.lower()
        if idx > 0 and idx + 1 < len(words) and low in _SMALL_TITLE_WORDS:
            out.append(low)
        else:
            out.append(low[:1].upper() + low[1:])
    return " ".join(out)


def _fold_title_for_matching(text: str, *, fold_roman: bool = True) -> str:
    """Fold tittel til sammenlignbar nøkkel (diakritikk, æ/ø/å, tegnsetting, &/and/og og romertall)."""
    s = unicodedata.normalize("NFKD", (text or "").lower())
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    s = (
        s.replace("ø", "o")
        .replace("œ", "oe")
        .replace("æ", "a")
        .replace("ß", "ss")
        .replace("ð", "d")
        .replace("þ", "th")
        .replace("&", " and ")
    )
    # Nordiske digrafer i eldre ASCII-filnavn ("taarn" -> "tarn", "fraatseri" -> "fratseri")
    s = re.sub(r"aa", "a", s)
    s = re.sub(r"['’`´]", "", s)
    s = re.sub(r"[^a-z0-9]+", " ", s)
    tokens: list[str] = []
    for tok in s.split():
        if tok in {"and", "og", "och"}:
            continue
        if fold_roman and len(tokens) >= 1 and tok in _ROMAN_TO_INT_MAP:
            # Ikke konverter enkeltbokstaven "v" når den er hele tittelen
            tokens.append(_ROMAN_TO_INT_MAP[tok])
        else:
            tokens.append(tok)
    return " ".join(tokens).strip()


def _normalize_movie_lookup_title(title: str) -> str:
    """Fjerner CD1/CD01/Disc 1/d1-endelser ved oppslag mot IMDb slik at flerdelte filmer får treff."""
    cleaned = re.sub(r"\s+", " ", _sanitize_cifs_label(title).replace("_", " ").strip())
    cleaned = _uninvert_article(cleaned)
    # Behold "Part 2" dersom det ikke er CD/Disc, men fjern alltid CD01/CD1/Disc 1/d1
    stripped = _DISC_PART_SUFFIX_RE.sub("", cleaned)
    stripped = _D_PART_ONLY_SUFFIX_RE.sub("", stripped).strip(" -–—._([")
    return stripped if len(stripped) >= 2 else cleaned


def _movie_meta_cache_key(title: str, year: int | None = None) -> str:
    norm = _normalize_movie_lookup_title(title).lower()
    slug = re.sub(r"[^a-z0-9æøå]+", " ", norm).strip()
    yr_str = str(int(year)) if year and str(year).isdigit() else ""
    return f"{slug}::{yr_str}"


def _truncate_synopsis_cleanly(text: str, max_chars: int = 560) -> str:
    clean = re.sub(r"\s+", " ", (text or "").strip())
    if len(clean) <= max_chars:
        return clean
    window = clean[: max_chars + 1]
    best_cut = -1
    for sep in (". ", "! ", "? "):
        idx = window.rfind(sep)
        if idx >= int(max_chars * 0.52) and idx > best_cut:
            best_cut = idx + 1
    if best_cut > 0:
        return window[:best_cut].strip()
    sp = window.rfind(" ")
    return (window[:sp] if sp > 40 else window[:max_chars]).rstrip(" ,;:-") + "…"


def _clean_wikitext_paragraph(wt: str) -> str:
    s = re.sub(r"<!--.*?-->", "", wt or "", flags=re.S)
    s = re.sub(r"<ref[^>]*>.*?</ref>", "", s, flags=re.S | re.I)
    s = re.sub(r"<ref[^/>]*/\s*>", "", s, flags=re.I)
    s = re.sub(r"\{\|.*?\|\}", "", s, flags=re.S)
    for _ in range(6):
        ns = re.sub(r"\{\{[^{}]*\}\}", "", s)
        if ns == s:
            break
        s = ns
    s = re.sub(
        r"\[\[(?:File|Fil|Bilde|Image|Media|Category|Kategori):[^\]]*\]\]",
        "",
        s,
        flags=re.I,
    )
    s = re.sub(r"\[\[([^|\]]+\|)?([^\]]+)\]\]", r"\2", s)
    s = re.sub(r"\[https?://[^\s\]]+\s+([^\]]+)\]", r"\1", s)
    s = re.sub(r"\[https?://[^\]]+\]", "", s)
    s = re.sub(r"'{2,5}", "", s)
    s = re.sub(r"<[^>]+>", "", s)
    s = html.unescape(s)
    s = re.sub(r"\(\s*[;,]\s*", "(", s)
    s = re.sub(r"\(\s*\)", "", s)
    s = re.sub(r"[ \t]+", " ", s)
    return s.strip()


def _extract_wikipedia_synopsis(wikitext: str, section_names: tuple[str, ...]) -> str:
    if not wikitext:
        return ""
    pat = r"==\s*(?:" + "|".join(re.escape(n) for n in section_names) + r")\s*==\s*\n(.*?)(?:\n==[^=]|\Z)"
    m = re.search(pat, wikitext, flags=re.S | re.I)
    candidates: list[str] = []
    if m:
        candidates.append(m.group(1))
    lead = wikitext.split("\n==")[0]
    if lead:
        candidates.append(lead)

    for block in candidates:
        paras: list[str] = []
        for raw_p in re.split(r"\n\s*\n", block.strip()):
            lines = [
                ln.strip()
                for ln in raw_p.splitlines()
                if ln.strip() and not ln.lstrip().startswith(("=", "*", "{", "|", "!", ":"))
            ]
            if not lines:
                continue
            cp = _clean_wikitext_paragraph(" ".join(lines))
            if len(cp) >= 42:
                paras.append(cp)
                if sum(len(x) for x in paras) >= 340 or len(paras) >= 2:
                    break
        if paras:
            return _truncate_synopsis_cleanly(" ".join(paras), max_chars=560)
    return ""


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


def _canonicalize_series_title(raw_series: str, parent_hint: str = "", grandparent_hint: str = "") -> tuple[str, int | None]:
    """Renser og samler serie-navnevarianter ('Heroes S01\uf026Heroes', 'FAMILY GUY FAMILY GUY', 'V 2009', 'Julekalender, The')."""
    s = _sanitize_cifs_label(raw_series)
    s = _BRACKET_NOISE_RE.sub(" ", s)
    s = s.replace(".", " ").replace("_", " ")
    yr_found: int | None = None
    for m_yr in _YEAR_TOKEN_RE.finditer(s):
        if m_yr.start(1) >= 1:
            yr_found = int(m_yr.group(1))
            s = s[: m_yr.start()].strip()
            break
    s = _QUALITY_NOISE_RE.sub("", s)
    # Fjern påhengte sesongmarkører i serienavn ("Heroes S01", "True Blood Season 2", "Tangerudbakken Sesong 1")
    for _ in range(3):
        ns = re.sub(
            r"(?:[\s\-–—:/]+(?:season|sesong|s)\s*0*\d{1,2})+$",
            "",
            s,
            flags=re.IGNORECASE,
        ).strip(" -–—._([:")
        if ns == s or not ns:
            break
        s = ns
    # Fjern scene-gruppeprefiks ("fargetv-de syv dodssynder") når foreldremappen bekrefter serienavnet etter bindestrek
    m_sc = re.match(r"^[a-z0-9]{3,10}-([a-zæøå].{4,})$", s, flags=re.IGNORECASE)
    if m_sc:
        after_sc = m_sc.group(1).strip()
        p_fold = _fold_title_for_matching(parent_hint or grandparent_hint).replace(" ", "")
        a_fold = _fold_title_for_matching(after_sc).replace(" ", "")
        if len(after_sc.split()) >= 2 or (p_fold and a_fold and (p_fold[:5] in a_fold or a_fold[:5] in p_fold)):
            s = after_sc
    # Fjern duplisert serienavn ("FAMILY GUY FAMILY GUY" eller "Heroes - Heroes" eller "Heroes S01 - Heroes")
    parts_dash = [p.strip() for p in re.split(r"\s+[-–—:]+\s+", s) if p.strip()]
    if len(parts_dash) >= 2:
        p0_clean = re.sub(r"\s+(?:season|sesong|s)\s*0*\d{1,2}$", "", parts_dash[0], flags=re.IGNORECASE).strip()
        if _fold_title_for_matching(p0_clean) == _fold_title_for_matching(parts_dash[-1]):
            s = parts_dash[-1]
    words = s.split()
    if len(words) >= 2 and len(words) % 2 == 0:
        half = len(words) // 2
        if _fold_title_for_matching(" ".join(words[:half])) == _fold_title_for_matching(" ".join(words[half:])):
            s = " ".join(words[:half])
    s = _uninvert_article(re.sub(r"\s+", " ", s).strip(" -–—._([:"))
    s = _smart_display_case(s)
    return s, yr_found


def parse_movie_filename(file_path: Path, root_path: Path | None = None) -> dict[str, Any]:
    """Rydder filnavn og mappenavn til lesbar tittel, årstall, oppløsning og ev. TV-serie (S01E02 / 1x02 / Ep03 / 207)."""
    is_dvd_folder = _safe_is_dir(file_path)
    if is_dvd_folder:
        raw_stem = _sanitize_cifs_label(file_path.parent.name if file_path.name.upper() == "VIDEO_TS" else file_path.name)
        ext_badge = "DVD"
    else:
        raw_stem = _sanitize_cifs_label(file_path.stem)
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
            "img": "DVD-IMG",
            "flv": "FLV",
            "ogv": "OGV",
        }
        ext_badge = ext_map.get(ext_low, ext_low.upper() or "VIDEO")

    parent_name = ""
    grandparent_name = ""
    try:
        rel = file_path.relative_to(root_path) if root_path else file_path
        parts = rel.parts
        if parts and _NAS_SLOT_DIR_RE.match(parts[0]):
            parts = parts[1:]
        if len(parts) >= 2:
            p_cand = _sanitize_cifs_label(parts[-2])
            if p_cand.upper() == "VIDEO_TS" and len(parts) >= 3:
                p_cand = _sanitize_cifs_label(parts[-3])
            if p_cand.lower() not in _GENERIC_MOVIE_DIRS:
                parent_name = p_cand
        if len(parts) >= 3:
            gp_cand = _sanitize_cifs_label(parts[-3])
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

    def _clean_text(raw: str) -> tuple[str, int | None]:
        txt = _sanitize_cifs_label(raw or "")
        txt = _BRACKET_NOISE_RE.sub(" ", txt)
        txt = txt.replace(".", " ").replace("_", " ")
        # Fjern ledende liste-/katalogindeks med null ("03 Hemmelighetene i B-by") uten å røre "007" eller årstall
        txt = re.sub(r"^0[1-9][\s._\-]+(?=[A-Za-zÆØÅæøå]{2})", "", txt.strip())
        year_found: int | None = None
        for m_yr in _YEAR_TOKEN_RE.finditer(txt):
            yr = int(m_yr.group(1))
            # Hvis selve 4-sifrede årstallet ikke står aller først i tittelen (bevarer "2001 A Space Odyssey", men stripper år i "V 2009")
            if m_yr.start(1) >= 2 or (m_yr.start(1) == 1 and txt[:1].isalpha()):
                year_found = yr
                txt = txt[: m_yr.start()]
                break
        txt = _QUALITY_NOISE_RE.sub("", txt)
        txt = re.sub(r"\s*[\[(]\s*[\])]\s*", " ", txt)
        txt = re.sub(r"\s+", " ", txt).strip(" -–—._([")
        return txt, year_found

    def _resolve_series_from_folders() -> str:
        if parent_name:
            p_norm = parent_name.replace("_", " ").replace(".", " ").strip()
            if _PURE_SEASON_DIR_RE.match(p_norm) and grandparent_name:
                return grandparent_name
            m_sd = _SEASON_DIR_RE.match(p_norm)
            if m_sd and grandparent_name:
                return grandparent_name
            return parent_name
        return grandparent_name

    # 1. Sjekk om dette er en TV-serie (S01E02 / Family GuyS01E01 / Sesong 1 Episode 7 / 1x02 / Ep03 / 207)
    season_num: int | None = None
    episode_num: int | None = None
    series_raw = ""
    ep_title_raw = ""

    m_se = _SERIES_SXXEYY_RE.search(raw_stem) or _SERIES_VERBOSE_SE_RE.search(raw_stem) or _SERIES_X_RE.search(raw_stem)
    if m_se:
        season_num = int(m_se.group(1))
        episode_num = int(m_se.group(2))
        series_raw = raw_stem[: m_se.start()].strip(" ._-([")
        ep_title_raw = raw_stem[m_se.end() :].strip(" ._-)]")
        if not series_raw:
            series_raw = _resolve_series_from_folders()
    else:
        # 1B. Frittstående episode-kode (f.eks. "E02 - Fallen", "The.Triangle.2005.E01", "de.syv.dodssyndene.ep03.misunnelse", "BlackBeard.E1")
        m_ep_pre = _SERIES_EP_PREFIX_RE.match(raw_stem)
        m_ep_inf = None if m_ep_pre else _SERIES_EP_INFIX_RE.search(raw_stem)
        m_ep_short = None if (m_ep_pre or m_ep_inf) else _SERIES_SHORT_E_END_RE.match(raw_stem)
        if m_ep_pre:
            season_num = 1
            episode_num = int(m_ep_pre.group(1))
            tail_txt = m_ep_pre.group(2).strip(" ._-)]")
            folder_ser = _resolve_series_from_folders()
            if folder_ser:
                series_raw = folder_ser
                if _fold_title_for_matching(tail_txt) != _fold_title_for_matching(folder_ser):
                    ep_title_raw = tail_txt
            else:
                series_raw = tail_txt
        elif m_ep_inf:
            season_num = 1
            episode_num = int(m_ep_inf.group(1) or m_ep_inf.group(2))
            series_raw = raw_stem[: m_ep_inf.start()].strip(" ._-([") or _resolve_series_from_folders()
            ep_title_raw = raw_stem[m_ep_inf.end() :].strip(" ._-)]")
        elif m_ep_short and parent_name:
            cand_pre = m_ep_short.group(1).strip(" ._-([")
            if _fold_title_for_matching(cand_pre) == _fold_title_for_matching(parent_name):
                season_num = 1
                episode_num = int(m_ep_short.group(2))
                series_raw = parent_name
        elif parent_name:
            p_norm = parent_name.replace("_", " ").replace(".", " ").strip()
            m_sdir = _SEASON_DIR_RE.match(p_norm)
            if m_sdir:
                s_dir_num = int(m_sdir.group(1))
                m_ep = _EPISODE_ONLY_RE.match(raw_stem)
                if m_ep:
                    season_num = s_dir_num
                    episode_num = int(m_ep.group(1))
                    series_raw = grandparent_name or re.sub(r"[\s._\-]+(?:season|sesong|s)\s*0*\d{1,2}$", "", p_norm, flags=re.I).strip()
                    ep_title_raw = (m_ep.group(2) or "").strip()
                else:
                    # 3-/4-sifret scene-kode inne i sesongmappe ("heroes.207.hdtv-lol", "true.blood.0201.hdtv", "heroes.310")
                    m_cnum = _SERIES_COMPACT_NUM_RE.search(raw_stem)
                    if m_cnum and int(m_cnum.group(1)) == s_dir_num:
                        season_num = s_dir_num
                        episode_num = int(m_cnum.group(2))
                        series_raw = grandparent_name or raw_stem[: m_cnum.start()].strip(" ._-([")
                        ep_title_raw = raw_stem[m_cnum.end() :].strip(" ._-)]")
        if season_num is None and _TV_BROADCAST_HINT_RE.search(raw_stem):
            m_cnum2 = _SERIES_COMPACT_NUM_RE.search(raw_stem)
            if m_cnum2:
                cand_s = int(m_cnum2.group(1))
                cand_e = int(m_cnum2.group(2))
                full_4 = f"{cand_s:02d}{cand_e:02d}"
                if not (full_4.startswith(("19", "20")) and m_cnum2.group(0).strip(" ._-").startswith(("19", "20"))):
                    pre_ser = raw_stem[: m_cnum2.start()].strip(" ._-([")
                    if pre_ser:
                        season_num = cand_s
                        episode_num = cand_e
                        series_raw = pre_ser
                        ep_title_raw = raw_stem[m_cnum2.end() :].strip(" ._-)]")

    if season_num is not None and episode_num is not None and (series_raw or parent_name):
        folder_ser_hint = _resolve_series_from_folders()
        clean_series, yr = _canonicalize_series_title(series_raw or folder_ser_hint, parent_name, grandparent_name)
        if folder_ser_hint:
            clean_folder_ser, folder_yr = _canonicalize_series_title(folder_ser_hint, grandparent_name, "")
            if not yr and folder_yr:
                yr = folder_yr
            # Dersom filstammen kun hadde forkortet serienavn ("tangerudbakken"), foretrekk fullt mappenavn ("Tangerudbakken Borettslag")
            f_fold = _fold_title_for_matching(clean_folder_ser)
            s_fold = _fold_title_for_matching(clean_series)
            if f_fold and s_fold and f_fold.startswith(s_fold) and len(f_fold) > len(s_fold) + 3:
                clean_series = clean_folder_ser
        clean_ep, _ = _clean_text(ep_title_raw)
        if _fold_title_for_matching(clean_ep) == _fold_title_for_matching(clean_series):
            clean_ep = ""
        clean_series = clean_series or (series_raw or folder_ser_hint).replace(".", " ").replace("_", " ").strip()
        ep_code = f"S{season_num:02d}E{episode_num:02d}"
        disp_title = f"{clean_series} – {ep_code}" + (f" · {clean_ep}" if clean_ep else "")
        s_fold_key = _fold_title_for_matching(clean_series, fold_roman=False)
        s_key = re.sub(r"[^a-z0-9æøå]+", "-", s_fold_key).strip("-") or "serie"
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
            "collection_hint": "",
        }

    # Vanlig spillefilm: bruk mappenavn dersom selve filnavnet er generisk (f.eks. "movie.mkv" eller "VIDEO_TS")
    source_label = raw_stem
    if (
        raw_stem.lower() in {"movie", "film", "video", "video_ts", "disc1", "cd1", "feature", "main"}
        and parent_name
    ):
        source_label = parent_name

    clean_title, year = _clean_text(source_label)
    collection_hint = ""
    if parent_name and parent_name != source_label:
        parent_title, parent_year = _clean_text(parent_name)
        is_pack_dir = bool(_COLLECTION_DIR_RE.search(parent_name))
        if parent_title and not is_pack_dir:
            # Sjekk om foreldremappen starter med katalognummer + franchise ("20.James.Bond.007.Die Another Day 2002")
            m_num_franchise = re.match(r"^\d{1,2}\s+(.+)$", parent_title)
            if m_num_franchise and clean_title and parent_title.lower().endswith(clean_title.lower()):
                rem_prefix = m_num_franchise.group(1)[: -len(clean_title)].strip(" -–—._:")
                if len(rem_prefix) >= 3:
                    collection_hint = _smart_display_case(rem_prefix)
            elif parent_year and not year:
                clean_title = parent_title
                year = parent_year
            elif parent_year and year == parent_year:
                if clean_title.islower() and not parent_title.islower() and clean_title.lower() == parent_title.lower():
                    clean_title = parent_title
                elif (
                    parent_title.lower().endswith(clean_title.lower())
                    and len(parent_title) > len(clean_title) + 3
                ):
                    clean_title = parent_title
        if not year and parent_year and not is_pack_dir:
            year = parent_year
        if is_pack_dir and parent_title:
            cleaned_pack = re.sub(
                r"\b(?:complete|trilogy|quadrilogy|pentology|hexalogy|anthology|collection|boxset|box\s*set|pack|duology|saga)\b.*$",
                "",
                parent_title,
                flags=re.IGNORECASE,
            ).strip(" -–—._([")
            if len(cleaned_pack) >= 3:
                collection_hint = _smart_display_case(cleaned_pack)

    clean_title = _uninvert_article(clean_title)
    if not clean_title:
        clean_title = source_label.replace(".", " ").replace("_", " ").strip() or "Ukjent film"
    clean_title = _smart_display_case(clean_title)

    display_title = clean_title
    m_disc = _TRAILING_DISC_PART_RE.search(raw_stem)
    if m_disc and not _TRAILING_DISC_PART_RE.search(display_title):
        disc_num = int(m_disc.group(2))
        display_title = f"{display_title} (CD{disc_num})"

    return {
        "title": display_title,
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
        "collection_hint": collection_hint,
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
        optical_io_lock: threading.Lock | threading.RLock | None = None,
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
        self._optical_io_lock = optical_io_lock or threading.RLock()

        self.local_root.mkdir(parents=True, exist_ok=True)
        self.nas_root.mkdir(parents=True, exist_ok=True)
        self.posters_dir.mkdir(parents=True, exist_ok=True)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.run_dir.mkdir(parents=True, exist_ok=True)

        self.index_cache_path = self.state_dir / "movie_index_cache.json"
        self.meta_cache_path = self.state_dir / "movie_metadata_cache.json"
        self.progress_path = self.state_dir / "movie_progress.json"
        self.config_path = self.state_dir / "movie_config.json"
        self.stream_sock_path = self.run_dir / "movie_stream.sock"
        self.hls_root = self.run_dir / "movie_hls"
        self.hls_root.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.hls_root, 0o755)
        except OSError:
            pass

        self._lock = threading.RLock()
        self._scan_lock = threading.Lock()
        self._enrich_lock = threading.Lock()
        self._rar_unpack_lock = threading.Lock()
        self._failed_rar_sigs: set[str] = set()
        self._scanning = False
        self._pending_rescan = False
        self._last_scan_ts = 0.0
        self._scan_status: dict[str, Any] = {
            "scanning": False,
            "phase": "idle",
            "processed": 0,
            "total": 0,
            "last_scan_ts": 0,
            "movies_count": 0,
            "series_count": 0,
            "last_reason": "",
        }
        self._probe_cache: dict[str, dict[str, Any]] = {}
        self._meta_cache: dict[str, dict[str, Any]] = {}
        self._movies_by_uid: dict[str, dict[str, Any]] = {}
        self._raw_scanned_movies: list[dict[str, Any]] = []
        self._catalog_list: list[dict[str, Any]] = []
        self._series_list: list[dict[str, Any]] = []
        self._collections_list: list[dict[str, Any]] = []
        self._progress_by_profile: dict[str, dict[str, dict[str, Any]]] = {}
        self._sim_nas_mounted = False

        self._cfg: dict[str, Any] = {
            "cinema_lights_enabled": True,
            "cinema_fx_enabled": True,
            "cinema_fx_intensity_pct": 85,
            "cinema_brightness_pct": 18,
            "pause_brightness_pct": 38,
            "cinema_volume_pct": 85,
            "tv_audio_mode": "hdmi",  # "hdmi" (Direkte TV-lyd med 0 ms drift, standard) | "airplay_lipsync" (Multirom + TV synk)
            "tv_audio_mode_user_set": False,
            "airplay_lipsync_delay_sec": -2.20,
            "online_posters_enabled": False if is_simulator else True,
        }

        # Fysisk DVD-ROM og ripper-tilstand
        self._dvd_lock = threading.Lock()
        self._dvd_drive_present = False
        self._dvd_probing = False
        self._dvd_data_disc_detected = False
        self._dvd_missing_ticks = 0
        self._dvd_empty_ticks = 0
        self._dvd_disc: dict[str, Any] | None = None
        self._dvd_playing_tv = False
        self._tv_movie_playing = False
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
        self._hls_spawn_lock = threading.Lock()
        self._active_stream_procs: list[subprocess.Popen[bytes]] = []
        self._active_dvd_stream_procs: list[subprocess.Popen[bytes]] = []
        self._hls_sessions: dict[str, dict[str, Any]] = {}
        self._stream_srv_sock: socket.socket | None = None

        self._load_config()
        self._load_progress()
        self._load_meta_cache()
        self._load_index_cache()
        if not self.is_simulator:
            self._schedule_missing_enrichment()

        if enable_stream_server:
            self._start_stream_socket_server()
            threading.Thread(target=self._hls_housekeeping_loop, name="movie-hls-gc", daemon=True).start()
        if enable_dvd_poller and not self.is_simulator:
            threading.Thread(target=self._dvd_poll_loop, name="midio-dvd-poll", daemon=True).start()

    def close(self) -> None:
        self._stop_ev.set()
        self.cancel_dvd_rip()
        with self._lock:
            procs = list(self._active_stream_procs)
            self._active_stream_procs.clear()
            hls_sids = list(self._hls_sessions.keys())
        for sid in hls_sids:
            self.stop_hls_session(sid)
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
                loaded = dict(raw)
                if not bool(loaded.get("tv_audio_mode_user_set")):
                    loaded["tv_audio_mode"] = "hdmi"
                self.update_config(loaded, persist=False)
        except (OSError, ValueError):
            pass

    def update_config(self, updates: dict[str, Any], *, persist: bool = True) -> dict[str, Any]:
        with self._lock:
            if "cinema_lights_enabled" in updates:
                self._cfg["cinema_lights_enabled"] = bool(updates["cinema_lights_enabled"])
            if "cinema_fx_enabled" in updates:
                self._cfg["cinema_fx_enabled"] = bool(updates["cinema_fx_enabled"])
            if "cinema_fx_intensity_pct" in updates:
                try:
                    self._cfg["cinema_fx_intensity_pct"] = max(25, min(100, int(updates["cinema_fx_intensity_pct"])))
                except (TypeError, ValueError):
                    pass
            if "cinema_brightness_pct" in updates:
                self._cfg["cinema_brightness_pct"] = max(5, min(70, int(updates["cinema_brightness_pct"])))
            if "pause_brightness_pct" in updates:
                self._cfg["pause_brightness_pct"] = max(10, min(90, int(updates["pause_brightness_pct"])))
            if "cinema_volume_pct" in updates:
                try:
                    self._cfg["cinema_volume_pct"] = max(15, min(100, int(updates["cinema_volume_pct"])))
                except (TypeError, ValueError):
                    pass
            if "tv_audio_mode_user_set" in updates:
                self._cfg["tv_audio_mode_user_set"] = bool(updates["tv_audio_mode_user_set"])
            if "tv_audio_mode" in updates:
                mode = str(updates["tv_audio_mode"] or "hdmi").strip().lower()
                if mode in {"hdmi", "airplay_lipsync"}:
                    self._cfg["tv_audio_mode"] = mode
                    if persist and "tv_audio_mode_user_set" not in updates:
                        self._cfg["tv_audio_mode_user_set"] = True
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

    def get_nas_mount_status(self, *, include_free: bool = True) -> dict[str, Any]:
        if self.is_simulator:
            sim_mounts: dict[str, dict[str, Any]] = dict(getattr(self, "_sim_nas_mounts", None) or {})
            try:
                has_files = _safe_is_dir(self.nas_root) and any(self.nas_root.iterdir())
            except OSError:
                has_files = False
            legacy_mounted = bool(self._sim_nas_mounted or (has_files and not sim_mounts))
            if legacy_mounted and not sim_mounts:
                sim_mounts = {
                    "legacy": {
                        "mounted": True,
                        "slot_id": "",
                        "writable": True,
                        "source": "//nas.local/movies",
                        "target": str(self.nas_root),
                        "fstype": "cifs",
                    }
                }
            mounted = len(sim_mounts) > 0
            free_b = 0
            if include_free and mounted and _safe_is_dir(self.nas_root):
                try:
                    free_b = int(shutil.disk_usage(self.nas_root).free)
                except OSError:
                    free_b = 0
            sources = [m["source"] for m in sim_mounts.values() if m.get("source")]
            return {
                "ok": True,
                "mounted": mounted,
                "mounted_count": len(sim_mounts),
                "writable": mounted,
                "free_bytes": free_b,
                "source": sources[0] if sources else "",
                "sources": sources,
                "target": str(self.nas_root),
                "fstype": "cifs" if mounted else "",
                "mounts": sim_mounts,
            }
        target = str(self.nas_root)
        prefix = target + "/"
        mounts: dict[str, dict[str, Any]] = {}
        stale_slots: list[str] = []
        total_free_b = 0
        any_writable = False
        any_live = False
        try:
            for ln in Path("/proc/mounts").read_text(encoding="utf-8", errors="replace").splitlines():
                parts = ln.split()
                if len(parts) < 3:
                    continue
                mp = parts[1].replace("\\040", " ")
                slot_key = ""
                if mp == target:
                    slot_key = "legacy"
                elif mp.startswith(prefix):
                    rel = mp[len(prefix) :]
                    if "/" not in rel and _NAS_SLOT_DIR_RE.match(rel):
                        slot_key = rel
                if not slot_key:
                    continue
                mp_path = Path(mp)
                opts_list = parts[3].split(",") if len(parts) >= 4 else []
                writable = "rw" in opts_list
                stale = False
                free_b = 0
                if include_free:
                    try:
                        os.stat(mp_path)
                        if writable:
                            writable = os.access(mp_path, os.W_OK)
                        free_b = int(shutil.disk_usage(mp_path).free)
                    except OSError as exc:
                        stale = True
                        writable = False
                        free_b = 0
                        logger.warning("Film-NAS %s svarer med OSError (%s) – merker mount som stale.", mp, exc)
                if stale:
                    stale_slots.append(slot_key)
                else:
                    any_live = True
                    total_free_b = max(total_free_b, free_b)
                    if writable:
                        any_writable = True
                mounts[slot_key] = {
                    "mounted": not stale,
                    "stale": stale,
                    "slot_id": "" if slot_key == "legacy" else slot_key,
                    "writable": writable,
                    "free_bytes": free_b,
                    "source": parts[0].replace("\\040", " "),
                    "target": mp,
                    "fstype": parts[2],
                }
        except OSError:
            pass
        if mounts:
            live_list = [m for m in mounts.values() if m.get("mounted")]
            sources = [m["source"] for m in (live_list or list(mounts.values())) if m.get("source")]
            first_fs = (live_list[0] if live_list else next(iter(mounts.values()))).get("fstype", "")
            return {
                "ok": True,
                "mounted": any_live,
                "mounted_count": len(live_list),
                "stale": len(stale_slots) > 0,
                "stale_slots": stale_slots,
                "writable": any_writable,
                "free_bytes": total_free_b,
                "source": sources[0] if sources else "",
                "sources": sources,
                "target": target,
                "fstype": first_fs,
                "mounts": mounts,
            }
        return {
            "ok": True,
            "mounted": False,
            "mounted_count": 0,
            "stale": False,
            "stale_slots": [],
            "writable": False,
            "free_bytes": 0,
            "source": "",
            "sources": [],
            "target": target,
            "fstype": "",
            "mounts": {},
        }

    def _resolve_writable_nas_dir(self, preferred_slot_id: str = "") -> Path | None:
        nas_st = self.get_nas_mount_status()
        if not nas_st.get("mounted") or not nas_st.get("writable"):
            return None
        mounts = nas_st.get("mounts") if isinstance(nas_st.get("mounts"), dict) else {}
        if preferred_slot_id and preferred_slot_id in mounts:
            cand = Path(str(mounts[preferred_slot_id].get("target") or ""))
            if mounts[preferred_slot_id].get("mounted") and mounts[preferred_slot_id].get("writable") and os.access(cand, os.W_OK):
                return cand
        for info in mounts.values():
            if isinstance(info, dict) and info.get("mounted") and info.get("writable"):
                cand = Path(str(info.get("target") or ""))
                if os.access(cand, os.W_OK):
                    return cand
        if os.access(self.nas_root, os.W_OK) and (self.is_simulator or "legacy" in mounts):
            return self.nas_root
        return None

    def get_storage_summary(self) -> dict[str, Any]:
        local_free = 0
        try:
            self.local_root.mkdir(parents=True, exist_ok=True)
            local_free = int(shutil.disk_usage(self.local_root).free)
        except OSError:
            local_free = 0
        nas_st = self.get_nas_mount_status()
        return {
            "local": {
                "available": True,
                "writable": True,
                "free_bytes": local_free,
                "target": str(self.local_root),
            },
            "nas": nas_st,
        }

    def mount_nas_share(self, cfg: dict[str, Any]) -> dict[str, Any]:
        raw_slot = str(cfg.get("slot_id") or cfg.get("id") or "").strip().lower()
        slot_id = raw_slot if _NAS_SLOT_DIR_RE.match(raw_slot) else ""
        if self.is_simulator:
            self.nas_root.mkdir(parents=True, exist_ok=True)
            target_dir = (self.nas_root / slot_id) if slot_id else self.nas_root
            target_dir.mkdir(parents=True, exist_ok=True)
            sub = str(cfg.get("subdir") or "").strip("/")
            share_disp = f"{cfg.get('share', '')}/{sub}".strip("/")
            src_str = f"//{cfg.get('host', 'nas.local')}/{share_disp or 'movies'}"
            sim_mounts = dict(getattr(self, "_sim_nas_mounts", None) or {})
            if slot_id:
                sim_mounts.pop("legacy", None)
                sim_mounts[slot_id] = {
                    "mounted": True,
                    "slot_id": slot_id,
                    "writable": True,
                    "source": src_str,
                    "target": str(target_dir),
                    "fstype": "cifs",
                }
            else:
                sim_mounts = {
                    "legacy": {
                        "mounted": True,
                        "slot_id": "",
                        "writable": True,
                        "source": src_str,
                        "target": str(self.nas_root),
                        "fstype": "cifs",
                    }
                }
            self._sim_nas_mounts = sim_mounts
            self._sim_nas_mounted = True
            self.start_background_scan(force=True, reason="nas_mount")
            return self.get_nas_mount_status()
        hook = self._nas_hook_path()
        payload = {
            "target": "movies",
            "slot_id": slot_id,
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

    def unmount_nas_share(self, slot_id: str = "") -> dict[str, Any]:
        clean_slot = str(slot_id or "").strip().lower()
        if clean_slot and not _NAS_SLOT_DIR_RE.match(clean_slot):
            return {"ok": False, "error": "Ugyldig tilkoblings-ID."}
        if self.is_simulator:
            sim_mounts = dict(getattr(self, "_sim_nas_mounts", None) or {})
            if clean_slot:
                sim_mounts.pop(clean_slot, None)
                slot_dir = self.nas_root / clean_slot
                if slot_dir.is_dir() and not any(slot_dir.iterdir()):
                    slot_dir.rmdir()
            else:
                sim_mounts.clear()
            self._sim_nas_mounts = sim_mounts
            self._sim_nas_mounted = len(sim_mounts) > 0
            self.start_background_scan(force=True, reason="nas_unmount")
            return self.get_nas_mount_status()
        hook = self._nas_hook_path()
        try:
            if clean_slot:
                res = subprocess.run(
                    ["sudo", "-n", "/usr/bin/python3", str(hook), "mount"],
                    input=json.dumps({"action": "unmount_slot", "target": "movies", "slot_id": clean_slot}, ensure_ascii=False),
                    capture_output=True,
                    text=True,
                    timeout=14.0,
                    check=False,
                )
            else:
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
            if _safe_is_dir(extra):
                out.append((f"extra_{idx}", extra))
        for idx, usb_p in enumerate(self._discover_usb_roots()):
            if _safe_is_dir(usb_p):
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

    def _load_meta_cache(self) -> None:
        if not self.meta_cache_path.is_file():
            return
        try:
            raw = json.loads(self.meta_cache_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                cleaned_cache: dict[str, dict[str, Any]] = {}
                for k, v in raw.items():
                    if not isinstance(v, dict):
                        continue
                    ks = str(k)
                    # Oppgrader eldre v1-gjetninger: behold 100 % eksakte treff, men la flertydige treff kjøres på nytt med v2-scorer
                    if int(v.get("schema_ver") or 1) < _META_SCHEMA_VERSION and not ks.startswith(("uid::", "series::")):
                        off_t = str(v.get("official_title") or "").strip()
                        if not off_t or off_t.lower().startswith("untitled "):
                            continue
                        q_part = ks.split("::", 1)[0].strip()
                        if _fold_title_for_matching(q_part) != _fold_title_for_matching(off_t):
                            continue
                        v = {**v, "schema_ver": _META_SCHEMA_VERSION}
                    cleaned_cache[ks] = dict(v)
                with self._lock:
                    self._meta_cache = cleaned_cache
        except (OSError, ValueError):
            pass

    def _save_meta_cache(self) -> None:
        with self._lock:
            payload = dict(self._meta_cache)
        try:
            tmp = self.meta_cache_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self.meta_cache_path)
        except OSError:
            pass

    def _lookup_cached_meta_record(self, entry: dict[str, Any]) -> dict[str, Any] | None:
        if entry.get("is_series"):
            s_key = str(entry.get("series_key") or "").strip()
            s_title = str(entry.get("series_title") or entry.get("clean_name") or "").strip()
            with self._lock:
                if s_key and isinstance(self._meta_cache.get(f"series::{s_key}"), dict):
                    return dict(self._meta_cache[f"series::{s_key}"])
                if s_title:
                    sk2 = f"series::{_fold_title_for_matching(s_title)}"
                    if isinstance(self._meta_cache.get(sk2), dict):
                        return dict(self._meta_cache[sk2])
            return None
        base_title = str(entry.get("clean_name") or entry.get("title") or "").strip()
        if not base_title:
            return None
        yr_val = entry.get("year")
        yr = int(yr_val) if isinstance(yr_val, int) or str(yr_val or "").isdigit() else None
        key_exact = _movie_meta_cache_key(base_title, yr)
        key_any = _movie_meta_cache_key(base_title, None)
        uid = str(entry.get("uid") or "")
        with self._lock:
            if uid and isinstance(self._meta_cache.get(f"uid::{uid}"), dict):
                return dict(self._meta_cache[f"uid::{uid}"])
            if isinstance(self._meta_cache.get(key_exact), dict):
                return dict(self._meta_cache[key_exact])
            if isinstance(self._meta_cache.get(key_any), dict):
                return dict(self._meta_cache[key_any])
        return None

    def _apply_cached_metadata_to_entry(self, entry: dict[str, Any]) -> bool:
        """Fyller inn beskrivelse, skuespillere, sjanger, regissør og IMDb-ID fra lokal cache."""
        entry.setdefault("description", "")
        entry.setdefault("starring", "")
        entry.setdefault("director", "")
        entry.setdefault("genre", "")
        entry.setdefault("imdb_id", "")
        entry.setdefault("official_title", "")
        rec = self._lookup_cached_meta_record(entry)
        if not rec:
            return False
        changed = False
        for field in ("description", "starring", "director", "genre", "imdb_id", "official_title"):
            val = str(rec.get(field) or "").strip()
            if val and not entry.get(field):
                entry[field] = val
                changed = True
        if not entry.get("year") and rec.get("year") and str(rec.get("year")).isdigit():
            entry["year"] = int(rec["year"])
            changed = True
        return changed

    def _should_try_online_meta(self, entry: dict[str, Any], *, force_retry: bool = False) -> bool:
        if entry.get("is_series"):
            rec = self._lookup_cached_meta_record(entry)
            if not rec or force_retry:
                return True
            if rec.get("imdb_id") or rec.get("description"):
                return False
            checked_at = int(rec.get("checked_at") or 0)
            return (time.time() - checked_at) > 7 * 86400
        if entry.get("description") and entry.get("imdb_id"):
            return False
        rec = self._lookup_cached_meta_record(entry)
        if not rec or force_retry:
            return True
        if rec.get("description"):
            return False
        checked_at = int(rec.get("checked_at") or 0)
        # Vent 7 dager før nytt forsøk på ukjente hjemmevideoer som ikke ga treff på IMDb/Wikipedia
        return (time.time() - checked_at) > 7 * 86400

    def _collect_enrichment_candidates(self, *, force_retry: bool = False) -> list[dict[str, Any]]:
        online_ok = bool(self.get_config().get("online_posters_enabled"))
        with self._lock:
            out: list[dict[str, Any]] = []
            seen_series: set[str] = set()
            for m in self._catalog_list:
                if m.get("is_series"):
                    sk = str(m.get("series_key") or "")
                    if not sk or sk in seen_series:
                        continue
                    # Én oppslagsrepresentant per TV-serie (serieplakat + IMDb-serieinfo)
                    need_s_poster = not m.get("has_poster")
                    need_s_meta = online_ok and self._should_try_online_meta(m, force_retry=force_retry)
                    if need_s_poster or need_s_meta:
                        seen_series.add(sk)
                        out.append(dict(m))
                else:
                    if (not m.get("has_poster")) or (online_ok and self._should_try_online_meta(m, force_retry=force_retry)):
                        out.append(dict(m))
            return out

    def _schedule_missing_enrichment(self, *, force_retry: bool = False) -> None:
        candidates = self._collect_enrichment_candidates(force_retry=force_retry)
        if not candidates or self._enrich_lock.locked():
            return
        threading.Thread(
            target=self._enrich_metadata_and_posters_worker,
            args=(candidates,),
            name="movie-meta-enrich",
            daemon=True,
        ).start()

    def _reparse_legacy_cached_item(self, item: dict[str, Any]) -> dict[str, Any]:
        """Oppgraderer tittel-, serie- og samlingsanalyse på eksisterende indeks uten ny ffprobe over SMB."""
        updated = dict(item)
        raw_p = str(updated.get("path") or "").strip()
        rel_p = str(updated.get("rel_path") or "").strip()
        sk = str(updated.get("source_kind") or "local")
        root_for_item = self.nas_root if sk == "nas" else self.local_root
        target_p = Path(raw_p) if raw_p else (root_for_item / rel_p if rel_p else None)
        if target_p is None:
            return updated
        parsed = parse_movie_filename(target_p, root_for_item if raw_p.startswith(str(root_for_item)) else None)
        was_series = bool(updated.get("is_series"))
        old_clean = str(updated.get("clean_name") or "")
        for k_up in (
            "title",
            "clean_name",
            "is_series",
            "series_key",
            "series_title",
            "season_num",
            "episode_num",
            "episode_title",
            "collection_hint",
        ):
            updated[k_up] = parsed[k_up]
        updated["year"] = parsed.get("year")
        # Dersom elementet ble omklassifisert til serie eller fikk ny grunntittel, fjern gammel feilaktig film-IMDb
        if (parsed["is_series"] and not was_series) or (
            _fold_title_for_matching(old_clean) != _fold_title_for_matching(parsed["clean_name"])
        ):
            for mf in ("imdb_id", "official_title", "description", "starring", "director", "genre"):
                updated[mf] = ""
        return updated

    def _load_index_cache(self) -> None:
        if not self.index_cache_path.is_file():
            return
        try:
            raw = json.loads(self.index_cache_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                self._probe_cache = dict(raw.get("probes") or {})
                schema_ver = int(raw.get("schema_version") or 1)
                items = raw.get("raw_movies") if isinstance(raw.get("raw_movies"), list) else (raw.get("movies") or [])
                if isinstance(items, list):
                    upgraded_items: list[dict[str, Any]] = []
                    for m in items:
                        if not isinstance(m, dict):
                            continue
                        cur_m = self._reparse_legacy_cached_item(m) if schema_ver < _INDEX_SCHEMA_VERSION else dict(m)
                        # Fjern evt. utdatert IMDb-metadata (og feilaktig lånt år) som ble forkastet ved v2-cachevalidering
                        rec_v2 = self._lookup_cached_meta_record(cur_m)
                        if schema_ver < _INDEX_SCHEMA_VERSION and rec_v2 is None:
                            for mf in ("imdb_id", "official_title", "description", "starring", "director", "genre"):
                                cur_m[mf] = ""
                        elif rec_v2 and not cur_m.get("year") and str(rec_v2.get("year") or "").isdigit():
                            cur_m["year"] = int(rec_v2["year"])
                        self._apply_cached_metadata_to_entry(cur_m)
                        upgraded_items.append(cur_m)
                    self._apply_scanned_movies(upgraded_items, last_scan_ts=float(raw.get("scanned_at") or 0.0))
                    if schema_ver < _INDEX_SCHEMA_VERSION:
                        self._save_index_cache()
                    if not self.is_simulator and self._raw_scanned_movies:
                        needs_enrich = any(
                            not x.get("imdb_id") or not x.get("has_poster")
                            for x in self._catalog_list
                        ) or any(not s.get("imdb_id") for s in self._series_list)
                        if needs_enrich:
                            threading.Thread(
                                target=self._enrich_metadata_and_posters_worker,
                                args=(list(self._raw_scanned_movies),),
                                name="movie-boot-enrich",
                                daemon=True,
                            ).start()
        except (OSError, ValueError):
            pass

    def _save_index_cache(self) -> None:
        with self._lock:
            payload = {
                "schema_version": _INDEX_SCHEMA_VERSION,
                "scanned_at": self._last_scan_ts,
                "probes": self._probe_cache,
                "raw_movies": self._raw_scanned_movies,
                "movies": self._catalog_list,
            }
        try:
            tmp = self.index_cache_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self.index_cache_path)
        except OSError:
            pass

    def get_scan_status(self) -> dict[str, Any]:
        with self._lock:
            standalone_movies = sum(1 for m in self._catalog_list if not m.get("is_series"))
            return {
                **self._scan_status,
                "scanning": bool(self._scanning),
                "last_scan_ts": int(self._last_scan_ts),
                "movies_count": standalone_movies,
                "series_count": len(self._series_list),
                "total_items": len(self._catalog_list),
            }

    def start_background_scan(self, *, force: bool = False, reason: str = "manual") -> bool:
        if self._scanning:
            if force:
                self._pending_rescan = True
                return True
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

    def scan_now(self, *, reason: str = "manual", blocking: bool = False) -> list[dict[str, Any]]:
        acquired = (
            self._scan_lock.acquire(blocking=True, timeout=15.0)
            if blocking
            else self._scan_lock.acquire(blocking=False)
        )
        if not acquired:
            if reason in {"manual", "nas_mount", "nas_unmount"}:
                self._pending_rescan = True
            with self._lock:
                return list(self._catalog_list)
        self._scanning = True
        try:
            cur_reason = reason
            last_movies: list[dict[str, Any]] = []
            while True:
                self._pending_rescan = False
                last_movies = self._run_single_scan_pass(reason=cur_reason)
                if not self._pending_rescan:
                    break
                cur_reason = "follow_up"
            return last_movies
        finally:
            with self._lock:
                self._scanning = False
                self._scan_status["scanning"] = False
                self._scan_status["phase"] = "idle"
            self._scan_lock.release()

    def _run_single_scan_pass(self, *, reason: str = "manual") -> list[dict[str, Any]]:
        with self._lock:
            self._scan_status["scanning"] = True
            self._scan_status["phase"] = "discovering"
            self._scan_status["processed"] = 0
            self._scan_status["total"] = 0
            self._scan_status["last_reason"] = reason
            prev_by_path: dict[str, dict[str, Any]] = {
                str(m.get("path") or ""): dict(m)
                for m in (self._raw_scanned_movies or self._catalog_list)
                if isinstance(m, dict) and m.get("path")
            }
            prev_uids_sig = tuple(
                (str(m.get("uid") or ""), int(m.get("mtime") or 0), str(m.get("title") or ""))
                for m in self._catalog_list
            )

        discovered: list[tuple[str, Path, Path]] = []
        rar_candidates: list[Path] = []
        seen_resolved: set[str] = set()

        for source_kind, root_dir in self.get_allowed_roots():
            if not _safe_is_dir(root_dir):
                continue
            try:
                resolved_root = root_dir.resolve(strict=True)
                self._walk_movie_tree(
                    source_kind,
                    resolved_root,
                    resolved_root,
                    discovered,
                    seen_resolved,
                    rar_out=rar_candidates,
                )
            except OSError as exc:
                logger.warning("Hopper over utilgjengelig filmmappe %s under skanning: %s", root_dir, exc)
                continue

        total_disc = len(discovered)
        discovered_paths_set = {str(mp) for _, _, mp in discovered}
        with self._lock:
            self._scan_status["phase"] = "probing"
            self._scan_status["total"] = total_disc
            self._scan_status["processed"] = 0

        movies: list[dict[str, Any]] = []
        needs_enrichment: list[dict[str, Any]] = []
        online_ok = bool(self.get_config().get("online_posters_enabled"))
        force_meta_retry = reason == "manual"

        # Del opp i hurtig-treff fra cache vs. nye filer som krever ffprobe (kjøres 4x parallelt!)
        to_probe: list[tuple[int, str, Path, Path]] = []
        ordered_entries: list[dict[str, Any] | None] = [None] * total_disc

        for idx0, (source_kind, root_dir, media_path) in enumerate(discovered):
            try:
                prev_cand = None if force_meta_retry else prev_by_path.get(str(media_path))
                if prev_cand is not None and not prev_cand.get("is_dvd_folder"):
                    st_fast = media_path.stat()
                    fast_parsed = parse_movie_filename(media_path, root_dir)
                    is_unupgraded_dvd_img = (
                        media_path.suffix.lower() in DVD_IMAGE_EXTS
                        and (not prev_cand.get("is_dvd_image") or int(prev_cand.get("duration_sec") or 0) <= 0)
                    )
                    parsed_changed = (
                        fast_parsed["title"] != prev_cand.get("title")
                        or fast_parsed["clean_name"] != prev_cand.get("clean_name")
                        or (fast_parsed["year"] and fast_parsed["year"] != prev_cand.get("year"))
                    )
                    if (
                        not is_unupgraded_dvd_img
                        and not parsed_changed
                        and int(prev_cand.get("size_bytes") or -1) == int(st_fast.st_size)
                        and int(prev_cand.get("mtime") or -1) == int(st_fast.st_mtime)
                    ):
                        fast_entry = dict(prev_cand)
                        uid_fast = str(fast_entry.get("uid") or "")
                        if uid_fast:
                            fast_entry["has_poster"] = (self.posters_dir / f"{uid_fast}.jpg").is_file()
                        self._apply_cached_metadata_to_entry(fast_entry)
                        ordered_entries[idx0] = fast_entry
                        continue
            except OSError:
                continue
            to_probe.append((idx0, source_kind, root_dir, media_path))

        already_cached_cnt = sum(1 for e in ordered_entries if e is not None)
        with self._lock:
            self._scan_status["processed"] = already_cached_cnt

        if to_probe:
            workers = 1 if self.is_simulator else min(2, len(to_probe))
            newly_done = 0

            def _probe_one(item_tup: tuple[int, str, Path, Path]) -> tuple[int, dict[str, Any] | None]:
                i0, sk, rd, mp = item_tup
                try:
                    adaptive_scan_pace_sleep(is_simulator=self.is_simulator)
                    return i0, self._build_movie_entry(sk, rd, mp)
                except OSError:
                    return i0, None

            with concurrent.futures.ThreadPoolExecutor(max_workers=workers, thread_name_prefix="mv-probe") as pool:
                for i0, built_entry in pool.map(_probe_one, to_probe):
                    ordered_entries[i0] = built_entry
                    newly_done += 1
                    with self._lock:
                        self._scan_status["processed"] = already_cached_cnt + newly_done

                    # Progresiv publisering hvert 25. nye element UTEN å vekke alle SSE-klienter midt i skanningen
                    if not self.is_simulator and newly_done % 25 == 0:
                        partial_list: list[dict[str, Any]] = []
                        built_paths: set[str] = set()
                        for e_part in ordered_entries:
                            if e_part is not None:
                                partial_list.append(e_part)
                                built_paths.add(str(e_part.get("path") or ""))
                        for p_old, m_old in prev_by_path.items():
                            if p_old in discovered_paths_set and p_old not in built_paths:
                                partial_list.append(m_old)
                        if partial_list:
                            self._apply_scanned_movies(partial_list, last_scan_ts=time.time())
                            if newly_done % 75 == 0:
                                self._save_index_cache()

        for built in ordered_entries:
            if built is not None:
                movies.append(built)
                if (not built.get("has_poster")) or (
                    online_ok and self._should_try_online_meta(built, force_retry=force_meta_retry)
                ):
                    needs_enrichment.append(built)

        if not prev_by_path or reason in {"movie_delete", "movie_move", "nas_unmount"}:
            movies = [m for m in movies if _safe_exists(Path(str(m.get("path") or "")))]

        movies.sort(
            key=lambda m: (
                str(m.get("series_title") or m.get("title") or "").lower(),
                int(m.get("season_num") or 0),
                int(m.get("episode_num") or 0),
                int(m.get("year") or 0),
            )
        )
        new_uids_sig = tuple(
            (str(m.get("uid") or ""), int(m.get("mtime") or 0), str(m.get("title") or ""))
            for m in movies
        )
        now_ts = time.time()
        self._apply_scanned_movies(movies, last_scan_ts=now_ts)
        with self._lock:
            self._scan_status["last_scan_ts"] = int(now_ts)
            self._scan_status["movies_count"] = len(self._catalog_list)
            self._scan_status["series_count"] = len(self._series_list)
        self._save_index_cache()
        if new_uids_sig != prev_uids_sig or reason in {"manual", "nas_mount", "follow_up"}:
            self._notify_state_changed()

        enrich_targets = self._collect_enrichment_candidates(force_retry=force_meta_retry)
        if enrich_targets and not self._enrich_lock.locked():
            threading.Thread(
                target=self._enrich_metadata_and_posters_worker,
                args=(enrich_targets,),
                name="movie-posters",
                daemon=True,
            ).start()

        if rar_candidates and not self.is_simulator:
            threading.Thread(
                target=self._unpack_rar_archives_worker,
                args=(list(rar_candidates),),
                name="movie-rar-unpack",
                daemon=True,
            ).start()

        with self._lock:
            return list(self._catalog_list)

    def _walk_movie_tree(
        self,
        source_kind: str,
        root_dir: Path,
        cur_dir: Path,
        out: list[tuple[str, Path, Path]],
        seen: set[str],
        depth: int = 0,
        rar_out: list[Path] | None = None,
    ) -> None:
        if depth > 7:
            return
        try:
            entries = sorted(cur_dir.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            return

        # Sjekk om cur_dir selv er en DVD-mappe (inneholder VIDEO_TS.IFO eller VIDEO_TS/VIDEO_TS.IFO)
        if _safe_is_file(cur_dir / "VIDEO_TS.IFO") or _safe_is_file(cur_dir / "video_ts.ifo"):
            r_str = str(cur_dir)
            if r_str not in seen:
                seen.add(r_str)
                out.append((source_kind, root_dir, cur_dir))
            return
        vts_sub = cur_dir / "VIDEO_TS"
        if _safe_is_dir(vts_sub) and (_safe_is_file(vts_sub / "VIDEO_TS.IFO") or _safe_is_file(vts_sub / "video_ts.ifo")):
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
                is_d = resolved_item.is_dir()
                is_f = (not is_d) and resolved_item.is_file()
            except OSError:
                continue

            if is_d:
                if name_low in {
                    "subs",
                    "subtitles",
                    "undertekster",
                    "sample",
                    "extras",
                    "featurettes",
                    "lydbøker",
                    "lydboker",
                    "audiobooks",
                    "podcasts",
                }:
                    continue
                self._walk_movie_tree(
                    source_kind,
                    root_dir,
                    resolved_item,
                    out,
                    seen,
                    depth + 1,
                    rar_out=rar_out,
                )
            elif is_f and resolved_item.suffix.lower() in MOVIE_EXTS:
                if _VTS_CHUNK_RE.match(name_low) and name_low.endswith("_0.vob"):
                    continue
                if resolved_item.suffix.lower() == ".img" and not is_optical_disc_image(resolved_item):
                    continue
                local_videos.append(resolved_item)

        if not local_videos and rar_out is not None and cur_dir != root_dir:
            rar_cand = self._discover_rar_archive_in_dir(entries, root_dir)
            if rar_cand is not None:
                rar_out.append(rar_cand)

        has_large_main = False
        for p in local_videos:
            try:
                if p.stat().st_size > 150 * 1024 * 1024:
                    has_large_main = True
                    break
            except OSError:
                continue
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
        nfo_meta = self._read_local_nfo_metadata(media_path)

        v_codec = str(probe.get("video_codec") or "").lower()
        v_level = int(probe.get("video_level") or 0)
        a_tracks = list(probe.get("audio_tracks") or [])
        first_acodec = str(a_tracks[0].get("codec") or "").lower() if a_tracks else ""
        first_achannels = int(a_tracks[0].get("channels") or 2) if a_tracks else 2
        pix_fmt = str(probe.get("pix_fmt") or "").lower()
        ext_low = "" if media_path.is_dir() else media_path.suffix.lower()
        browser_direct_ok = bool(
            not media_path.is_dir()
            and ext_low in {".mp4", ".m4v"}
            and v_codec == "h264"
            and (v_level <= 0 or v_level <= 42)
            and pix_fmt in {"yuv420p", "yuvj420p", ""}
            and (not first_acodec or (first_acodec in {"aac", "mp3"} and first_achannels <= 2))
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

        is_dvd_img = bool((not media_path.is_dir()) and ext_low in DVD_IMAGE_EXTS)
        entry = {
            "uid": uid,
            "source_kind": kind_prefix,
            "path": str(media_path),
            "rel_path": rel_str,
            "is_dvd_folder": media_path.is_dir(),
            "is_dvd_image": is_dvd_img,
            "dvd_main_title": max(1, int(probe.get("dvd_main_title") or 1)),
            "size_bytes": int(st.st_size),
            "mtime": int(st.st_mtime),
            "title": parsed["title"],
            "clean_name": parsed["clean_name"],
            "year": parsed["year"] or nfo_meta.get("year"),
            "is_series": parsed["is_series"],
            "series_key": parsed["series_key"],
            "series_title": parsed["series_title"],
            "season_num": parsed["season_num"],
            "episode_num": parsed["episode_num"],
            "episode_title": parsed["episode_title"],
            "collection_hint": parsed.get("collection_hint", ""),
            "format_badge": parsed["format_badge"],
            "quality_badge": q_badge,
            "duration_sec": int(probe.get("duration_sec") or 0),
            "video_codec": v_codec,
            "video_level": v_level,
            "pix_fmt": pix_fmt,
            "width": int(probe.get("width") or 0),
            "height": height,
            "audio_tracks": a_tracks,
            "subtitle_tracks": all_subs,
            "chapters": list(probe.get("chapters") or []),
            "browser_direct_ok": browser_direct_ok,
            "has_poster": poster_file.is_file(),
            "description": str(nfo_meta.get("description") or probe.get("container_description") or "").strip(),
            "starring": str(nfo_meta.get("starring") or "").strip(),
            "director": str(nfo_meta.get("director") or "").strip(),
            "genre": str(nfo_meta.get("genre") or "").strip(),
            "imdb_id": str(nfo_meta.get("imdb_id") or "").strip(),
            "official_title": str(nfo_meta.get("official_title") or "").strip(),
        }
        self._apply_cached_metadata_to_entry(entry)
        return entry

    def _probe_media_cached(self, media_path: Path, size: int, mtime_ns: int) -> dict[str, Any]:
        cache_key = str(media_path)
        is_dvd_src = media_path.is_dir() or media_path.suffix.lower() in DVD_IMAGE_EXTS
        sig = f"{size}:{mtime_ns}:dvdv2" if is_dvd_src else f"{size}:{mtime_ns}"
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
        is_dvd_src = media_path.is_dir() or media_path.suffix.lower() in DVD_IMAGE_EXTS
        dvd_main_title = 1
        lsdvd_dur = 0
        if is_dvd_src:
            lsdvd_bin = shutil.which("lsdvd")
            if lsdvd_bin:
                try:
                    ls_res = subprocess.run(
                        [lsdvd_bin, str(media_path)],
                        capture_output=True,
                        text=True,
                        timeout=12.0,
                        check=False,
                    )
                    ls_parsed = self.parse_lsdvd_output(ls_res.stdout)
                    if ls_parsed:
                        dvd_main_title = max(1, int(ls_parsed.get("main_title_num") or 1))
                        lsdvd_dur = max(0, int(ls_parsed.get("main_duration_sec") or 0))
                except (OSError, subprocess.SubprocessError):
                    pass

        ffprobe_bin = shutil.which("ffprobe")
        if not ffprobe_bin:
            return {
                "duration_sec": lsdvd_dur,
                "dvd_main_title": dvd_main_title,
                "video_codec": "mpeg2video" if is_dvd_src and lsdvd_dur else "",
                "pix_fmt": "",
                "width": 0,
                "height": 0,
                "audio_tracks": [],
                "embedded_subtitles": [],
                "chapters": [],
            }

        def _build_ffprobe_cmd(fast_header: bool) -> list[str]:
            c = [
                ffprobe_bin,
                "-v",
                "quiet",
            ]
            if fast_header and not is_dvd_src:
                c.extend(["-probesize", "1M", "-analyzeduration", "1500k"])
            c.extend(
                [
                    "-print_format",
                    "json",
                    "-show_format",
                    "-show_streams",
                    "-show_chapters",
                ]
            )
            if is_dvd_src:
                c.extend(["-f", "dvdvideo", "-title", str(dvd_main_title), str(media_path)])
            else:
                c.append(str(media_path))
            return c

        data: dict[str, Any] = {}
        preexec = None if (self.is_simulator or os.name != "posix") else low_priority_subprocess_preexec
        for fast_hdr in ((True, False) if not is_dvd_src else (False,)):
            try:
                with throttled_media_probe_slot(is_simulator=self.is_simulator):
                    res = subprocess.run(
                        _build_ffprobe_cmd(fast_hdr),
                        capture_output=True,
                        text=True,
                        timeout=16.0,
                        check=False,
                        preexec_fn=preexec,
                    )
                parsed_d = json.loads(res.stdout or "{}") if res.returncode == 0 else {}
                if isinstance(parsed_d, dict) and (parsed_d.get("streams") or parsed_d.get("format")):
                    data = parsed_d
                    if any(
                        isinstance(s, dict) and str(s.get("codec_type") or "").lower() == "video"
                        for s in (parsed_d.get("streams") or [])
                    ):
                        break
            except (OSError, subprocess.SubprocessError, ValueError):
                data = {}

        fmt = data.get("format") or {}
        fmt_tags = fmt.get("tags") if isinstance(fmt.get("tags"), dict) else {}
        container_description = ""
        for tkey in ("synopsis", "SYNOPSIS", "description", "DESCRIPTION", "comment", "COMMENT"):
            raw_desc = str(fmt_tags.get(tkey) or "").strip()
            if len(raw_desc) >= 32 and not _SPAM_CONTAINER_COMMENT_RE.search(raw_desc):
                container_description = _truncate_synopsis_cleanly(raw_desc, max_chars=560)
                break
        try:
            duration_sec = max(0, int(round(float(fmt.get("duration") or 0.0))))
        except (TypeError, ValueError):
            duration_sec = 0

        v_codec = ""
        v_level = 0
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
                try:
                    v_level = max(0, int(stream.get("level") or 0))
                except (TypeError, ValueError):
                    v_level = 0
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
                        "stream_id": str(stream.get("id") or "").strip().lower(),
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
                            "stream_id": str(stream.get("id") or "").strip().lower(),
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

        if not duration_sec and lsdvd_dur > 0:
            duration_sec = lsdvd_dur
        if not duration_sec:
            for stream in data.get("streams") or []:
                if isinstance(stream, dict) and stream.get("duration"):
                    try:
                        duration_sec = max(duration_sec, int(round(float(stream["duration"]))))
                    except (TypeError, ValueError):
                        pass

        return {
            "duration_sec": duration_sec,
            "dvd_main_title": dvd_main_title,
            "video_codec": v_codec,
            "video_level": v_level,
            "pix_fmt": pix_fmt,
            "width": width,
            "height": height,
            "audio_tracks": audio_tracks,
            "embedded_subtitles": embedded_subs,
            "chapters": chapters,
            "container_description": container_description,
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
            is_idx_bmp = sub_p.suffix.lower() == ".idx"
            rem = sub_p.stem[len(stem) :].strip("._- ")
            lang_h = _human_lang(rem) if rem else ""
            suf_lbl = "VobSub" if is_idx_bmp else sub_p.suffix.lower()
            label = f"{lang_h or 'Ekstern'} ({suf_lbl})"
            if rem and not lang_h:
                label = f"{rem[:24]} ({suf_lbl})"
            out.append(
                {
                    "key": f"ext_{idx}",
                    "kind": "external",
                    "path": str(sub_p),
                    "codec": "vobsub" if is_idx_bmp else sub_p.suffix.lower().lstrip("."),
                    "lang": rem.lower()[:8] or "und",
                    "label": label,
                    "is_bitmap": is_idx_bmp,
                }
            )
        return out

    @staticmethod
    def _discover_rar_archive_in_dir(entries: list[Path], root_dir: Path) -> Path | None:
        """Finner primær .rar-fil i en filmmappe uten utpakket video (hopper over pågående nedlastinger)."""
        rars: list[Path] = []
        for item in entries:
            if item.name.startswith("."):
                if item.name.endswith(".midio_unpack"):
                    return None
                continue
            low = item.name.lower()
            if low.endswith((".part", ".crdownload", ".partial", ".tmp", ".midio_unpack")):
                return None
            if item.suffix.lower() != ".rar":
                continue
            try:
                res_p = item.resolve(strict=True)
                if res_p.is_file() and res_p.is_relative_to(root_dir):
                    rars.append(res_p)
            except OSError:
                continue
        if not rars:
            return None
        part_rars = [(p, _RAR_PART_NUM_RE.search(p.name)) for p in rars]
        if any(m is not None for _, m in part_rars):
            for p, m in part_rars:
                if m is not None and int(m.group(1)) == 1:
                    return p
            return None
        return rars[0]

    def unpack_rar_archive(self, rar_path: Path) -> list[Path]:
        """Pakker trygt ut videofiler fra en scene-RAR-mappe uten sti-traversering og uten å røre originalarkivene."""
        sevenz_bin = shutil.which("7z") or shutil.which("7za")
        if not sevenz_bin or not _safe_is_file(rar_path) or not self.is_safe_media_path(rar_path):
            return []
        rar_dir = rar_path.parent
        if not os.access(rar_dir, os.W_OK):
            return []
        try:
            st_rar = rar_path.stat()
            rar_sig = f"{rar_path}:{st_rar.st_size}:{st_rar.st_mtime_ns}"
        except OSError:
            return []
        if rar_sig in self._failed_rar_sigs:
            return []

        try:
            res = subprocess.run(
                [sevenz_bin, "l", "-slt", str(rar_path)],
                capture_output=True,
                text=True,
                timeout=20.0,
                check=False,
            )
            if res.returncode != 0:
                self._failed_rar_sigs.add(rar_sig)
                return []
        except (OSError, subprocess.SubprocessError):
            return []

        allowed_exts = (MOVIE_EXTS | SUBTITLE_EXTS | {".sub"}) - {".vob"}
        raw_items: list[tuple[str, str, int]] = []
        cur_block: dict[str, str] = {}
        in_entries = False
        for raw_ln in (res.stdout or "").splitlines() + [""]:
            ln = raw_ln.strip()
            if ln.startswith("----------"):
                in_entries = True
                cur_block = {}
                continue
            if not in_entries:
                continue
            if not ln:
                if cur_block.get("Path") and cur_block.get("Folder") != "+":
                    if cur_block.get("Encrypted") == "+":
                        self._failed_rar_sigs.add(rar_sig)
                        return []
                    int_p = cur_block["Path"]
                    base_name = Path(int_p.replace("\\", "/")).name.strip()
                    ext_low = Path(base_name).suffix.lower()
                    try:
                        sz = max(0, int(cur_block.get("Size") or 0))
                    except ValueError:
                        sz = 0
                    if (
                        base_name
                        and not base_name.startswith(".")
                        and "/" not in base_name
                        and "\\" not in base_name
                        and not _UNSAFE_FILENAME_RE.search(base_name)
                        and ext_low in allowed_exts
                    ):
                        stem_low = Path(base_name).stem.lower()
                        if not (ext_low in MOVIE_EXTS and "sample" in stem_low and sz < 90 * 1024 * 1024):
                            raw_items.append((int_p, base_name, sz))
                cur_block = {}
                continue
            if "=" in ln:
                k, v = ln.split("=", 1)
                cur_block[k.strip()] = v.strip()

        has_movie = any(Path(b).suffix.lower() in MOVIE_EXTS for _, b, _ in raw_items)
        if not raw_items or not has_movie:
            self._failed_rar_sigs.add(rar_sig)
            return []

        pending_items = [(ip, bn, sz) for ip, bn, sz in raw_items if not (rar_dir / bn).exists()]
        if not pending_items:
            return []

        need_bytes = sum(sz for _, _, sz in pending_items)
        reserve_b = 1024 * 1024 if self.is_simulator else 512 * 1024 * 1024
        try:
            if shutil.disk_usage(rar_dir).free < need_bytes + reserve_b:
                logger.warning("For lite ledig plass til å pakke ut RAR-arkiv %s", rar_path)
                self._failed_rar_sigs.add(rar_sig)
                return []
        except OSError:
            return []

        extracted: list[Path] = []
        nice_pfx = ["nice", "-n", "15"] if shutil.which("nice") else []
        for internal_path, safe_name, expected_sz in pending_items:
            if self._stop_ev.is_set():
                break
            dest_file = rar_dir / safe_name
            if dest_file.exists():
                continue
            tmp_part = rar_dir / f".{safe_name}.midio_unpack"
            proc: subprocess.Popen[bytes] | None = None
            ok_extract = False
            try:
                tmp_part.unlink(missing_ok=True)
                proc = subprocess.Popen(
                    [*nice_pfx, sevenz_bin, "e", "-y", "-so", str(rar_path), internal_path],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                )
                written = 0
                with tmp_part.open("wb") as f_out:
                    assert proc.stdout is not None
                    while not self._stop_ev.is_set():
                        chunk = proc.stdout.read(1024 * 1024)
                        if not chunk:
                            break
                        f_out.write(chunk)
                        written += len(chunk)
                    f_out.flush()
                    os.fsync(f_out.fileno())
                if self._stop_ev.is_set() and proc.poll() is None:
                    proc.terminate()
                rc = proc.wait(timeout=15.0)
                if rc == 0 and written > 0 and (expected_sz <= 0 or written == expected_sz):
                    if Path(safe_name).suffix.lower() == ".img" and not is_optical_disc_image(tmp_part):
                        tmp_part.unlink(missing_ok=True)
                        self._failed_rar_sigs.add(rar_sig)
                        continue
                    os.replace(tmp_part, dest_file)
                    extracted.append(dest_file)
                    ok_extract = True
                else:
                    logger.warning("RAR-utpakking av %s feilet (rc=%s, skrevet=%s/%s)", rar_path.name, rc, written, expected_sz)
                    self._failed_rar_sigs.add(rar_sig)
            except (OSError, subprocess.SubprocessError) as exc:
                logger.warning("RAR-utpakking av %s feilet: %s", rar_path.name, exc)
                self._failed_rar_sigs.add(rar_sig)
            finally:
                if proc is not None:
                    if proc.poll() is None:
                        try:
                            proc.terminate()
                            proc.wait(timeout=2.0)
                        except (OSError, subprocess.SubprocessError):
                            try:
                                proc.kill()
                            except OSError:
                                pass
                    for pipe_s in (proc.stdout, proc.stderr):
                        if pipe_s is not None:
                            try:
                                pipe_s.close()
                            except OSError:
                                pass
                if not ok_extract:
                    try:
                        tmp_part.unlink(missing_ok=True)
                    except OSError:
                        pass
        return extracted

    def _unpack_rar_archives_worker(self, rar_paths: list[Path]) -> None:
        if not self._rar_unpack_lock.acquire(blocking=False):
            return
        try:
            for rar_p in rar_paths:
                if self._wait_if_playback_busy():
                    break
                unpacked = self.unpack_rar_archive(rar_p)
                if any(p.suffix.lower() in MOVIE_EXTS for p in unpacked):
                    logger.info("Pakket automatisk ut RAR-film i %s: %s", rar_p.parent.name, [p.name for p in unpacked])
                    self.start_background_scan(force=True, reason="rar_unpacked")
        finally:
            self._rar_unpack_lock.release()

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

    def _read_local_nfo_metadata(self, media_path: Path) -> dict[str, Any]:
        """Leser eventuell lokal Kodi/Jellyfin/Plex .nfo-fil uten ekstern XML-entitetsekspansjon (XXE-sikker)."""
        search_dir = media_path if media_path.is_dir() else media_path.parent
        candidates: list[Path] = []
        if not media_path.is_dir():
            candidates.append(search_dir / f"{media_path.stem}.nfo")
        if search_dir not in {self.local_root, self.nas_root, *self.extra_roots}:
            candidates.append(search_dir / "movie.nfo")

        for cand in candidates:
            if not cand.is_file() or not self.is_safe_media_path(cand):
                continue
            try:
                raw_txt = _decode_subtitle_bytes(cand.read_bytes()[:131_072])
            except OSError:
                continue

            def _tag(name: str) -> str:
                m = re.search(rf"<{name}(?:\s[^>]*)?>(.*?)</{name}>", raw_txt, flags=re.S | re.I)
                if not m:
                    return ""
                val = re.sub(r"<[^>]+>", " ", html.unescape(m.group(1)))
                return re.sub(r"\s+", " ", val).strip()

            plot = _tag("plot") or _tag("outline") or _tag("biography")
            genres = [
                re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", g))).strip()
                for g in re.findall(r"<genre(?:\s[^>]*)?>(.*?)</genre>", raw_txt, flags=re.S | re.I)
            ]
            actors = [
                re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", a))).strip()
                for a in re.findall(r"<actor\b[^>]*>.*?<name>(.*?)</name>.*?</actor>", raw_txt, flags=re.S | re.I)
            ]
            m_tt = re.search(r"\b(tt\d{6,10})\b", raw_txt)
            yr_str = _tag("year")
            out: dict[str, Any] = {}
            if plot:
                out["description"] = _truncate_synopsis_cleanly(plot, max_chars=560)
            if actors:
                out["starring"] = ", ".join([a for a in actors if a][:4])[:140]
            director = _tag("director")
            if director:
                out["director"] = director[:100]
            if genres:
                out["genre"] = ", ".join([g for g in genres if g][:3])[:90]
            if m_tt:
                out["imdb_id"] = m_tt.group(1)
            off_t = _tag("title")
            if off_t:
                out["official_title"] = off_t[:160]
            if yr_str.isdigit() and 1900 <= int(yr_str) <= 2099:
                out["year"] = int(yr_str)
            if out:
                return out
        return {}

    def _generate_posters_worker(self, entries: list[dict[str, Any]]) -> None:
        self._enrich_metadata_and_posters_worker(entries)

    def _wait_if_playback_busy(self) -> bool:
        """Gir vikeplikt under aktiv TV-film, DVD-avspilling eller pågående katalogskanning."""
        wait_loops = 0
        while (
            not self._stop_ev.is_set()
            and (self._tv_movie_playing or self.is_dvd_drive_busy() or self._scanning)
            and wait_loops < 600
        ):
            wait_loops += 1
            if self._stop_ev.wait(2.0):
                break
        return self._stop_ev.is_set()

    def _enrich_metadata_and_posters_worker(self, entries: list[dict[str, Any]]) -> None:
        if not self._enrich_lock.acquire(blocking=True, timeout=60.0):
            return
        try:
            ffmpeg_bin = shutil.which("ffmpeg")
            online_ok = bool(self.get_config().get("online_posters_enabled"))
            updated_any = False
            series_meta_updated = False

            # Steg 1 + inkrementell Steg 2: Hent IMDb-forslag, plakater og Wikidata/Wikipedia-omtaler fortløpende i bolker á 15
            # (slik at IMDb-treff vises og lagres umiddelbart underveis uten å vente på 500+ FFmpeg SMB-bilder, og TV-serier deler serieplakaten)
            pending_wiki: list[tuple[dict[str, Any], dict[str, Any]]] = []
            lookup_memo: dict[tuple[str, int | None, bool], dict[str, Any] | None] = {}
            series_poster_bytes: dict[str, bytes] = {}
            deferred_ffmpeg_posters: list[tuple[dict[str, Any], Path]] = []

            def _flush_pending_wiki_batch(chunk: list[tuple[dict[str, Any], dict[str, Any]]]) -> None:
                nonlocal updated_any, series_meta_updated
                if not chunk:
                    return
                tt_ids = [
                    str(hit.get("imdb_id") or "")
                    for _, hit in chunk
                    if _IMDB_ID_RE.match(str(hit.get("imdb_id") or ""))
                ]
                wiki_by_tt = self._batch_fetch_wikidata_wikipedia_metadata(tt_ids) if tt_ids else {}
                batch_changed = False
                now_int = int(time.time())
                for ent_item, hit in chunk:
                    e_uid = str(ent_item.get("uid") or "")
                    e_ser = bool(ent_item.get("is_series"))
                    e_skey = str(ent_item.get("series_key") or "").strip() if e_ser else ""
                    tt = str(hit.get("imdb_id") or "").strip()
                    w_info = wiki_by_tt.get(tt) or {}
                    rec = {
                        "schema_ver": _META_SCHEMA_VERSION,
                        "imdb_id": tt,
                        "official_title": str(hit.get("title") or "").strip()[:160],
                        "year": hit.get("year"),
                        "starring": str(hit.get("starring") or "").strip()[:140],
                        "director": str(w_info.get("director") or hit.get("director") or "").strip()[:100],
                        "genre": str(w_info.get("genre") or hit.get("genre") or "").strip()[:90],
                        "description": str(w_info.get("description") or hit.get("description") or "").strip()[:600],
                        "desc_lang": str(w_info.get("desc_lang") or ""),
                        "checked_at": now_int,
                    }
                    base_title = str(
                        (ent_item.get("series_title") if e_ser else None)
                        or ent_item.get("clean_name")
                        or ent_item.get("title")
                        or ""
                    ).strip()
                    yr_val = ent_item.get("year") or rec.get("year")
                    yr_int = int(yr_val) if isinstance(yr_val, int) or str(yr_val or "").isdigit() else None
                    with self._lock:
                        if e_ser and e_skey:
                            self._meta_cache[f"series::{e_skey}"] = rec
                            if base_title:
                                self._meta_cache[f"series::{_fold_title_for_matching(base_title)}"] = rec
                            for raw_m in self._raw_scanned_movies:
                                if raw_m.get("is_series") and str(raw_m.get("series_key") or "") == e_skey:
                                    if self._apply_cached_metadata_to_entry(raw_m):
                                        batch_changed = True
                                        series_meta_updated = True
                        else:
                            self._meta_cache[_movie_meta_cache_key(base_title, yr_int)] = rec
                            self._meta_cache[_movie_meta_cache_key(base_title, None)] = rec
                            live_mov = self._movies_by_uid.get(e_uid)
                            if live_mov is not None:
                                if self._apply_cached_metadata_to_entry(live_mov):
                                    batch_changed = True
                            for raw_m in self._raw_scanned_movies:
                                if str(raw_m.get("uid") or "") == e_uid:
                                    self._apply_cached_metadata_to_entry(raw_m)
                                    if not raw_m.get("year") and str(rec.get("year") or "").isdigit():
                                        raw_m["year"] = int(rec["year"])
                self._save_meta_cache()
                if batch_changed:
                    updated_any = True
                    if series_meta_updated and self._raw_scanned_movies:
                        self._apply_scanned_movies(list(self._raw_scanned_movies), last_scan_ts=self._last_scan_ts)
                        series_meta_updated = False
                    self._save_index_cache()
                    self._notify_state_changed()

            # Prioriter unike TV-serier (1 oppslag per serie) + frittstående filmer først
            seen_series_for_order: set[str] = set()
            prioritized_entries: list[dict[str, Any]] = []
            secondary_series_eps: list[dict[str, Any]] = []
            for e_raw in entries:
                if e_raw.get("is_series"):
                    sk_ord = str(e_raw.get("series_key") or "")
                    if sk_ord and sk_ord not in seen_series_for_order:
                        seen_series_for_order.add(sk_ord)
                        prioritized_entries.append(e_raw)
                    else:
                        secondary_series_eps.append(e_raw)
                else:
                    prioritized_entries.append(e_raw)

            for idx_e, entry in enumerate([*prioritized_entries, *secondary_series_eps]):
                if self._wait_if_playback_busy():
                    break
                if idx_e > 0 and idx_e % 25 == 0 and not self.is_simulator:
                    if self._stop_ev.wait(0.2):
                        break
                uid = str(entry.get("uid") or "")
                if not uid:
                    continue
                is_ser = bool(entry.get("is_series"))
                s_key = str(entry.get("series_key") or "").strip() if is_ser else ""
                with self._lock:
                    live_cur = self._movies_by_uid.get(uid)
                    cur_desc = str((live_cur or entry).get("description") or "").strip()
                    cur_imdb = str((live_cur or entry).get("imdb_id") or "").strip()
                poster_file = self.posters_dir / f"{uid}.jpg"
                need_poster = not poster_file.is_file()
                need_meta = online_ok and (not cur_desc or not cur_imdb)
                if is_ser and need_poster and s_key and s_key in series_poster_bytes:
                    try:
                        tmp = poster_file.with_suffix(".dl.tmp")
                        tmp.write_bytes(series_poster_bytes[s_key])
                        tmp.replace(poster_file)
                        self._mark_poster_ready(uid)
                        need_poster = False
                        updated_any = True
                    except OSError:
                        pass
                if is_ser and online_ok:
                    s_cached = self._lookup_cached_meta_record(entry)
                    if s_cached and (s_cached.get("imdb_id") or s_cached.get("description")):
                        need_meta = False
                    elif s_cached and (time.time() - int(s_cached.get("checked_at") or 0)) <= 7 * 86400:
                        need_meta = False

                if not need_poster and not need_meta:
                    continue

                if online_ok and (need_meta or need_poster):
                    title = str(
                        (entry.get("series_title") if is_ser else None)
                        or entry.get("clean_name")
                        or entry.get("title")
                        or ""
                    ).strip()
                    year_val = entry.get("year")
                    yr_int = int(year_val) if isinstance(year_val, int) or str(year_val or "").isdigit() else None
                    memo_key = (_normalize_movie_lookup_title(title).lower(), yr_int, is_ser)
                    if memo_key in lookup_memo and (not need_poster or (lookup_memo[memo_key] or {}).get("image_bytes") is not None):
                        imdb_hit = lookup_memo[memo_key]
                    else:
                        if is_ser:
                            imdb_hit = self._lookup_online_movie_metadata(
                                title,
                                year=yr_int,
                                need_image=need_poster,
                                need_description=False,
                                want_series=True,
                            )
                        else:
                            # Bevar eksakt signatur for eksisterende filmkall og enhetstester
                            col_hint = str(entry.get("collection_hint") or "").strip()
                            if col_hint:
                                imdb_hit = self._lookup_online_movie_metadata(
                                    title,
                                    year=yr_int,
                                    need_image=need_poster,
                                    need_description=False,
                                    collection_hint=col_hint,
                                )
                            else:
                                imdb_hit = self._lookup_online_movie_metadata(
                                    title,
                                    year=yr_int,
                                    need_image=need_poster,
                                    need_description=False,
                                )
                        lookup_memo[memo_key] = imdb_hit
                    if imdb_hit:
                        img_b = imdb_hit.get("image_bytes") or b""
                        if is_ser and s_key and img_b:
                            series_poster_bytes[s_key] = img_b
                        if need_poster and img_b:
                            try:
                                tmp = poster_file.with_suffix(".dl.tmp")
                                tmp.write_bytes(img_b)
                                tmp.replace(poster_file)
                                self._mark_poster_ready(uid)
                                need_poster = False
                                updated_any = True
                                if is_ser:
                                    series_meta_updated = True
                            except OSError:
                                pass
                        if need_meta:
                            pending_wiki.append((entry, imdb_hit))
                            if len(pending_wiki) >= 15:
                                _flush_pending_wiki_batch(pending_wiki)
                                pending_wiki = []
                    elif need_meta:
                        neg_rec = {"checked_at": int(time.time()), "schema_ver": _META_SCHEMA_VERSION}
                        with self._lock:
                            if is_ser and s_key:
                                self._meta_cache[f"series::{s_key}"] = neg_rec
                            else:
                                self._meta_cache[_movie_meta_cache_key(title, yr_int)] = neg_rec

                if need_poster and ffmpeg_bin and not is_ser:
                    deferred_ffmpeg_posters.append((entry, poster_file))

            if pending_wiki:
                _flush_pending_wiki_batch(pending_wiki)
                pending_wiki = []

            # Steg 3: FFmpeg-bildeutsnitt (~15 % inn i filmen) til slutt kun for filmer som ikke fantes på IMDb/iTunes
            for entry, poster_file in deferred_ffmpeg_posters:
                if poster_file.is_file():
                    continue
                if self._wait_if_playback_busy():
                    break
                dur = int(entry.get("duration_sec") or 0)
                seek_t = min(max(2, int(dur * 0.15)), 180) if dur > 12 else 0
                src = str(entry.get("path") or "")
                is_dvd_src = bool(
                    entry.get("is_dvd_folder")
                    or entry.get("is_dvd_image")
                    or src.lower().endswith((".iso", ".img"))
                )
                if src:
                    tmp_jpg = poster_file.with_suffix(".tmp.jpg")
                    cmd = [
                        ffmpeg_bin,
                        "-nostdin",
                        "-hide_banner",
                        "-loglevel",
                        "error",
                    ]
                    if is_dvd_src:
                        cmd.extend(
                            [
                                "-f",
                                "dvdvideo",
                                "-title",
                                str(max(1, int(entry.get("dvd_main_title") or 1))),
                            ]
                        )
                    if seek_t > 0:
                        cmd.extend(["-ss", str(seek_t)])
                    vf_scale = (
                        "yadif=0:-1:0,scale='min(480,iw)':-2"
                        if is_dvd_src
                        else "scale='min(480,iw)':-2"
                    )
                    cmd.extend(
                        [
                            "-i",
                            src,
                            "-frames:v",
                            "1",
                            "-vf",
                            vf_scale,
                            "-q:v",
                            "4",
                            "-y",
                            str(tmp_jpg),
                        ]
                    )
                    try:
                        preexec = None if (self.is_simulator or os.name != "posix") else low_priority_subprocess_preexec
                        with throttled_media_probe_slot(is_simulator=self.is_simulator):
                            subprocess.run(cmd, capture_output=True, timeout=10.0, check=False, preexec_fn=preexec)
                        if tmp_jpg.is_file() and tmp_jpg.stat().st_size > 400:
                            tmp_jpg.replace(poster_file)
                            self._mark_poster_ready(str(entry.get("uid") or ""))
                            updated_any = True
                        else:
                            tmp_jpg.unlink(missing_ok=True)
                    except (OSError, subprocess.SubprocessError):
                        tmp_jpg.unlink(missing_ok=True)

            if updated_any:
                if self._raw_scanned_movies:
                    self._apply_scanned_movies(list(self._raw_scanned_movies), last_scan_ts=self._last_scan_ts)
                self._save_index_cache()
                self._notify_state_changed()
        finally:
            self._enrich_lock.release()

    def _batch_fetch_wikidata_wikipedia_metadata(
        self,
        imdb_ids: list[str],
    ) -> dict[str, dict[str, str]]:
        """Slår opp norske/engelske filmbeskrivelser, sjangre og regissører i batch via offisielt IMDb-ID (P345)."""
        unique_tts: list[str] = []
        for raw_tt in imdb_ids:
            clean_tt = (raw_tt or "").strip()
            if _IMDB_ID_RE.match(clean_tt) and clean_tt not in unique_tts:
                unique_tts.append(clean_tt)
        if not unique_tts:
            return {}

        out: dict[str, dict[str, str]] = {tt: {} for tt in unique_tts}
        no_title_to_tts: dict[str, list[str]] = {}
        nn_title_to_tts: dict[str, list[str]] = {}
        en_title_to_tts: dict[str, list[str]] = {}

        # 1. Ett samlet Wikidata SPARQL-kall for alle IMDb-ID-er i batchen
        try:
            values_clause = " ".join(f'"{tt}"' for tt in unique_tts[:25])
            sparql = (
                "SELECT ?imdb "
                "(SAMPLE(?noT) AS ?noTitle) "
                "(SAMPLE(?nnT) AS ?nnTitle) "
                "(SAMPLE(?enT) AS ?enTitle) "
                '(GROUP_CONCAT(DISTINCT ?gNb; separator=", ") AS ?genresNb) '
                '(GROUP_CONCAT(DISTINCT ?gEn; separator=", ") AS ?genresEn) '
                '(GROUP_CONCAT(DISTINCT ?dirLbl; separator=", ") AS ?directors) '
                "(SAMPLE(?descNb) AS ?wdDescNb) "
                "(SAMPLE(?descEn) AS ?wdDescEn) "
                "WHERE { "
                f"VALUES ?imdb {{ {values_clause} }} "
                "?item wdt:P345 ?imdb . "
                "OPTIONAL { ?noA schema:about ?item ; schema:isPartOf <https://no.wikipedia.org/> ; schema:name ?noT . } "
                "OPTIONAL { ?nnA schema:about ?item ; schema:isPartOf <https://nn.wikipedia.org/> ; schema:name ?nnT . } "
                "OPTIONAL { ?enA schema:about ?item ; schema:isPartOf <https://en.wikipedia.org/> ; schema:name ?enT . } "
                'OPTIONAL { ?item wdt:P136 ?g . ?g rdfs:label ?gNb . FILTER(LANG(?gNb) = "nb") } '
                'OPTIONAL { ?item wdt:P136 ?g2 . ?g2 rdfs:label ?gEn . FILTER(LANG(?gEn) = "en") } '
                'OPTIONAL { ?item wdt:P57 ?d . ?d rdfs:label ?dirLbl . FILTER(LANG(?dirLbl) = "en") } '
                'OPTIONAL { ?item schema:description ?descNb . FILTER(LANG(?descNb) = "nb") } '
                'OPTIONAL { ?item schema:description ?descEn . FILTER(LANG(?descEn) = "en") } '
                "} GROUP BY ?imdb"
            )
            sq_url = "https://query.wikidata.org/sparql?" + urllib.parse.urlencode(
                {"query": sparql, "format": "json"}
            )
            if _is_public_https_url(sq_url):
                req = urllib.request.Request(
                    sq_url,
                    headers={"User-Agent": _WIKIMEDIA_UA, "Accept": "application/json"},
                )
                with urllib.request.urlopen(req, timeout=7.5, context=SHARED_PUBLIC_SSL_CTX) as resp:
                    sq_data = json.loads(resp.read(262_144).decode("utf-8", errors="replace"))
                for row in (sq_data.get("results") or {}).get("bindings") or []:
                    tt = str((row.get("imdb") or {}).get("value") or "").strip()
                    if tt not in out:
                        continue
                    g_raw = str(
                        (row.get("genresNb") or {}).get("value")
                        or (row.get("genresEn") or {}).get("value")
                        or ""
                    ).strip()
                    if g_raw:
                        g_parts = [p.strip().strip("«»\"'").capitalize() for p in g_raw.split(",") if p.strip()]
                        seen_g: list[str] = []
                        for gp in g_parts:
                            if gp.lower() not in {x.lower() for x in seen_g}:
                                seen_g.append(gp)
                        out[tt]["genre"] = ", ".join(seen_g[:3])[:90]
                    d_raw = str((row.get("directors") or {}).get("value") or "").strip()
                    if d_raw:
                        d_parts = [p.strip() for p in d_raw.split(",") if p.strip()]
                        out[tt]["director"] = ", ".join(d_parts[:2])[:100]
                    wd_fallback = str(
                        (row.get("wdDescNb") or {}).get("value")
                        or (row.get("wdDescEn") or {}).get("value")
                        or ""
                    ).strip()
                    if wd_fallback:
                        out[tt]["_wd_desc"] = wd_fallback[:1].upper() + wd_fallback[1:]

                    no_t = str((row.get("noTitle") or {}).get("value") or "").strip()
                    nn_t = str((row.get("nnTitle") or {}).get("value") or "").strip()
                    en_t = str((row.get("enTitle") or {}).get("value") or "").strip()
                    if no_t:
                        no_title_to_tts.setdefault(no_t, []).append(tt)
                    elif nn_t:
                        nn_title_to_tts.setdefault(nn_t, []).append(tt)
                    if en_t:
                        en_title_to_tts.setdefault(en_t, []).append(tt)
        except Exception as exc:
            logger.debug("Wikidata batch-oppslag feilet: %s", exc)

        def _fetch_wiki_batch(
            host: str,
            title_map: dict[str, list[str]],
            section_names: tuple[str, ...],
            lang_code: str,
        ) -> None:
            req_titles = [t for t in title_map.keys() if t]
            if not req_titles:
                return
            for idx in range(0, len(req_titles), 20):
                sub_titles = req_titles[idx : idx + 20]
                q = urllib.parse.urlencode(
                    {
                        "action": "query",
                        "prop": "revisions",
                        "rvprop": "content",
                        "rvslots": "main",
                        "redirects": "1",
                        "titles": "|".join(sub_titles),
                        "format": "json",
                    }
                )
                api_url = f"https://{host}/w/api.php?{q}"
                if not _is_public_https_url(api_url):
                    continue
                try:
                    req = urllib.request.Request(
                        api_url,
                        headers={"User-Agent": _WIKIMEDIA_UA, "Accept": "application/json"},
                    )
                    with urllib.request.urlopen(req, timeout=8.0, context=SHARED_PUBLIC_SSL_CTX) as resp:
                        w_data = json.loads(resp.read(1_800_000).decode("utf-8", errors="replace"))
                except Exception as exc:
                    logger.debug("Wikipedia batch (%s) feilet: %s", host, exc)
                    continue

                q_obj = w_data.get("query") or {}
                norm_map = {
                    str(n.get("from") or ""): str(n.get("to") or "")
                    for n in (q_obj.get("normalized") or [])
                    if isinstance(n, dict)
                }
                redir_map = {
                    str(r.get("from") or ""): str(r.get("to") or "")
                    for r in (q_obj.get("redirects") or [])
                    if isinstance(r, dict)
                }
                pages_by_title: dict[str, str] = {}
                for page in (q_obj.get("pages") or {}).values():
                    if not isinstance(page, dict):
                        continue
                    p_title = str(page.get("title") or "")
                    revs = page.get("revisions") or []
                    wt = (
                        (((revs[0].get("slots") or {}).get("main") or {}).get("*"))
                        if revs and isinstance(revs[0], dict)
                        else ""
                    )
                    if p_title and isinstance(wt, str) and wt:
                        pages_by_title[p_title] = wt

                for orig_t in sub_titles:
                    cur_t = norm_map.get(orig_t, orig_t)
                    visited = 0
                    while cur_t in redir_map and visited < 5:
                        cur_t = redir_map[cur_t]
                        visited += 1
                    wt_body = pages_by_title.get(cur_t) or pages_by_title.get(orig_t) or ""
                    synopsis = _extract_wikipedia_synopsis(wt_body, section_names)
                    if synopsis:
                        for target_tt in title_map.get(orig_t, []):
                            if not out[target_tt].get("description"):
                                out[target_tt]["description"] = synopsis
                                out[target_tt]["desc_lang"] = lang_code

        # 2. Prioriter norsk omtale (Bokmål -> Nynorsk -> Engelsk fallback)
        _fetch_wiki_batch(
            "no.wikipedia.org",
            no_title_to_tts,
            ("Handling", "Handlingsreferat", "Sammendrag", "Plott", "Historie"),
            "no",
        )
        if nn_title_to_tts:
            _fetch_wiki_batch(
                "nn.wikipedia.org",
                nn_title_to_tts,
                ("Handling", "Samandrag", "Plott", "Historie"),
                "no",
            )
        missing_en_map = {
            en_t: [tt for tt in tts if not out[tt].get("description")]
            for en_t, tts in en_title_to_tts.items()
        }
        missing_en_map = {k: v for k, v in missing_en_map.items() if v}
        if missing_en_map:
            _fetch_wiki_batch(
                "en.wikipedia.org",
                missing_en_map,
                ("Plot", "Premise", "Synopsis", "Story", "Plot summary"),
                "en",
            )

        for tt, info in out.items():
            wd_desc = info.pop("_wd_desc", "")
            if not info.get("description") and wd_desc:
                info["description"] = wd_desc
        return out

    @staticmethod
    def _score_imdb_candidate(
        item: dict[str, Any],
        query_title: str,
        year: int | None,
        *,
        want_series: bool = False,
    ) -> float:
        """Rangerer et IMDb-forslag med tittel-likhet, utgivelsesår, oppfølgertall, medietype og popularitet."""
        if not isinstance(item, dict):
            return -999.0
        tt = str(item.get("id") or "").strip()
        if not _IMDB_ID_RE.match(tt):
            return -999.0
        cand_title = str(item.get("l") or "").strip()
        if not cand_title or cand_title.lower().startswith("untitled "):
            return -999.0
        qid = str(item.get("qid") or item.get("q") or "").strip().lower()
        if qid in {"videogame", "podcastseries", "podcastepisode", "musicvideo", "tvepisode"}:
            return -999.0
        cand_year = int(item["y"]) if str(item.get("y") or "").isdigit() else None
        rank = int(item["rank"]) if str(item.get("rank") or "").isdigit() else 999_999
        if cand_year is None and rank > 25_000:
            return -999.0

        q_fold = _fold_title_for_matching(query_title, fold_roman=not want_series)
        c_fold = _fold_title_for_matching(cand_title, fold_roman=not want_series)
        if not q_fold or not c_fold:
            return -999.0

        def _strip_art(t: str) -> str:
            return re.sub(r"^(?:the|a|an|den|det|de)\s+", "", t).strip()

        q_core = _strip_art(q_fold) or q_fold
        c_core = _strip_art(c_fold) or c_fold
        q_toks = set(q_core.split())
        c_toks = set(c_core.split())
        inter = q_toks & c_toks
        f1 = (2.0 * len(inter) / (len(q_toks) + len(c_toks))) if (q_toks and c_toks) else 0.0
        recall = (len(inter) / len(q_toks)) if q_toks else 0.0
        seq_ratio = difflib.SequenceMatcher(None, q_core, c_core).ratio()

        score = 0.0
        if q_fold == c_fold:
            score += 135.0
        elif q_core == c_core:
            score += 122.0
        elif seq_ratio >= 0.92:
            score += 108.0
        elif c_core.startswith(q_core + " ") or q_core.startswith(c_core + " "):
            score += 76.0 + f1 * 28.0
        else:
            sim_best = max(f1, seq_ratio * 0.92)
            if sim_best < 0.44 and not (year and cand_year == year and sim_best >= 0.34):
                return -999.0
            if not year and seq_ratio < 0.76 and recall < 0.75:
                return -999.0
            score += sim_best * 88.0

        # Oppfølger-vakt: hvis søket har et oppfølgertall (2..9) som mangler i IMDb-tittelen, straff hardt
        q_nums = {t for t in q_toks if t.isdigit() and 2 <= int(t) <= 15}
        c_nums = {t for t in c_toks if t.isdigit()}
        if q_nums and not (q_nums <= c_nums):
            if not (year and cand_year and abs(cand_year - year) <= 1):
                score -= 95.0

        if year and cand_year:
            diff = abs(cand_year - year)
            if diff == 0:
                score += 95.0
            elif diff == 1:
                score += 55.0
            elif diff == 2:
                score += 15.0
            elif diff >= 4:
                score -= 135.0

        if want_series:
            if qid in {"tvseries", "tvminiseries"}:
                score += 75.0
            elif qid in {"tvmovie", "tvspecial"}:
                score += 10.0
            elif qid in {"movie", "feature"}:
                score -= 55.0
        else:
            if qid in {"movie", "feature"}:
                score += 42.0
            elif qid in {"tvmovie", "tvminiseries"}:
                score += 22.0
            elif qid == "video":
                score -= 10.0
            elif qid in {"short", "tvseries"}:
                score -= 55.0

        if rank <= 3000:
            score += 38.0
        elif rank <= 15000:
            score += 28.0
        elif rank <= 60000:
            score += 16.0
        elif rank <= 200000:
            score += 6.0
        elif rank > 800000:
            score -= 18.0

        return score

    def _resolve_imdb_id_via_nordic_wikipedia(
        self,
        query_title: str,
        *,
        year: int | None = None,
        want_series: bool = False,
    ) -> str:
        """Slår opp norske/svenske oversatte titler ('Atter en konge', 'Da Vinci koden') via Wikipedia -> Wikidata P345 (IMDb)."""
        clean_q = query_title.strip()
        if len(clean_q) < 3:
            return ""
        hosts = ["no.wikipedia.org"]
        low_q = clean_q.lower()
        if any(w in low_q for w in (" och ", "ä", "ö", "karleken", "allra", "gillt")):
            hosts = ["sv.wikipedia.org", "no.wikipedia.org"]
        kind_kw = "TV-serie" if want_series else "film"
        qids_found: list[str] = []
        for host in hosts:
            try:
                search_term = f"{clean_q} {year}" if year else f"{clean_q} {kind_kw}"
                q = urllib.parse.urlencode(
                    {
                        "action": "query",
                        "generator": "search",
                        "gsrsearch": search_term,
                        "gsrlimit": "3",
                        "prop": "pageprops",
                        "ppprop": "wikibase_item",
                        "format": "json",
                    }
                )
                url = f"https://{host}/w/api.php?{q}"
                if not _is_public_https_url(url):
                    continue
                req = urllib.request.Request(url, headers={"User-Agent": _WIKIMEDIA_UA, "Accept": "application/json"})
                with urllib.request.urlopen(req, timeout=3.5, context=SHARED_PUBLIC_SSL_CTX) as resp:
                    data = json.loads(resp.read(65536).decode("utf-8", errors="replace"))
                pages = sorted(
                    ((data.get("query") or {}).get("pages") or {}).values(),
                    key=lambda p: int(p.get("index") or 99) if isinstance(p, dict) else 99,
                )
                for p in pages:
                    if not isinstance(p, dict):
                        continue
                    p_title = str(p.get("title") or "").strip()
                    wb_id = str((p.get("pageprops") or {}).get("wikibase_item") or "").strip()
                    if not re.match(r"^Q\d+$", wb_id):
                        continue
                    p_base = re.sub(r"\s*\([^)]*\)\s*$", "", p_title).strip()
                    pf = _fold_title_for_matching(p_base)
                    qf = _fold_title_for_matching(clean_q)
                    if pf and qf and (pf == qf or pf.endswith(" " + qf) or qf.endswith(" " + pf)):
                        if wb_id not in qids_found:
                            qids_found.append(wb_id)
                if qids_found:
                    break
            except Exception:
                continue

        if not qids_found:
            return ""

        try:
            wb_url = "https://www.wikidata.org/w/api.php?" + urllib.parse.urlencode(
                {
                    "action": "wbgetentities",
                    "ids": "|".join(qids_found[:3]),
                    "props": "claims",
                    "format": "json",
                }
            )
            if _is_public_https_url(wb_url):
                req = urllib.request.Request(wb_url, headers={"User-Agent": _WIKIMEDIA_UA, "Accept": "application/json"})
                with urllib.request.urlopen(req, timeout=3.5, context=SHARED_PUBLIC_SSL_CTX) as resp:
                    wb_data = json.loads(resp.read(131072).decode("utf-8", errors="replace"))
                entities = wb_data.get("entities") or {}
                for qid in qids_found[:3]:
                    claims = ((entities.get(qid) or {}).get("claims") or {}).get("P345") or []
                    for cl in claims:
                        val = (((cl.get("mainsnak") or {}).get("datavalue") or {}).get("value")) or ""
                        if isinstance(val, str) and _IMDB_ID_RE.match(val.strip()):
                            return val.strip()
        except Exception:
            pass
        return ""

    def _lookup_online_movie_metadata(
        self,
        title: str,
        year: int | None = None,
        *,
        need_image: bool = True,
        need_description: bool = True,
        want_series: bool = False,
        collection_hint: str = "",
    ) -> dict[str, Any] | None:
        """Slår opp IMDb-ID, offisiell tittel, årstall, skuespillere, omtale og plakat via offentlig HTTPS (SSRF-sikret)."""
        clean_t = _normalize_movie_lookup_title(title)
        if len(clean_t) < 1 or (len(clean_t) < 2 and not want_series):
            return None

        def _download_checked_image(img_url: str) -> bytes:
            if not need_image or not img_url or not _is_public_https_url(img_url):
                return b""
            req_img = urllib.request.Request(img_url, headers={"User-Agent": "Midio-Cinema/2.4"})
            with urllib.request.urlopen(req_img, timeout=3.5, context=SHARED_PUBLIC_SSL_CTX) as aresp:
                raw_b = aresp.read(1_600_000)
            if len(raw_b) > 1500 and (raw_b[:3] == b"\xff\xd8\xff" or raw_b[:4] == b"\x89PNG"):
                return raw_b
            return b""

        def _query_imdb_suggestion(q_str: str) -> list[dict[str, Any]]:
            q_low = q_str.strip().lower()[:80]
            if not q_low:
                return []
            first_ch = q_low[0] if (q_low[0].isascii() and q_low[0].isalnum()) else "x"
            q_slug = urllib.parse.quote(q_low)
            imdb_url = f"https://v3.sg.media-imdb.com/suggestion/{first_ch}/{q_slug}.json"
            if not _is_public_https_url(imdb_url):
                return []
            req = urllib.request.Request(
                imdb_url,
                headers={"User-Agent": "Midio-Cinema/2.4", "Accept": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=3.5, context=SHARED_PUBLIC_SSL_CTX) as resp:
                data = json.loads(resp.read(98304).decode("utf-8", errors="replace"))
            return [d for d in (data.get("d") or []) if isinstance(d, dict)]

        result: dict[str, Any] | None = None

        # Bygg prioriterte søkevarianter (original -> uten "- The Movie"/utgavehale -> nordisk digraf/alfa->alpha -> samlingskontekst)
        query_variants: list[str] = [clean_t]
        trimmed_ed = re.sub(
            r"(?:\s*[-–—:]\s*the\s+movie|\s+dokumentar|\s+documentary|\s+extended(?:\s+edition)?)$",
            "",
            clean_t,
            flags=re.IGNORECASE,
        ).strip()
        if trimmed_ed and trimmed_ed.lower() != clean_t.lower():
            query_variants.append(trimmed_ed)
        nordic_var = re.sub(r"aa", "å", clean_t, flags=re.IGNORECASE)
        nordic_var = re.sub(r"\balfa\b", "Alpha", nordic_var, flags=re.IGNORECASE)
        if nordic_var.lower() not in {q.lower() for q in query_variants}:
            query_variants.append(nordic_var)
        if collection_hint and collection_hint.lower() not in clean_t.lower():
            combo = f"{collection_hint} {clean_t}".strip()
            if combo.lower() not in {q.lower() for q in query_variants}:
                query_variants.append(combo)

        best_scored: list[tuple[float, dict[str, Any]]] = []
        seen_tt: set[str] = set()
        for q_var in query_variants:
            try:
                raw_items = _query_imdb_suggestion(q_var)
            except Exception:
                raw_items = []
            for d in raw_items[:10]:
                tt_id = str(d.get("id") or "")
                if not tt_id or tt_id in seen_tt:
                    continue
                sc = self._score_imdb_candidate(d, q_var, year, want_series=want_series)
                if sc >= 55.0:
                    seen_tt.add(tt_id)
                    best_scored.append((sc, d))
            best_scored.sort(key=lambda pair: pair[0], reverse=True)
            if best_scored and best_scored[0][0] >= 150.0:
                break

        # Fallback for oversatte norske/svenske titler ('Atter en konge', 'To tårn', 'Da Vinci koden') -> Wikipedia -> Wikidata P345
        if not best_scored:
            for q_var in query_variants[:3]:
                tt_from_wiki = self._resolve_imdb_id_via_nordic_wikipedia(q_var, year=year, want_series=want_series)
                if tt_from_wiki:
                    try:
                        tt_items = _query_imdb_suggestion(tt_from_wiki)
                    except Exception:
                        tt_items = []
                    matched_d = next((x for x in tt_items if str(x.get("id") or "") == tt_from_wiki), None)
                    if matched_d is not None:
                        best_scored.append((180.0, matched_d))
                    else:
                        best_scored.append((160.0, {"id": tt_from_wiki, "l": clean_t, "y": year}))
                    break

        for _sc, item in best_scored[:3]:
            art_raw = str(((item.get("i") or {}).get("imageUrl")) or "").strip()
            img_bytes = b""
            if need_image and art_raw:
                hi_art = re.sub(
                    r"\._V1_.*?\.(jpg|jpeg|png)$",
                    r"._V1_QL85_UX600_.\1",
                    art_raw,
                    flags=re.IGNORECASE,
                )
                try:
                    img_bytes = _download_checked_image(hi_art)
                except Exception:
                    img_bytes = b""
            found_title = str(item.get("l") or "").strip() or clean_t
            found_year = int(item["y"]) if str(item.get("y") or "").isdigit() else year
            starring = str(item.get("s") or "").strip()[:140]
            imdb_id = str(item.get("id") or "").strip()
            if img_bytes or not need_image:
                result = {
                    "imdb_id": imdb_id,
                    "title": found_title,
                    "year": found_year,
                    "starring": starring,
                    "image_bytes": img_bytes,
                    "description": "",
                    "genre": "",
                    "director": "",
                }
                break
            if result is None:
                result = {
                    "imdb_id": imdb_id,
                    "title": found_title,
                    "year": found_year,
                    "starring": starring,
                    "image_bytes": b"",
                    "description": "",
                    "genre": "",
                    "director": "",
                }

        # 2. Sekundær fallback for bilde/tittel: Apple iTunes Search (kun når verifisert tittel-likhet passerer)
        if result is None or (need_image and not result.get("image_bytes")):
            try:
                term = f"{clean_t} {year}" if year else clean_t
                entity = "tvSeason" if want_series else "movie"
                media_kind = "tvShow" if want_series else "movie"
                q = urllib.parse.urlencode({"term": term, "media": media_kind, "entity": entity, "limit": "4"})
                api_url = f"https://itunes.apple.com/search?{q}"
                if _is_public_https_url(api_url):
                    req = urllib.request.Request(api_url, headers={"User-Agent": "Midio-Cinema/2.4"})
                    with urllib.request.urlopen(req, timeout=2.8, context=SHARED_PUBLIC_SSL_CTX) as resp:
                        data = json.loads(resp.read(65536).decode("utf-8", errors="replace"))
                    q_fold = _fold_title_for_matching(clean_t, fold_roman=not want_series)
                    for res_item in (data.get("results") or [])[:4]:
                        it_name = str(res_item.get("collectionName") if want_series else res_item.get("trackName") or "").strip()
                        if want_series and it_name:
                            it_name = re.sub(r"[,\s\-–—]+(?:season|sesong)\s*\d+.*$", "", it_name, flags=re.I).strip()
                        c_fold = _fold_title_for_matching(it_name, fold_roman=not want_series)
                        if q_fold and c_fold and difflib.SequenceMatcher(None, q_fold, c_fold).ratio() < 0.72:
                            continue
                        rel_date = str(res_item.get("releaseDate") or "")[:4]
                        found_yr = int(rel_date) if rel_date.isdigit() else year
                        if year and found_yr and abs(found_yr - year) > 2:
                            continue
                        art_url = str(res_item.get("artworkUrl100") or "").strip()
                        img_bytes = b""
                        if need_image and art_url:
                            hi_url = re.sub(r"/\d+x\d+bb\.", "/600x900bb.", art_url)
                            img_bytes = _download_checked_image(hi_url)
                        it_desc = _truncate_synopsis_cleanly(
                            str(res_item.get("longDescription") or res_item.get("shortDescription") or ""),
                            max_chars=560,
                        )
                        it_genre = str(res_item.get("primaryGenreName") or "").strip()[:90]
                        if result is None:
                            result = {
                                "imdb_id": "",
                                "title": it_name or clean_t,
                                "year": found_yr,
                                "starring": str(res_item.get("artistName") or "").strip()[:140],
                                "image_bytes": img_bytes,
                                "description": it_desc,
                                "genre": it_genre,
                                "director": str(res_item.get("artistName") or "").strip()[:100],
                            }
                            break
                        if img_bytes and not result.get("image_bytes"):
                            result["image_bytes"] = img_bytes
                        if it_desc and not result.get("description"):
                            result["description"] = it_desc
                        if it_genre and not result.get("genre"):
                            result["genre"] = it_genre
                        break
            except Exception:
                pass

        if result and need_description and not result.get("description") and result.get("imdb_id"):
            wiki_map = self._batch_fetch_wikidata_wikipedia_metadata([str(result["imdb_id"])])
            w_info = wiki_map.get(str(result["imdb_id"])) or {}
            if w_info.get("description"):
                result["description"] = w_info["description"]
            if w_info.get("genre") and not result.get("genre"):
                result["genre"] = w_info["genre"]
            if w_info.get("director") and not result.get("director"):
                result["director"] = w_info["director"]

        return result

    def _fetch_online_poster(self, entry: dict[str, Any], dest_jpg: Path) -> bool:
        title = str(entry.get("clean_name") or "").strip()
        if len(title) < 2:
            return False
        year_val = entry.get("year")
        yr_int = int(year_val) if isinstance(year_val, int) or str(year_val or "").isdigit() else None
        meta = self._lookup_online_movie_metadata(title, year=yr_int, need_image=True, need_description=False)
        if not meta or not meta.get("image_bytes"):
            return False
        try:
            tmp = dest_jpg.with_suffix(".dl.tmp")
            tmp.write_bytes(meta["image_bytes"])
            tmp.replace(dest_jpg)
            return True
        except OSError:
            return False

    def _mark_poster_ready(self, uid: str) -> None:
        with self._lock:
            mov = self._movies_by_uid.get(uid)
            if mov:
                mov["has_poster"] = True

    @staticmethod
    def _extract_specific_folder_info(entry: dict[str, Any]) -> tuple[str, str]:
        """Returnerer (fysisk_foreldremappe_nøkkel, spesifikt_ikke_sjanger_mappenavn)."""
        rel = str(entry.get("rel_path") or "").replace("\\", "/").strip("/")
        sk = str(entry.get("source_kind") or "local")
        parts = [p for p in rel.split("/") if p]
        phys_parent = f"{sk}::{'/'.join(parts[:-1])}" if len(parts) >= 2 else f"{sk}::"
        logical = parts[1:] if (parts and _NAS_SLOT_DIR_RE.match(parts[0].lower())) else parts
        if len(logical) < 2:
            return phys_parent, ""
        parent_seg = _sanitize_cifs_label(logical[-2])
        if parent_seg.upper() == "VIDEO_TS" and len(logical) >= 3:
            parent_seg = _sanitize_cifs_label(logical[-3])
        if parent_seg.lower() in _GENERIC_MOVIE_DIRS or _NAS_SLOT_DIR_RE.match(parent_seg.lower()):
            return phys_parent, ""
        return phys_parent, parent_seg

    @staticmethod
    def _extract_numbered_episode_from_stem(stem_raw: str, folder_title: str) -> tuple[int | None, str, bool]:
        """Sjekker om et filnavn i en seriemappe bærer sekvensielt episodenummer (1..60) uten SxxExx."""
        s = _sanitize_cifs_label(stem_raw).strip()
        m_lead = _LEADING_EP_NUM_RE.match(s)
        if m_lead:
            ep_n = int(m_lead.group(1))
            if 1 <= ep_n <= 60:
                return ep_n, m_lead.group(2).strip(), False
        m_d = _TRAILING_D_NUM_RE.match(s)
        if m_d:
            ep_n = int(m_d.group(2))
            pre = m_d.group(1).replace(".", " ").replace("_", " ").strip()
            if _fold_title_for_matching(pre) == _fold_title_for_matching(folder_title):
                return ep_n, "", True
        s_clean = s.replace("_", " ").strip()
        m_trail = _TRAILING_EP_NUM_RE.match(s_clean)
        if m_trail:
            ep_n = int(m_trail.group(2))
            pre = m_trail.group(1).replace(".", " ").strip(" -–—._")
            if 1 <= ep_n <= 60 and not (1920 <= ep_n <= 2039):
                f_fold = _fold_title_for_matching(folder_title)
                p_fold = _fold_title_for_matching(pre)
                if f_fold and p_fold and (p_fold == f_fold or f_fold.endswith(p_fold) or p_fold.endswith(f_fold)):
                    return ep_n, "", False
        return None, "", False

    def _group_and_normalize_entries(
        self,
        raw_movies: list[dict[str, Any]],
    ) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
        """2-pass gjenkjenning og samling av TV-serier, flerdelte CD1/CD2-filmer, duplikater og filmsamlinger."""
        working = [dict(m) for m in raw_movies if isinstance(m, dict) and m.get("uid")]
        by_uid: dict[str, dict[str, Any]] = {str(m["uid"]): m for m in working}

        # --- PASS A: Mappekontekst-basert serie-redning (nummererte episodemappestrukturer som Ben 10 / The Julekalender) ---
        by_specific_folder: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        for m in working:
            phys_p, spec_name = self._extract_specific_folder_info(m)
            if spec_name:
                by_specific_folder[(phys_p, spec_name)].append(m)

        for (_phys_p, spec_name), f_items in by_specific_folder.items():
            ser_items = [x for x in f_items if x.get("is_series")]
            non_ser = [x for x in f_items if not x.get("is_series")]

            # A1. Mappe som allerede har >=2 serieepisoder: fang opp søsken med 3-/4-sifret episodekode (f.eks. tangerudbakken.301)
            if len(ser_items) >= 2 and non_ser:
                dom_ser = max(
                    (str(x.get("series_title") or "") for x in ser_items if x.get("series_title")),
                    key=len,
                    default="",
                )
                dom_key = re.sub(r"[^a-z0-9æøå]+", "-", _fold_title_for_matching(dom_ser, fold_roman=False)).strip("-") or "serie"
                for ns in non_ser:
                    stem = _sanitize_cifs_label(Path(str(ns.get("rel_path") or ns.get("path") or "")).stem)
                    m_cn = _SERIES_COMPACT_NUM_RE.search(stem)
                    if m_cn:
                        s_n, e_n = int(m_cn.group(1)), int(m_cn.group(2))
                        ns["is_series"] = True
                        ns["series_title"] = dom_ser
                        ns["series_key"] = dom_key
                        ns["season_num"] = s_n
                        ns["episode_num"] = e_n
                        ns["episode_title"] = f"Episode {e_n}"
                        ns["clean_name"] = dom_ser
                        ns["title"] = f"{dom_ser} – S{s_n:02d}E{e_n:02d}"
                        for mf in ("imdb_id", "official_title", "description", "starring", "director", "genre"):
                            ns[mf] = ""

            # A2. Dedikert mappe med >=3 nummererte filer uten sprikende kinoutgivelsesår -> TV-serie (Sesong 1)
            elif len(non_ser) >= 3 and not ser_items and not _COLLECTION_DIR_RE.search(spec_name):
                distinct_years = {int(x["year"]) for x in non_ser if str(x.get("year") or "").isdigit()}
                if len(distinct_years) <= 1:
                    clean_f_title, f_yr = _canonicalize_series_title(spec_name)
                    if clean_f_title:
                        parsed_eps: list[tuple[dict[str, Any], int, str, bool]] = []
                        d_style_cnt = 0
                        for ns in non_ser:
                            stem = Path(str(ns.get("rel_path") or ns.get("path") or "")).stem
                            ep_n, ep_t, is_d = self._extract_numbered_episode_from_stem(stem, clean_f_title)
                            if ep_n is not None:
                                parsed_eps.append((ns, ep_n, ep_t, is_d))
                                if is_d:
                                    d_style_cnt += 1
                        # For ".d1/.d2" kreves >=4 deler (f.eks. Hornblower d1..d7) så 2-/3-disks filmer forblir film
                        min_needed = max(3, int(len(non_ser) * 0.75))
                        if len(parsed_eps) >= min_needed and (d_style_cnt == 0 or len(parsed_eps) >= 4):
                            s_key = re.sub(
                                r"[^a-z0-9æøå]+",
                                "-",
                                _fold_title_for_matching(clean_f_title, fold_roman=False),
                            ).strip("-") or "serie"
                            for ns, ep_n, ep_t, _ in parsed_eps:
                                ep_clean = re.sub(r"\s+", " ", ep_t.replace("_", " ")).strip(" -–—._")
                                ns["is_series"] = True
                                ns["series_title"] = clean_f_title
                                ns["series_key"] = s_key
                                ns["season_num"] = 1
                                ns["episode_num"] = ep_n
                                ns["episode_title"] = ep_clean or f"Episode {ep_n}"
                                ns["clean_name"] = clean_f_title
                                ns["year"] = f_yr
                                ns["title"] = f"{clean_f_title} – S01E{ep_n:02d}" + (f" · {ep_clean}" if ep_clean else "")
                                for mf in ("imdb_id", "official_title", "description", "starring", "director", "genre"):
                                    ns[mf] = ""
                                self._apply_cached_metadata_to_entry(ns)

        # --- PASS B: Foren seriegrupper på tvers av case, prefiks og IMDb-ID ---
        series_eps = [m for m in working if m.get("is_series")]
        standalone_raw = [m for m in working if not m.get("is_series")]

        # B1. Normaliser series_key og samle beste visningstittel per nøkkel
        key_to_titles: dict[str, list[str]] = defaultdict(list)
        for ep in series_eps:
            raw_st = str(ep.get("series_title") or ep.get("clean_name") or "Serie")
            clean_st, _ = _canonicalize_series_title(raw_st)
            clean_st = clean_st or raw_st
            s_fold = _fold_title_for_matching(clean_st, fold_roman=False)
            s_key = re.sub(r"[^a-z0-9æøå]+", "-", s_fold).strip("-") or "serie"
            ep["series_key"] = s_key
            ep["series_title"] = clean_st
            self._apply_cached_metadata_to_entry(ep)
            key_to_titles[s_key].append(clean_st)

        # B2. Slå sammen 1-ords kortnøkkel ("tangerudbakken") med full søskennøkkel ("tangerudbakken-borettslag") eller felles IMDb-ID
        all_skeys = sorted(key_to_titles.keys(), key=len)
        key_remap: dict[str, str] = {}
        imdb_to_skey: dict[str, str] = {}
        for ep in series_eps:
            sk = str(ep["series_key"])
            tt = str(ep.get("imdb_id") or "").strip()
            if tt:
                if tt in imdb_to_skey and imdb_to_skey[tt] != sk:
                    key_remap[sk] = imdb_to_skey[tt]
                else:
                    imdb_to_skey[tt] = sk
        for idx_k, short_k in enumerate(all_skeys):
            if "-" in short_k or len(short_k) < 6 or short_k in key_remap:
                continue
            matches_longer = [lk for lk in all_skeys[idx_k + 1 :] if lk.startswith(short_k + "-")]
            if len(matches_longer) == 1:
                key_remap[short_k] = matches_longer[0]

        # B3. Foren serieepisoder som ligger i eksakt samme dedikerte seriemappe (f.eks. "De7Dodssynder/de.syv.dodssyndene.s01.forfengelighet...")
        eps_by_phys_dir: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for ep in series_eps:
            phys_p, spec_name = self._extract_specific_folder_info(ep)
            if spec_name:
                eps_by_phys_dir[phys_p].append(ep)
        for _phys_p, dir_eps in eps_by_phys_dir.items():
            dir_skeys = sorted({str(e["series_key"]) for e in dir_eps}, key=len)
            if len(dir_skeys) <= 1:
                continue
            anchor_k = dir_skeys[0]
            # Sjekk at alle nøkler i den dedikerte mappen deler felles førsteord/stamme (>= 5 tegn)
            anchor_head = anchor_k.split("-")[0]
            if len(anchor_k) >= 5 and all(
                k.startswith(anchor_k[: max(5, len(anchor_k) - 3)]) or k.split("-")[0] == anchor_head
                for k in dir_skeys[1:]
            ):
                for ep in dir_eps:
                    cur_k = str(ep["series_key"])
                    if cur_k != anchor_k:
                        if cur_k.startswith(anchor_k + "-"):
                            tail_words = cur_k[len(anchor_k) + 1 :].replace("-", " ").strip()
                            cur_ep_t = str(ep.get("episode_title") or "").strip()
                            if tail_words and (not cur_ep_t or re.match(r"^episode\s+\d+$", cur_ep_t, re.IGNORECASE)):
                                ep["episode_title"] = _smart_display_case(tail_words)
                        key_remap[cur_k] = anchor_k

        def _pick_best_series_display_title(cands: list[str], official: str = "") -> str:
            if official and not official.lower().startswith("untitled "):
                return official
            best = cands[0] if cands else "Serie"
            best_score = -1
            for c in cands:
                alpha = [ch for ch in c if ch.isalpha()]
                mixed = 2 if (alpha and not all(ch.isupper() for ch in alpha) and not all(ch.islower() for ch in alpha)) else 1
                sc = mixed * 100 + len(c)
                if sc > best_score:
                    best_score = sc
                    best = c
            return _smart_display_case(best)

        for ep in series_eps:
            sk = str(ep["series_key"])
            while sk in key_remap and key_remap[sk] != sk:
                sk = key_remap[sk]
            ep["series_key"] = sk

        grouped_eps_by_skey: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for ep in series_eps:
            grouped_eps_by_skey[str(ep["series_key"])].append(ep)

        final_series_eps: list[dict[str, Any]] = []
        series_groups: dict[str, dict[str, Any]] = {}
        for skey, eps_in_grp in grouped_eps_by_skey.items():
            s_rec = self._lookup_cached_meta_record(eps_in_grp[0]) or {}
            off_s_title = str(s_rec.get("official_title") or "").strip()
            disp_s_title = _pick_best_series_display_title(
                [str(e.get("series_title") or "") for e in eps_in_grp if e.get("series_title")],
                official=off_s_title,
            )
            eps_in_grp.sort(
                key=lambda e: (
                    int(e.get("season_num") or 1),
                    int(e.get("episode_num") or 1),
                    -int(e.get("height") or 0),
                    -int(e.get("size_bytes") or 0),
                )
            )
            poster_uid = str(eps_in_grp[0]["uid"])
            for e in eps_in_grp:
                e["series_title"] = disp_s_title
                e["clean_name"] = disp_s_title
                if s_rec:
                    for mf in ("imdb_id", "official_title", "description", "starring", "director", "genre"):
                        if s_rec.get(mf) and not e.get(mf):
                            e[mf] = s_rec[mf]
                    if not e.get("year") and str(s_rec.get("year") or "").isdigit():
                        e["year"] = int(s_rec["year"])
                if e.get("has_poster") and not by_uid.get(poster_uid, {}).get("has_poster"):
                    poster_uid = str(e["uid"])
                final_series_eps.append(e)

            s_yr = next((e.get("year") for e in eps_in_grp if e.get("year")), s_rec.get("year"))
            series_groups[skey] = {
                "series_key": skey,
                "title": disp_s_title,
                "official_title": off_s_title or disp_s_title,
                "year": s_yr,
                "imdb_id": str(s_rec.get("imdb_id") or eps_in_grp[0].get("imdb_id") or ""),
                "description": str(s_rec.get("description") or eps_in_grp[0].get("description") or ""),
                "genre": str(s_rec.get("genre") or eps_in_grp[0].get("genre") or ""),
                "starring": str(s_rec.get("starring") or eps_in_grp[0].get("starring") or ""),
                "director": str(s_rec.get("director") or eps_in_grp[0].get("director") or ""),
                "poster_uid": poster_uid,
                "episodes": [
                    {
                        "uid": str(e["uid"]),
                        "source_kind": e.get("source_kind"),
                        "size_bytes": e.get("size_bytes"),
                        "title": e.get("title"),
                        "episode_title": e.get("episode_title"),
                        "season_num": e.get("season_num"),
                        "episode_num": e.get("episode_num"),
                        "duration_sec": e.get("duration_sec"),
                        "format_badge": e.get("format_badge"),
                        "quality_badge": e.get("quality_badge"),
                    }
                    for e in eps_in_grp
                ],
            }

        # --- PASS C: Slå sammen flerdelte filmer (CD1+CD2 / CD01+CD02 / Disc 1+Disc 2 / d1+d2) til ÉN film ---
        # C0. Filtrer bort åpenbare Finder-duplikatkopier i samme mappe ("everything is illuminated.CD01 2.avi")
        stems_by_dir: dict[str, set[str]] = defaultdict(set)
        for m in standalone_raw:
            phys_p, _ = self._extract_specific_folder_info(m)
            stem_l = Path(str(m.get("rel_path") or m.get("path") or "")).stem.strip().lower()
            stems_by_dir[phys_p].add(stem_l)

        deduped_standalone: list[dict[str, Any]] = []
        for m in standalone_raw:
            phys_p, _ = self._extract_specific_folder_info(m)
            stem_raw = Path(str(m.get("rel_path") or m.get("path") or "")).stem.strip()
            m_copy = _DUP_MOVIE_COPY_RE.match(stem_raw)
            if m_copy:
                orig_cand = (m_copy.group(1) or m_copy.group(2) or "").strip().lower()
                if orig_cand and orig_cand in stems_by_dir[phys_p]:
                    continue
            deduped_standalone.append(m)

        part_buckets: dict[tuple[str, str, int], list[tuple[int, dict[str, Any], str]]] = defaultdict(list)
        unparted_movies: list[dict[str, Any]] = []
        for m in deduped_standalone:
            phys_p, _ = self._extract_specific_folder_info(m)
            stem_raw = _sanitize_cifs_label(Path(str(m.get("rel_path") or m.get("path") or "")).stem)
            m_disc = _TRAILING_DISC_PART_RE.search(stem_raw)
            m_dshort = None if m_disc else _TRAILING_D_NUM_RE.match(stem_raw)
            if m_disc or m_dshort:
                p_num = int(m_disc.group(2)) if m_disc else int(m_dshort.group(2))  # type: ignore[union-attr]
                base_clean = _normalize_movie_lookup_title(str(m.get("clean_name") or m.get("title") or ""))
                base_fold = _fold_title_for_matching(base_clean)
                yr_key = int(m["year"]) if str(m.get("year") or "").isdigit() else 0
                if base_fold:
                    part_buckets[(phys_p, base_fold, yr_key)].append((p_num, m, base_clean))
                    continue
            unparted_movies.append(m)

        merged_standalone: list[dict[str, Any]] = list(unparted_movies)
        for (_phys_p, _bfold, _yrk), p_list in part_buckets.items():
            distinct_pnums = {pn for pn, _, _ in p_list}
            if len(distinct_pnums) >= 2:
                p_list.sort(key=lambda item: (item[0], -int(item[1].get("size_bytes") or 0)))
                # Behold én fil per delnummer (CD1, CD2, ...)
                ordered_parts: list[tuple[int, dict[str, Any], str]] = []
                seen_pn: set[int] = set()
                for pn, pm, bclean in p_list:
                    if pn not in seen_pn:
                        seen_pn.add(pn)
                        ordered_parts.append((pn, pm, bclean))
                primary = dict(ordered_parts[0][1])
                base_disp = _smart_display_case(ordered_parts[0][2]) or primary["clean_name"]
                primary["title"] = base_disp
                primary["clean_name"] = base_disp
                primary["duration_sec"] = sum(int(pm.get("duration_sec") or 0) for _, pm, _ in ordered_parts)
                primary["size_bytes"] = sum(int(pm.get("size_bytes") or 0) for _, pm, _ in ordered_parts)
                primary["part_count"] = len(ordered_parts)
                primary["part_paths"] = [str(pm.get("path") or "") for _, pm, _ in ordered_parts if pm.get("path")]
                primary["parts"] = [
                    {
                        "part_num": pn,
                        "uid": str(pm["uid"]),
                        "title": f"Del {pn}",
                        "duration_sec": int(pm.get("duration_sec") or 0),
                        "format_badge": str(pm.get("format_badge") or ""),
                    }
                    for pn, pm, _ in ordered_parts
                ]
                if not primary.get("has_poster"):
                    for _, pm, _ in ordered_parts[1:]:
                        if pm.get("has_poster"):
                            primary["has_poster"] = True
                            break
                self._apply_cached_metadata_to_entry(primary)
                by_uid[str(primary["uid"])] = primary
                merged_standalone.append(primary)
            else:
                for _, pm, _ in p_list:
                    merged_standalone.append(pm)

        # --- PASS D: Slå sammen identiske filmfiler i ulike formater i samme mappe (f.eks. Evil Dead 2.mp4 + .avi) ---
        def _movie_quality_rank(m: dict[str, Any]) -> tuple[int, int, int, int, int]:
            fmt = str(m.get("format_badge") or "").upper()
            fmt_score = 4 if fmt in {"MKV", "MP4"} else (3 if fmt.startswith("DVD") else 2)
            return (
                1 if m.get("imdb_id") else 0,
                1 if m.get("browser_direct_ok") else 0,
                int(m.get("height") or 0),
                fmt_score,
                int(m.get("size_bytes") or 0),
            )

        dup_buckets: dict[tuple[str, str, int], list[dict[str, Any]]] = defaultdict(list)
        for m in merged_standalone:
            phys_p, _ = self._extract_specific_folder_info(m)
            t_fold = _fold_title_for_matching(str(m.get("clean_name") or m.get("title") or ""))
            yr_k = int(m["year"]) if str(m.get("year") or "").isdigit() else 0
            dup_buckets[(phys_p, t_fold, yr_k)].append(m)

        unique_standalone: list[dict[str, Any]] = []
        for (_phys_p, t_fold, _yrk), grp_m in dup_buckets.items():
            if not t_fold or len(grp_m) == 1:
                unique_standalone.extend(grp_m)
                continue
            grp_m.sort(key=_movie_quality_rank, reverse=True)
            best_m = dict(grp_m[0])
            for alt_m in grp_m[1:]:
                for mf in ("imdb_id", "official_title", "description", "starring", "director", "genre", "year"):
                    if not best_m.get(mf) and alt_m.get(mf):
                        best_m[mf] = alt_m[mf]
                if not best_m.get("has_poster") and alt_m.get("has_poster"):
                    best_m["has_poster"] = True
            if len(grp_m) > 1:
                best_m["versions"] = [
                    {
                        "uid": str(vm["uid"]),
                        "format_badge": str(vm.get("format_badge") or "VIDEO"),
                        "quality_badge": str(vm.get("quality_badge") or ""),
                        "size_bytes": int(vm.get("size_bytes") or 0),
                    }
                    for vm in grp_m
                ]
            by_uid[str(best_m["uid"])] = best_m
            unique_standalone.append(best_m)

        # --- PASS E: Bygg Filmsamlinger / Filmserier (Olsenbanden, Rocky, Ringenes Herre, Beverly Hills Cop, Back to the Future...) ---
        collections_map: dict[str, dict[str, Any]] = {}
        assigned_uids: set[str] = set()

        def _register_collection(col_title: str, members: list[dict[str, Any]]) -> None:
            if len(members) < 2:
                return
            c_fold = _fold_title_for_matching(col_title, fold_roman=False)
            c_key = "col-" + (re.sub(r"[^a-z0-9æøå]+", "-", c_fold).strip("-") or "samling")
            grp = collections_map.get(c_key)
            if grp is None:
                grp = {
                    "collection_key": c_key,
                    "title": _smart_display_case(col_title) or col_title,
                    "poster_uid": str(members[0]["uid"]),
                    "_members": [],
                }
                collections_map[c_key] = grp
            existing_ids = {str(x["uid"]) for x in grp["_members"]}
            for mem in members:
                muid = str(mem["uid"])
                assigned_uids.add(muid)
                mem["collection_key"] = c_key
                mem["collection_title"] = grp["title"]
                if muid not in existing_ids:
                    grp["_members"].append(mem)
                    existing_ids.add(muid)

        # E1. Mappe-definerte samlinger (>=2 frittstående filmer i en dedikert samlings-/filmseriemappe)
        folder_mov_groups: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
        for m in unique_standalone:
            phys_p, spec_name = self._extract_specific_folder_info(m)
            col_h = str(m.get("collection_hint") or "").strip()
            if col_h:
                folder_mov_groups[("hint::" + _fold_title_for_matching(col_h), col_h)].append(m)
            elif spec_name:
                clean_col, _ = _canonicalize_series_title(spec_name)
                if clean_col:
                    folder_mov_groups[(phys_p, clean_col)].append(m)

        for (_gk, col_name), m_list in folder_mov_groups.items():
            if len(m_list) >= 2:
                _register_collection(col_name, m_list)

        # E2. Tittel-/Franchise-baserte filmserier på tvers av mapper (Beverly Hills Cop I/II/III, Back to the Future, Bad Boys, Ghostbusters...)
        stem_groups: dict[str, list[tuple[str, dict[str, Any]]]] = defaultdict(list)
        _sequel_tail_re = re.compile(
            r"(?:"
            r"\s*[:–—-]\s+.+"
            r"|\s+(?:part|del|vol\.?|volume|chapter)\s*(?:\d+|[ivx]+).*$"
            r"|\s+(?:[2-9]|i|ii|iii|iv|v|vi|vii|viii)\b.*$"
            r")$",
            re.IGNORECASE,
        )
        for m in unique_standalone:
            if str(m["uid"]) in assigned_uids:
                continue
            raw_t = str(m.get("official_title") or m.get("clean_name") or m.get("title") or "").strip()
            base_stem = _sequel_tail_re.sub("", raw_t).strip(" -–—:.")
            # Unngå altfor generiske 1-ords korte stammer ("The", "A", "Big", "Man", "Fast") med mindre >=4 tegn og ikke stoppord
            s_fold = _fold_title_for_matching(base_stem, fold_roman=False)
            if len(s_fold) < 3 or s_fold in {"the", "man", "girl", "boy", "house", "night", "day", "dead", "good", "bad", "last", "american"}:
                continue
            stem_groups[s_fold].append((base_stem, m))

        for _sfold, pairs in stem_groups.items():
            if len(pairs) < 2:
                continue
            members = [m for _, m in pairs]
            # Krev at minst én film i gruppen faktisk hadde oppfølgertall/undertittel (ikke bare to helt urelaterte filmer med samme ord)
            distinct_folded_full = {_fold_title_for_matching(str(m.get("clean_name") or m.get("title") or "")) for m in members}
            if len(distinct_folded_full) >= 2:
                best_col_title = min((bs for bs, _ in pairs if bs), key=len, default=pairs[0][0])
                _register_collection(best_col_title, members)

        collections_list: list[dict[str, Any]] = []
        for c_key, grp in collections_map.items():
            mems: list[dict[str, Any]] = grp.pop("_members", [])
            mems.sort(key=lambda x: (int(x["year"]) if str(x.get("year") or "").isdigit() else 9999, str(x.get("title") or "").lower()))
            poster_uid = str(mems[0]["uid"])
            for mem in mems:
                if mem.get("has_poster"):
                    poster_uid = str(mem["uid"])
                    break
            years = [int(x["year"]) for x in mems if str(x.get("year") or "").isdigit()]
            year_span = f"{min(years)}–{max(years)}" if len(years) >= 2 and min(years) != max(years) else (str(years[0]) if years else "")
            genres_seen: list[str] = []
            for mem in mems:
                for g_tok in str(mem.get("genre") or "").split(","):
                    gt = g_tok.strip()
                    if gt and gt.lower() not in {x.lower() for x in genres_seen}:
                        genres_seen.append(gt)
            collections_list.append(
                {
                    "collection_key": c_key,
                    "title": grp["title"],
                    "year_span": year_span,
                    "year_min": min(years) if years else None,
                    "year_max": max(years) if years else None,
                    "genre": ", ".join(genres_seen[:8]),
                    "poster_uid": poster_uid,
                    "movie_count": len(mems),
                    "movies": [
                        {
                            "uid": str(x["uid"]),
                            "title": str(x.get("official_title") or x.get("title") or "Film"),
                            "local_title": str(x.get("title") or ""),
                            "year": x.get("year"),
                            "duration_sec": x.get("duration_sec"),
                            "imdb_id": x.get("imdb_id", ""),
                            "format_badge": x.get("format_badge", ""),
                            "quality_badge": x.get("quality_badge", ""),
                            "source_kind": x.get("source_kind", "local"),
                            "has_poster": bool(x.get("has_poster")),
                        }
                        for x in mems
                    ],
                }
            )
        collections_list.sort(key=lambda c: str(c["title"]).lower())

        catalog_out = [*unique_standalone, *final_series_eps]
        catalog_out.sort(
            key=lambda m: (
                str(m.get("series_title") or m.get("title") or "").lower(),
                int(m.get("season_num") or 0),
                int(m.get("episode_num") or 0),
                int(m.get("year") or 0),
            )
        )
        series_list = sorted(series_groups.values(), key=lambda g: str(g["title"]).lower())
        return catalog_out, by_uid, series_list, collections_list

    def _apply_scanned_movies(self, movies: list[dict[str, Any]], *, last_scan_ts: float) -> None:
        raw_snapshot = [dict(m) for m in movies if isinstance(m, dict) and m.get("uid")]
        catalog_out, by_uid, series_list, collections_list = self._group_and_normalize_entries(raw_snapshot)
        with self._lock:
            self._raw_scanned_movies = raw_snapshot
            self._movies_by_uid = by_uid
            self._catalog_list = catalog_out
            self._series_list = series_list
            self._collections_list = collections_list
            if last_scan_ts > 0:
                self._last_scan_ts = last_scan_ts

    def _heal_movie_slot_path(self, entry: dict[str, Any]) -> None:
        """Selvheler NAS-filsti dersom en delt mappe ble migrert fra direkte rotmontering til nas_1..nas_12 før ny skanning er ferdig."""
        if not isinstance(entry, dict) or entry.get("source_kind") != "nas" or not self.nas_root.is_dir():
            return
        cur_p = Path(str(entry.get("path") or ""))
        if cur_p.exists():
            return
        try:
            rel = cur_p.relative_to(self.nas_root)
        except ValueError:
            return
        segs = [s for s in rel.parts if s not in {".", ".."}]
        if not segs:
            return
        stripped = segs[1:] if (len(segs) > 1 and _NAS_SLOT_DIR_RE.match(segs[0].lower())) else segs
        try:
            slot_dirs = [
                d
                for d in sorted(self.nas_root.iterdir(), key=lambda p: p.name)
                if _NAS_SLOT_DIR_RE.match(d.name.lower()) and not d.is_symlink() and d.is_dir()
            ]
        except OSError:
            slot_dirs = []
        for cand in (*(sd.joinpath(*stripped) for sd in slot_dirs), self.nas_root.joinpath(*stripped)):
            try:
                if cand.exists():
                    entry["path"] = str(cand)
                    break
            except OSError:
                continue

    def get_movie(self, movie_uid: str) -> dict[str, Any] | None:
        with self._lock:
            m = self._movies_by_uid.get((movie_uid or "").strip())
        if not m:
            return None
        self._heal_movie_slot_path(m)
        return dict(m)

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
            if self.is_simulator:
                self.scan_now(reason="initial")
            else:
                self.start_background_scan(force=True, reason="initial")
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
                    if k not in {"path", "part_paths"}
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
                "scan": self.get_scan_status(),
                "last_scan_ts": int(self._last_scan_ts),
                "movies": public_movies,
                "series": list(self._series_list),
                "collections": list(self._collections_list),
                "continue_watching": continue_watching[:20],
                "dvd": self.get_dvd_status(),
                "dvd_rip": self.get_dvd_rip_status(),
                "nas_mount": self.get_nas_mount_status(),
                "storage_info": self.get_storage_summary(),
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
                or self._dvd_data_disc_detected
                or self._dvd_disc is not None
            )

    def set_dvd_tv_playing(self, active: bool) -> None:
        with self._dvd_lock:
            changed = self._dvd_playing_tv != bool(active)
            self._dvd_playing_tv = bool(active)
        if changed:
            self._notify_state_changed()

    def set_tv_movie_playing(self, active: bool) -> None:
        with self._dvd_lock:
            self._tv_movie_playing = bool(active)

    def get_dvd_poster_path(self) -> Path | None:
        with self._dvd_lock:
            poster_id = str((self._dvd_disc or {}).get("poster_id") or "").strip()
        if not poster_id or not _MOVIE_UID_SAFE_RE.match(poster_id):
            return None
        p = (self.posters_dir / f"{poster_id}.jpg").resolve()
        try:
            if p.is_file() and p.is_relative_to(self.posters_dir.resolve()):
                return p
        except OSError:
            pass
        return None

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
        while True:
            # Når en plate allerede er ferdig gjenkjent (eller skuffen er tom), poller vi sjeldnere og kun med ikke-blokkerende skuff-ioctl
            with self._dvd_lock:
                has_recognized_dvd = self._dvd_disc is not None
                rip_done_ts = float(self._rip_state.get("completed_at") or 0.0)
            wait_s = 4.0 if has_recognized_dvd else 2.2
            if self._stop_ev.wait(wait_s):
                break
            if self.is_dvd_drive_busy():
                continue
            if self._is_cd_busy_cb and self._is_cd_busy_cb():
                continue
            # Gi USB DVD-drevet 8 sekunders hvile etter ferdig DVD-ripping så laseren og spindelmotoren får kjølt seg ned og parkert
            if rip_done_ts > 0.0 and (time.time() - rip_done_ts) < 8.0:
                continue

            dev_path = Path(self.dvd_device)
            if not dev_path.exists():
                self._dvd_missing_ticks += 1
                if self._dvd_missing_ticks < 3:
                    continue
                changed = False
                with self._dvd_lock:
                    if self._dvd_drive_present or self._dvd_disc is not None or self._dvd_probing or self._dvd_data_disc_detected:
                        changed = True
                    self._dvd_drive_present = False
                    self._dvd_probing = False
                    self._dvd_data_disc_detected = False
                    self._dvd_disc = None
                last_sig = ""
                if changed:
                    self._notify_state_changed()
                continue

            self._dvd_missing_ticks = 0
            drive_st, disc_st = self._query_optical_ioctl(dev_path, need_disc_type=not has_recognized_dvd)
            drv_changed = False
            with self._dvd_lock:
                if not self._dvd_drive_present:
                    self._dvd_drive_present = True
                    drv_changed = True

            # Merk: CDS_DRIVE_NOT_READY (3) eller midlertidig EBUSY (0) når ffmpeg/mpv nettopp lukket /dev/sr0
            # betyr IKKE at platen er tatt ut! Nullstill kun når skuffen faktisk er tom/åpen i >= 2 sykluser.
            if drive_st in {_CDS_NO_DISC, _CDS_TRAY_OPEN}:
                self._dvd_empty_ticks += 1
                if self._dvd_empty_ticks < 2:
                    continue
                cleared = False
                with self._dvd_lock:
                    if self._dvd_disc is not None or self._dvd_probing or self._dvd_data_disc_detected:
                        cleared = True
                    self._dvd_probing = False
                    self._dvd_data_disc_detected = False
                    self._dvd_disc = None
                last_sig = ""
                if drv_changed or cleared:
                    self._notify_state_changed()
                continue

            if drive_st != _CDS_DISC_OK:
                if drv_changed:
                    self._notify_state_changed()
                continue

            self._dvd_empty_ticks = 0
            # VIKTIG: Så lenge skuffen aldri har vært åpnet (_CDS_DISC_OK) og platen allerede er gjenkjent,
            # skal vi ALDRI lese sektorer (_read_iso_volume_label) eller sende SET CD SPEED til /dev/sr0!
            # Da får USB DVD-motoren spinne helt ned i hvile uten å utløse xhci_hcd USB-resets etter lang ripping.
            if has_recognized_dvd:
                if drv_changed:
                    self._notify_state_changed()
                continue

            # Lyd-CD og Mixed-CD eies 100 % av UsbCdController
            if disc_st in {_CDS_AUDIO, _CDS_MIXED}:
                cleared = False
                with self._dvd_lock:
                    if self._dvd_disc is not None or self._dvd_probing or self._dvd_data_disc_detected:
                        cleared = True
                    self._dvd_probing = False
                    self._dvd_data_disc_detected = False
                    self._dvd_disc = None
                last_sig = "audio_cd"
                if drv_changed or cleared:
                    self._notify_state_changed()
                continue

            with self._dvd_lock:
                self._dvd_data_disc_detected = True

            with self._optical_io_lock:
                _lock_optical_dvd_speed(str(dev_path), rate_kb=2077)
                vol_label = self._read_iso_volume_label(dev_path)
            cur_sig = f"data:{disc_st}:{vol_label}"
            if cur_sig == last_sig and self._dvd_disc is not None:
                if drv_changed:
                    self._notify_state_changed()
                continue

            with self._dvd_lock:
                self._dvd_probing = True
            self._notify_state_changed()

            with self._optical_io_lock:
                _lock_optical_dvd_speed(str(dev_path), rate_kb=2077)
                probed = self.probe_dvd_source(dev_path, fallback_label=vol_label)
            if probed is not None:
                last_sig = cur_sig
            with self._dvd_lock:
                self._dvd_probing = False
                if probed is not None:
                    self._dvd_disc = probed
            self._notify_state_changed()

    def _query_optical_ioctl(self, dev_path: Path, *, need_disc_type: bool = True) -> tuple[int, int]:
        with self._optical_io_lock:
            fd = -1
            try:
                fd = os.open(str(dev_path), os.O_RDONLY | os.O_NONBLOCK)
                drive_st = fcntl.ioctl(fd, _CDROM_DRIVE_STATUS, 0)
                if drive_st != _CDS_DISC_OK or not need_disc_type:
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
                            "label": f"Tittel {t_num} ({_fmt_dur_human(dur)} · {chaps} kap.)",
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
        bonus_idx = 0
        for t in titles:
            is_main = int(t["title_num"]) == int(longest_num)
            t["is_main"] = is_main
            if is_main:
                t["name"] = pretty_title
                t["label"] = f"{pretty_title} ({_fmt_dur_human(t['duration_sec'])} · {t['chapters']} kap.)"
            else:
                bonus_idx += 1
                t["name"] = f"Bonusspor {bonus_idx} (Tittel {t['title_num']})"
                t["label"] = f"Bonusspor {bonus_idx} – Tittel {t['title_num']} ({_fmt_dur_human(t['duration_sec'])} · {t['chapters']} kap.)"

        main_t = next((t for t in titles if t["title_num"] == longest_num), titles[0])
        return {
            "raw_label": disc_label or "DVD_VIDEO",
            "title": pretty_title,
            "year": None,
            "starring": "",
            "has_poster": False,
            "poster_id": "",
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
                    self._enrich_dvd_metadata_and_poster(source_path, parsed)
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
            pretty = raw_lbl.replace("_", " ").strip().title() if raw_lbl.isupper() else (raw_lbl.replace("_", " ").strip() or "DVD-Film")
            info: dict[str, Any] = {
                "raw_label": raw_lbl,
                "title": pretty,
                "year": None,
                "starring": "",
                "has_poster": False,
                "poster_id": "",
                "main_title_num": 1,
                "main_duration_sec": dur,
                "titles": [
                    {
                        "title_num": 1,
                        "is_main": True,
                        "name": pretty,
                        "duration_sec": dur,
                        "chapters": chaps,
                        "audio_count": 1,
                        "subtitle_count": 0,
                        "label": f"{pretty} ({_fmt_dur_human(dur)} · {chaps} kap.)",
                    }
                ],
            }
            self._enrich_dvd_main_tracks(source_path, info, preloaded_ffprobe=data)
            self._enrich_dvd_metadata_and_poster(source_path, info)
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
                dvd_info["chapters"] = []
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
                        "-show_chapters",
                        str(source_path),
                    ],
                    capture_output=True,
                    text=True,
                    timeout=18.0,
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
                        "stream_id": str(st.get("id") or "").strip().lower(),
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
                        "stream_id": str(st.get("id") or "").strip().lower(),
                        "mpv_sid": s_i + 1,
                        "codec": cname,
                        "lang": lang.lower() or "und",
                        "label": f"{_human_lang(lang) or f'Undertekst {s_i + 1}'} (DVD)",
                        "is_bitmap": True,
                    }
                )
                s_i += 1

        chaps_out: list[dict[str, Any]] = []
        for idx, ch_obj in enumerate(data.get("chapters") or []):
            if not isinstance(ch_obj, dict):
                continue
            try:
                st_sec = max(0, int(round(float(ch_obj.get("start_time") or 0.0))))
                en_sec = max(st_sec, int(round(float(ch_obj.get("end_time") or st_sec))))
            except (TypeError, ValueError):
                st_sec, en_sec = 0, 0
            c_tags = ch_obj.get("tags") if isinstance(ch_obj.get("tags"), dict) else {}
            raw_ct = str(c_tags.get("title") or "").strip()
            if not raw_ct or re.match(r"^(chapter|scene|kapittel|track)\s*0*\d+$", raw_ct, re.IGNORECASE):
                c_title = f"Kapittel {idx + 1}"
            else:
                c_title = raw_ct[:90]
            chaps_out.append(
                {
                    "num": idx + 1,
                    "index": idx,
                    "title": c_title,
                    "start_sec": st_sec,
                    "end_sec": en_sec,
                    "duration_sec": max(1, en_sec - st_sec),
                }
            )
        if not chaps_out:
            main_dur = max(1, int(dvd_info.get("main_duration_sec") or 0))
            main_num = int(dvd_info.get("main_title_num") or 1)
            main_t = next((t for t in (dvd_info.get("titles") or []) if int(t.get("title_num") or 0) == main_num), None)
            chap_cnt = max(1, int((main_t or {}).get("chapters") or 1))
            step = max(1, main_dur // chap_cnt)
            for idx in range(chap_cnt):
                st_sec = min(main_dur - 1, idx * step) if idx > 0 else 0
                en_sec = main_dur if idx == chap_cnt - 1 else min(main_dur, (idx + 1) * step)
                chaps_out.append(
                    {
                        "num": idx + 1,
                        "index": idx,
                        "title": f"Kapittel {idx + 1}",
                        "start_sec": st_sec,
                        "end_sec": en_sec,
                        "duration_sec": max(1, en_sec - st_sec),
                    }
                )

        dvd_info["audio_tracks"] = auds
        dvd_info["subtitle_tracks"] = subs
        dvd_info["chapters"] = chaps_out

    def _enrich_dvd_metadata_and_poster(self, source_path: Path, dvd_info: dict[str, Any]) -> None:
        raw_lbl = str(dvd_info.get("raw_label") or "DVD_VIDEO").strip()
        main_dur = int(dvd_info.get("main_duration_sec") or 0)
        disc_key = f"{raw_lbl.upper()}::{main_dur}"
        poster_id = "dvd_" + hashlib.sha256(disc_key.encode("utf-8")).hexdigest()[:16]
        dvd_info["poster_id"] = poster_id

        try:
            self.posters_dir.mkdir(parents=True, exist_ok=True)
            self.state_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass

        poster_path = self.posters_dir / f"{poster_id}.jpg"
        cache_file = self.state_dir / "dvd_meta_cache.json"
        meta_cache: dict[str, Any] = {}
        try:
            if cache_file.is_file():
                loaded = json.loads(cache_file.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    meta_cache = loaded
        except (OSError, ValueError):
            meta_cache = {}

        cached_entry = meta_cache.get(disc_key) if isinstance(meta_cache.get(disc_key), dict) else None
        lookup_seed = str(dvd_info.get("title") or raw_lbl).replace("_", " ").strip()

        need_dvd_img = not poster_path.is_file()
        need_dvd_desc = not cached_entry or not cached_entry.get("description")
        if (need_dvd_img or need_dvd_desc) and not self.is_simulator and not _is_generic_dvd_label(raw_lbl):
            online = self._lookup_online_movie_metadata(
                lookup_seed,
                need_image=need_dvd_img,
                need_description=True,
            )
            if online:
                img_bytes = online.get("image_bytes")
                if need_dvd_img and isinstance(img_bytes, (bytes, bytearray)) and len(img_bytes) > 800:
                    try:
                        tmp_p = poster_path.with_suffix(".dl.tmp")
                        tmp_p.write_bytes(bytes(img_bytes))
                        tmp_p.replace(poster_path)
                    except OSError:
                        pass
                cached_entry = {
                    "title": str(online.get("title") or dvd_info.get("title") or lookup_seed).strip()[:160],
                    "year": online.get("year"),
                    "starring": str(online.get("starring") or "").strip()[:140],
                    "director": str(online.get("director") or "").strip()[:100],
                    "genre": str(online.get("genre") or "").strip()[:90],
                    "imdb_id": str(online.get("imdb_id") or "").strip()[:20],
                    "description": str(online.get("description") or "").strip()[:600],
                    "updated_at": int(time.time()),
                }
                meta_cache[disc_key] = cached_entry
                try:
                    tmp_c = cache_file.with_suffix(".json.tmp")
                    tmp_c.write_text(json.dumps(meta_cache, ensure_ascii=False, indent=2), encoding="utf-8")
                    tmp_c.replace(cache_file)
                except OSError:
                    pass

        if cached_entry:
            if cached_entry.get("title"):
                dvd_info["title"] = str(cached_entry["title"]).strip()
            if cached_entry.get("year"):
                try:
                    dvd_info["year"] = int(cached_entry["year"])
                except (TypeError, ValueError):
                    pass
            for dvd_fld in ("starring", "director", "genre", "imdb_id", "description"):
                if cached_entry.get(dvd_fld):
                    dvd_info[dvd_fld] = str(cached_entry[dvd_fld]).strip()

        # Oppdater hovedfilmens tittel/visningsetikett dersom full filmtittel ble beriket
        full_title = str(dvd_info.get("title") or "DVD-Film").strip()
        main_num = int(dvd_info.get("main_title_num") or 1)
        for t in dvd_info.get("titles") or []:
            if int(t.get("title_num") or 0) == main_num:
                t["name"] = full_title
                t["label"] = f"{full_title} ({_fmt_dur_human(int(t.get('duration_sec') or main_dur))} · {int(t.get('chapters') or 1)} kap.)"

        # Offline fallback: trekk ut ett representativt filmbilde fra DVD-en lokalt hvis vi mangler cover-JPEG
        if not poster_path.is_file() and not self.is_simulator and source_path.exists():
            ffmpeg_bin = shutil.which("ffmpeg")
            if ffmpeg_bin:
                seek_pt = min(180, max(12, main_dur // 10)) if main_dur > 25 else 3
                tmp_frame = poster_path.with_suffix(".frame.jpg")
                try:
                    subprocess.run(
                        [
                            ffmpeg_bin,
                            "-nostdin",
                            "-y",
                            "-hide_banner",
                            "-loglevel",
                            "error",
                            "-f",
                            "dvdvideo",
                            "-title",
                            str(main_num),
                            "-ss",
                            str(seek_pt),
                            "-i",
                            str(source_path),
                            "-frames:v",
                            "1",
                            "-vf",
                            "yadif=0:-1:0,scale=480:-2",
                            "-q:v",
                            "4",
                            str(tmp_frame),
                        ],
                        capture_output=True,
                        timeout=16.0,
                        check=False,
                    )
                    if tmp_frame.is_file() and tmp_frame.stat().st_size > 800:
                        tmp_frame.replace(poster_path)
                    elif tmp_frame.exists():
                        tmp_frame.unlink(missing_ok=True)
                except (OSError, subprocess.SubprocessError):
                    tmp_frame.unlink(missing_ok=True)

        dvd_info["has_poster"] = poster_path.is_file()

    def eject_dvd(self) -> dict[str, Any]:
        if self.is_dvd_drive_busy():
            return {"ok": False, "error": "Stopp DVD-avspilling eller ripping før platen løses ut."}
        if self.is_simulator:
            with self._dvd_lock:
                self._dvd_probing = False
                self._dvd_data_disc_detected = False
                self._dvd_disc = None
            self._notify_state_changed()
            return {"ok": True}
        eject_bin = shutil.which("eject")
        if eject_bin:
            res = subprocess.run([eject_bin, self.dvd_device], capture_output=True, text=True, timeout=8.0, check=False)
            if res.returncode == 0:
                with self._dvd_lock:
                    self._dvd_probing = False
                    self._dvd_data_disc_detected = False
                    self._dvd_disc = None
                self._notify_state_changed()
                return {"ok": True}
        fd = -1
        try:
            fd = os.open(self.dvd_device, os.O_RDONLY | os.O_NONBLOCK)
            fcntl.ioctl(fd, _CDROMEJECT, 0)
            with self._dvd_lock:
                self._dvd_probing = False
                self._dvd_data_disc_detected = False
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
        rip_mode: str = "main",
        storage: str = "local",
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

        clean_storage = "nas" if str(storage or "local").strip().lower() == "nas" else "local"
        if clean_storage == "nas":
            nas_st = self.get_nas_mount_status()
            if not nas_st.get("mounted"):
                return {
                    "ok": False,
                    "error": "Film-NAS er ikke tilkoblet. Koble til NAS-mappen først, eller velg Lokal lagring.",
                }
            writable_nas_dir = self._resolve_writable_nas_dir()
            if not writable_nas_dir:
                return {
                    "ok": False,
                    "error": "NAS-mappen er skrivebeskyttet på nettverksserveren. Gi skrivetilgang (Read/Write) på NAS-delingen.",
                }
            target_root = writable_nas_dir
        else:
            self.local_root.mkdir(parents=True, exist_ok=True)
            target_root = self.local_root

        clean_mode = str(rip_mode or "main").strip().lower()
        if clean_mode not in {"main", "all_titles", "title"}:
            clean_mode = "title" if title_num is not None else "main"

        main_num = max(1, int((disc.get("main_title_num") if disc else 1) or 1))
        if clean_mode == "main":
            t_num = main_num
        else:
            t_num = max(1, int(title_num or main_num))

        raw_default_title = ""
        if disc:
            yr = disc.get("year")
            base_t = str(disc.get("title") or "").strip()
            raw_default_title = f"{base_t} ({yr})" if (base_t and yr and str(yr) not in base_t) else base_t
        base_name = (custom_title or raw_default_title or f"DVD_Film_{t_num}").strip()
        safe_name = _UNSAFE_FILENAME_RE.sub(" ", base_name).strip(" ._-")[:120] or f"DVD_Film_{t_num}"
        safe_name = re.sub(r"\s{2,}", " ", safe_name)

        def _alloc_dest(stem_str: str, reserved: set[Path]) -> Path:
            cand = target_root / f"{stem_str}.mkv"
            if cand.exists() or cand in reserved:
                suffix = 2
                while (target_root / f"{stem_str} ({suffix}).mkv").exists() or (target_root / f"{stem_str} ({suffix}).mkv") in reserved:
                    suffix += 1
                cand = target_root / f"{stem_str} ({suffix}).mkv"
            reserved.add(cand)
            return cand

        jobs: list[dict[str, Any]] = []
        reserved_paths: set[Path] = set()
        if clean_mode == "all_titles" and disc and isinstance(disc.get("titles"), list) and len(disc["titles"]) > 1:
            ordered_titles = sorted(
                disc["titles"],
                key=lambda item: (0 if int(item.get("title_num") or 0) == main_num else 1, int(item.get("title_num") or 0)),
            )
            b_idx = 0
            for item in ordered_titles:
                it_num = max(1, int(item.get("title_num") or 1))
                it_dur = max(1, int(item.get("duration_sec") or 0))
                is_m = it_num == main_num
                if is_m:
                    it_stem = safe_name
                else:
                    b_idx += 1
                    it_stem = f"{safe_name} - Bonusspor {b_idx} (Tittel {it_num})"[:135]
                jobs.append(
                    {
                        "title_num": it_num,
                        "duration_sec": it_dur,
                        "dest_path": _alloc_dest(it_stem, reserved_paths),
                        "is_main": is_m,
                    }
                )
        else:
            dur_sec = int(duration_override_sec or 0)
            if not dur_sec and disc:
                for t in disc.get("titles") or []:
                    if int(t.get("title_num") or 0) == t_num:
                        dur_sec = int(t.get("duration_sec") or 0)
                        break
                if not dur_sec:
                    dur_sec = int(disc.get("main_duration_sec") or 0)
            is_m = bool(disc and t_num == main_num)
            if not is_m and disc and not custom_title:
                safe_name = f"{safe_name} - Tittel {t_num}"[:135]
            jobs.append(
                {
                    "title_num": t_num,
                    "duration_sec": dur_sec,
                    "dest_path": _alloc_dest(safe_name, reserved_paths),
                    "is_main": is_m,
                }
            )

        total_dur_sec = sum(int(j["duration_sec"] or 0) for j in jobs)
        min_required_bytes = 700 * 1024 * 1024 if source_override is None else 16 * 1024 * 1024
        try:
            free_bytes = shutil.disk_usage(target_root).free
            if free_bytes < min_required_bytes:
                where_lbl = "NAS-mappen" if clean_storage == "nas" else "lokal lagring"
                return {"ok": False, "error": f"For lite ledig plass på {where_lbl} (krever minst 700 MB ledig)."}
        except OSError:
            pass

        first_dest: Path = jobs[0]["dest_path"]
        self._rip_cancel_ev.clear()
        with self._dvd_lock:
            self._rip_state = {
                "active": True,
                "storage": clean_storage,
                "rip_mode": clean_mode,
                "title_num": int(jobs[0]["title_num"]),
                "job_index": 1,
                "job_total": len(jobs),
                "disc_title": safe_name,
                "output_name": first_dest.name,
                "dest_path": str(first_dest),
                "percent": 1,
                "elapsed_sec": 0,
                "duration_sec": total_dur_sec,
                "error": "",
                "completed_at": 0.0,
            }

        dvd_poster_src = self.get_dvd_poster_path()
        threading.Thread(
            target=self._dvd_rip_worker,
            args=(
                src_device,
                jobs,
                disc,
                clean_storage,
                target_root,
                dvd_poster_src,
                source_override is not None and source_override.is_file(),
            ),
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

    @staticmethod
    def _write_ffmetadata_chapters_file(
        meta_path: Path,
        *,
        movie_title: str,
        year: int | None,
        chapters: list[dict[str, Any]],
    ) -> bool:
        def _esc(val: str) -> str:
            out = str(val or "").replace("\\", "\\\\")
            for ch in ("=", ";", "#", "\n", "\r"):
                out = out.replace(ch, f"\\{ch}")
            return out

        lines = [";FFMETADATA1"]
        if movie_title:
            lines.append(f"title={_esc(movie_title)}")
        if year:
            lines.append(f"date={int(year)}")
        for idx, ch_obj in enumerate(chapters):
            st_ms = max(0, int(round(float(ch_obj.get("start_sec") or 0) * 1000)))
            en_ms = max(st_ms + 1000, int(round(float(ch_obj.get("end_sec") or (st_ms / 1000 + 60)) * 1000)))
            c_title = str(ch_obj.get("title") or f"Kapittel {idx + 1}").strip()
            lines.extend(
                [
                    "[CHAPTER]",
                    "TIMEBASE=1/1000",
                    f"START={st_ms}",
                    f"END={en_ms}",
                    f"title={_esc(c_title)}",
                ]
            )
        try:
            meta_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
            return True
        except OSError:
            return False

    def _dvd_rip_worker(
        self,
        src_device: str,
        jobs: list[dict[str, Any]],
        disc: dict[str, Any] | None,
        storage: str,
        target_root: Path,
        dvd_poster_src: Path | None,
        is_plain_file_fixture: bool = False,
    ) -> None:
        ffmpeg_bin = shutil.which("ffmpeg")
        if not ffmpeg_bin:
            with self._dvd_lock:
                self._rip_state["active"] = False
                self._rip_state["error"] = "FFmpeg mangler på systemet."
            return

        started = time.monotonic()
        if not is_plain_file_fixture and str(src_device).startswith("/dev/"):
            _lock_optical_dvd_speed(str(src_device), rate_kb=2077)

        use_nav_pipe = bool(not is_plain_file_fixture and has_libdvdnav())
        total_dur_all = max(1, sum(int(j.get("duration_sec") or 0) for j in jobs))
        done_dur_before = 0
        completed_paths: list[Path] = []

        for j_idx, job in enumerate(jobs, start=1):
            if self._rip_cancel_ev.is_set():
                break
            title_num = int(job["title_num"])
            dur_sec = int(job.get("duration_sec") or 0)
            dest_path: Path = job["dest_path"]
            is_main = bool(job.get("is_main"))
            part_path = dest_path.with_name(f".{dest_path.stem}.part.mkv")
            meta_path = self.run_dir / f".dvd_rip_meta_{os.getpid()}_{j_idx}.txt"
            try:
                part_path.unlink(missing_ok=True)
            except OSError as exc:
                with self._dvd_lock:
                    self._rip_state["active"] = False
                    self._rip_state["error"] = f"Kunne ikke skrive til lagringsmappen: {exc}"[:220]
                    self._rip_proc = None
                return

            with self._dvd_lock:
                self._rip_state["title_num"] = title_num
                self._rip_state["job_index"] = j_idx
                self._rip_state["output_name"] = dest_path.name
                self._rip_state["dest_path"] = str(dest_path)

            has_meta_file = False
            if is_main and disc and isinstance(disc.get("chapters"), list) and disc["chapters"]:
                self.run_dir.mkdir(parents=True, exist_ok=True)
                has_meta_file = self._write_ffmetadata_chapters_file(
                    meta_path,
                    movie_title=str(disc.get("title") or dest_path.stem),
                    year=disc.get("year") if isinstance(disc.get("year"), int) else None,
                    chapters=disc["chapters"],
                )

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
                    "+genpts",
                ]
                if use_nav_pipe:
                    cmd.extend(["-f", "mpeg", "-probesize", "20M", "-analyzeduration", "20M", "-i", "pipe:0"])
                else:
                    if not is_plain_file_fixture:
                        cmd.extend(["-f", "dvdvideo", "-title", str(title_num)])
                    cmd.extend(["-i", src_device])
                if has_meta_file:
                    cmd.extend(["-f", "ffmetadata", "-i", str(meta_path)])
                cmd.extend(["-map", "0:v:0", "-map", "0:a?", "-map", "0:s?"])
                if has_meta_file:
                    cmd.extend(["-map_metadata", "1", "-map_chapters", "1"])
                if flac_audio_fallback:
                    cmd.extend(["-c:v", "copy", "-c:a", "flac", "-c:s", "copy"])
                else:
                    cmd.extend(["-c", "copy"])
                if is_main and disc:
                    for a_i, atr in enumerate(disc.get("audio_tracks") or []):
                        lang_c = str(atr.get("lang") or "").strip().lower()
                        if lang_c and lang_c != "und" and re.match(r"^[a-z]{2,3}$", lang_c):
                            cmd.extend([f"-metadata:s:a:{a_i}", f"language={lang_c}"])
                    for s_i, strk in enumerate(disc.get("subtitle_tracks") or []):
                        lang_c = str(strk.get("lang") or "").strip().lower()
                        if lang_c and lang_c != "und" and re.match(r"^[a-z]{2,3}$", lang_c):
                            cmd.extend([f"-metadata:s:s:{s_i}", f"language={lang_c}"])
                cmd.extend(["-avoid_negative_ts", "make_zero", "-f", "matroska", "-y", str(part_path)])
                return cmd

            try:
                rc, nav_rc, max_out_s, err_msg = self._run_rip_ffmpeg(
                    _build_cmd(False),
                    dur_sec=dur_sec,
                    done_dur_before=done_dur_before,
                    total_dur_all=total_dur_all,
                    started_mono=started,
                    nav_source=src_device if use_nav_pipe else "",
                    nav_title=title_num,
                )
                if (
                    rc != 0
                    and not self._rip_cancel_ev.is_set()
                    and ("pcm_dvd" in err_msg.lower() or "codec not currently supported" in err_msg.lower())
                ):
                    part_path.unlink(missing_ok=True)
                    rc, nav_rc, max_out_s, err_msg = self._run_rip_ffmpeg(
                        _build_cmd(True),
                        dur_sec=dur_sec,
                        done_dur_before=done_dur_before,
                        total_dur_all=total_dur_all,
                        started_mono=started,
                        nav_source=src_device if use_nav_pipe else "",
                        nav_title=title_num,
                    )
            finally:
                meta_path.unlink(missing_ok=True)

            if self._rip_cancel_ev.is_set():
                part_path.unlink(missing_ok=True)
                with self._dvd_lock:
                    self._rip_state["active"] = False
                    self._rip_state["error"] = "Ripping ble avbrutt."
                    self._rip_proc = None
                return

            # Sikkerhetskontroll: avvis ufullstendige opptak dersom DVD-drevet mistet lesingen midt i filmen!
            incomplete_rip = bool(
                not is_plain_file_fixture
                and dur_sec >= 60
                and max_out_s < (dur_sec * 0.85)
            )
            if rc != 0 or (use_nav_pipe and nav_rc not in (0, None)) or incomplete_rip or not part_path.is_file() or part_path.stat().st_size <= 1024:
                part_path.unlink(missing_ok=True)
                if incomplete_rip or (use_nav_pipe and nav_rc not in (0, None)):
                    got_min = max(0, int(round(max_out_s / 60.0)))
                    exp_min = max(1, int(round(dur_sec / 60.0)))
                    human_err = (
                        f"DVD-lesingen ble avbrutt for tidlig ({got_min} av {exp_min} min lest). "
                        "Sjekk at platen er ren og at USB DVD-spilleren har stabil strøm, og prøv på nytt."
                    )
                else:
                    human_err = (err_msg or "DVD-ripping feilet. Sjekk at platen er ren og lesbar.")[:220]
                with self._dvd_lock:
                    self._rip_state["active"] = False
                    self._rip_state["error"] = human_err
                    self._rip_proc = None
                return

            try:
                part_path.replace(dest_path)
            except OSError as exc:
                part_path.unlink(missing_ok=True)
                with self._dvd_lock:
                    self._rip_state["active"] = False
                    self._rip_state["error"] = f"Kunne ikke fullføre lagring av .mkv: {exc}"[:220]
                    self._rip_proc = None
                return

            completed_paths.append(dest_path)
            done_dur_before += max(1, dur_sec)

            # Kopier DVD-plakat direkte til den nye filmens UID slik at den har cover umiddelbart
            if dvd_poster_src is not None and dvd_poster_src.is_file():
                try:
                    rel_new = str(dest_path.resolve().relative_to(target_root.resolve()))
                    kind_pfx = "nas" if storage == "nas" else "local"
                    new_uid = "mov_" + hashlib.sha256(f"{kind_pfx}::{rel_new}".encode("utf-8")).hexdigest()[:20]
                    self.posters_dir.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(dvd_poster_src, self.posters_dir / f"{new_uid}.jpg")
                except OSError:
                    pass

        with self._dvd_lock:
            self._rip_state["active"] = False
            self._rip_state["percent"] = 100
            self._rip_state["completed_at"] = time.time()
            self._rip_proc = None
        if completed_paths:
            self.start_background_scan(force=True, reason="dvd_rip_done")

    def _run_rip_ffmpeg(
        self,
        cmd: list[str],
        *,
        dur_sec: int,
        done_dur_before: int = 0,
        total_dur_all: int = 0,
        started_mono: float,
        nav_source: str = "",
        nav_title: int = 1,
    ) -> tuple[int, int | None, float, str]:
        nav_proc: subprocess.Popen[bytes] | None = None
        r_fd: int | None = None
        try:
            if nav_source:
                # Lås lesehastighet til rolig ~1.85 MB/s (~1.35x DVD-fart, <300 mA) så USB-broen aldri overbelastes!
                nav_proc, r_fd = spawn_dvd_nav_pipe_process(
                    source_path=nav_source,
                    title_num=nav_title,
                    start_sec=0.0,
                    max_rate_kb=1850,
                )
            proc = subprocess.Popen(
                cmd,
                stdin=r_fd if r_fd is not None else subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
            )
        except OSError as exc:
            if r_fd is not None:
                try:
                    os.close(r_fd)
                except OSError:
                    pass
            if nav_proc is not None and nav_proc.poll() is None:
                try:
                    nav_proc.terminate()
                except OSError:
                    pass
            return 1, 1, 0.0, str(exc)
        finally:
            if r_fd is not None:
                try:
                    os.close(r_fd)
                except OSError:
                    pass

        with self._dvd_lock:
            self._rip_proc = proc

        max_out_sec = 0.0
        denom_dur = max(1, total_dur_all or dur_sec)
        try:
            if proc.stdout is not None:
                for line in proc.stdout:
                    if self._rip_cancel_ev.is_set():
                        for p_kill in (nav_proc, proc):
                            if p_kill is not None:
                                try:
                                    p_kill.terminate()
                                except OSError:
                                    pass
                        break
                    if line.startswith("out_time_us=") or line.startswith("out_time_ms="):
                        raw_val = line.split("=", 1)[1].strip()
                        if raw_val.lstrip("-").isdigit():
                            cur_s = max(0.0, int(raw_val) / 1_000_000.0)
                            if cur_s > max_out_sec:
                                max_out_sec = cur_s
                            agg_s = done_dur_before + min(float(max(1, dur_sec)), cur_s)
                            pct = min(99, max(1, int(round((agg_s / denom_dur) * 100)))) if denom_dur > 0 else 50
                            with self._dvd_lock:
                                self._rip_state["percent"] = pct
                                self._rip_state["elapsed_sec"] = int(time.monotonic() - started_mono)

            stderr_txt = ""
            if proc.stderr is not None:
                try:
                    stderr_txt = proc.stderr.read()
                except OSError:
                    pass
        finally:
            if proc.stdout is not None:
                try:
                    proc.stdout.close()
                except OSError:
                    pass
            if proc.stderr is not None:
                try:
                    proc.stderr.close()
                except OSError:
                    pass

        rc = proc.wait()
        nav_rc: int | None = None
        if nav_proc is not None:
            if nav_proc.poll() is None:
                try:
                    nav_proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    try:
                        nav_proc.terminate()
                        nav_proc.wait(timeout=1.0)
                    except (OSError, subprocess.TimeoutExpired):
                        try:
                            nav_proc.kill()
                        except OSError:
                            pass
            nav_rc = nav_proc.returncode
        return rc, nav_rc, max_out_sec, stderr_txt.strip()

    # -------------------------------------------------------------------------
    # Sletting og Flytting av Videoer mellom Lokal lagring og NAS
    # -------------------------------------------------------------------------
    def _stop_hls_sessions_for_movie(self, movie_uid: str) -> None:
        sids_to_stop: list[str] = []
        with self._lock:
            for sid, sess in self._hls_sessions.items():
                if str(sess.get("spec_sig") or "").startswith(f"movie:{movie_uid}:"):
                    sids_to_stop.append(sid)
        for sid in sids_to_stop:
            self.stop_hls_session(sid)

    @staticmethod
    def _cleanup_empty_parents(child_dir: Path, stop_root: Path) -> None:
        try:
            stop_res = stop_root.resolve()
            cur = child_dir.resolve()
            while cur != stop_res and cur.is_relative_to(stop_res):
                if cur.parent == stop_res and _NAS_SLOT_DIR_RE.match(cur.name):
                    break
                if any(cur.iterdir()):
                    break
                cur.rmdir()
                cur = cur.parent
        except OSError:
            pass

    def _find_companion_subtitles(self, video_path: Path, allowed_root: Path) -> list[Path]:
        out: list[Path] = []
        if not video_path.is_file():
            return out
        parent = video_path.parent
        stem_low = video_path.stem.lower()
        sidecar_exts = SUBTITLE_EXTS | {".sub"}
        try:
            root_res = allowed_root.resolve(strict=True)
            for p in parent.iterdir():
                if p.is_symlink() or not p.is_file():
                    continue
                if p.suffix.lower() not in sidecar_exts:
                    continue
                p_stem = p.stem.lower()
                if p_stem == stem_low or p_stem.startswith(stem_low + "."):
                    p_res = p.resolve(strict=True)
                    if p_res.is_relative_to(root_res):
                        out.append(p_res)
        except OSError:
            pass
        return out

    def _evict_movie_from_memory(self, uid: str, *, clear_progress: bool = True) -> None:
        with self._lock:
            remaining = [m for m in self._catalog_list if str(m.get("uid") or "") != uid]
            if clear_progress:
                for prof_map in self._progress_by_profile.values():
                    prof_map.pop(uid, None)
        self._apply_scanned_movies(remaining, last_scan_ts=time.time())
        self._save_index_cache()
        if clear_progress:
            self._persist_progress()
        self._notify_state_changed()

    def delete_movie(self, movie_uid: str) -> dict[str, Any]:
        uid = (movie_uid or "").strip()
        if not _MOVIE_UID_SAFE_RE.match(uid):
            return {"ok": False, "error": "Ugyldig film-ID."}
        mov = self.get_movie(uid)
        if not mov:
            return {"ok": True, "deleted_uid": uid, "already_deleted": True, "title": ""}

        src_kind = str(mov.get("source_kind") or "")
        if src_kind not in {"local", "nas"}:
            return {"ok": False, "error": "Kun filmer på lokal lagring eller tilkoblet NAS kan slettes herfra."}

        allowed_root = self.nas_root if src_kind == "nas" else self.local_root
        raw_path = Path(str(mov.get("path") or ""))
        try:
            is_sym = raw_path.is_symlink()
        except OSError:
            is_sym = False
        if is_sym:
            return {"ok": False, "error": "Symlinker kan ikke slettes."}

        try:
            root_res = allowed_root.resolve(strict=True)
        except OSError as exc:
            return {"ok": False, "error": f"Lagringsmappen er midlertidig utilgjengelig: {exc}"}

        try:
            src_res = raw_path.resolve(strict=True)
        except FileNotFoundError:
            # Filen er allerede slettet på disken – fjern oppføringen fra katalogen slik at sanntidsbildet stemmer!
            try:
                (self.posters_dir / f"{uid}.jpg").unlink(missing_ok=True)
            except OSError:
                pass
            self._evict_movie_from_memory(uid, clear_progress=True)
            return {
                "ok": True,
                "deleted_uid": uid,
                "already_deleted": True,
                "title": mov.get("title") or raw_path.name,
            }
        except OSError as exc:
            return {"ok": False, "error": f"Kunne ikke lese videofilen ({exc})."}

        if src_res == root_res or not src_res.is_relative_to(root_res):
            return {"ok": False, "error": "Ugyldig filsti utenfor filmbiblioteket."}

        if src_kind == "nas" and not os.access(src_res.parent, os.W_OK):
            return {
                "ok": False,
                "error": "NAS-mappen er skrivebeskyttet på nettverksserveren. Gi skrivetilgang (Read/Write) på NAS-delingen for å slette.",
            }

        self._stop_hls_sessions_for_movie(uid)
        sidecars = self._find_companion_subtitles(src_res, root_res)

        try:
            if src_res.is_dir():
                shutil.rmtree(src_res)
            else:
                src_res.unlink()
            for sc in sidecars:
                try:
                    sc.unlink(missing_ok=True)
                except OSError:
                    pass
            self._cleanup_empty_parents(src_res.parent, root_res)
        except FileNotFoundError:
            pass
        except PermissionError:
            return {
                "ok": False,
                "error": "Tilgang avvist ved sletting. Sjekk at NAS-delingen tillater skriving/sletting.",
            }
        except OSError as exc:
            return {"ok": False, "error": f"Kunne ikke slette videofilen: {exc}"}

        # Rydd tilhørende plakat, oppdater minnekatalogen umiddelbart (< 1 ms) og kjør deretter feilsikker bakgrunnssynk
        try:
            (self.posters_dir / f"{uid}.jpg").unlink(missing_ok=True)
        except OSError:
            pass
        self._evict_movie_from_memory(uid, clear_progress=True)
        self.start_background_scan(force=True, reason="movie_delete")
        return {"ok": True, "deleted_uid": uid, "title": mov.get("title") or src_res.name}

    def move_movie(self, movie_uid: str, target_storage: str) -> dict[str, Any]:
        uid = (movie_uid or "").strip()
        if not _MOVIE_UID_SAFE_RE.match(uid):
            return {"ok": False, "error": "Ugyldig film-ID."}
        dest_kind = str(target_storage or "").strip().lower()
        if dest_kind not in {"local", "nas"}:
            return {"ok": False, "error": "Målplassering må være 'local' eller 'nas'."}

        mov = self.get_movie(uid)
        if not mov:
            return {"ok": False, "error": "Fant ikke filmen i biblioteket."}
        src_kind = str(mov.get("source_kind") or "")
        if src_kind not in {"local", "nas"}:
            return {"ok": False, "error": "Kun videoer på lokal lagring eller NAS kan flyttes."}
        if src_kind == dest_kind:
            return {"ok": False, "error": "Videoen ligger allerede på valgt lagringssted."}
        if mov.get("is_dvd_folder"):
            return {"ok": False, "error": "Rå VIDEO_TS-mapper støtter ikke direkte flytting (lagre som .mkv først)."}

        writable_nas_dst: Path | None = None
        if dest_kind == "nas":
            nas_st = self.get_nas_mount_status()
            if not nas_st.get("mounted"):
                return {"ok": False, "error": "Film-NAS er ikke tilkoblet. Koble til NAS under Innstillinger → Lagring først."}
            writable_nas_dst = self._resolve_writable_nas_dir()
            if not writable_nas_dst:
                return {
                    "ok": False,
                    "error": "NAS-mappen er skrivebeskyttet på nettverksserveren. Gi skrivetilgang (Read/Write) på NAS-delingen.",
                }

        src_root = self.nas_root if src_kind == "nas" else self.local_root
        dst_root = (writable_nas_dst or self.nas_root) if dest_kind == "nas" else self.local_root
        dst_root.mkdir(parents=True, exist_ok=True)

        raw_src = Path(str(mov.get("path") or ""))
        if raw_src.is_symlink():
            return {"ok": False, "error": "Symlinker kan ikke flyttes."}
        try:
            src_root_res = src_root.resolve(strict=True)
            dst_root_res = dst_root.resolve(strict=True)
            src_res = raw_src.resolve(strict=True)
        except OSError:
            return {"ok": False, "error": "Videofilen ble ikke funnet på kildeplasseringen."}

        if not src_res.is_file() or not src_res.is_relative_to(src_root_res):
            return {"ok": False, "error": "Ugyldig kildesti."}
        if src_kind == "nas" and not os.access(src_res.parent, os.W_OK):
            return {
                "ok": False,
                "error": "Kildemappen på NAS er skrivebeskyttet, så filen kan ikke flyttes bort fra NAS.",
            }

        rel_path = src_res.relative_to(src_root_res)
        if any(part.startswith(".") or part in {".."} for part in rel_path.parts):
            return {"ok": False, "error": "Ugyldig relativ filsti."}
        if src_kind == "nas" and len(rel_path.parts) > 1 and _NAS_SLOT_DIR_RE.match(rel_path.parts[0]):
            rel_path = Path(*rel_path.parts[1:])

        dst_path = (dst_root_res / rel_path).resolve(strict=False)
        if not dst_path.is_relative_to(dst_root_res):
            return {"ok": False, "error": "Ugyldig målsti."}
        if dst_path.exists():
            suf = 2
            while True:
                cand = dst_path.with_name(f"{dst_path.stem} ({suf}){dst_path.suffix}")
                if not cand.exists():
                    dst_path = cand
                    break
                suf += 1

        try:
            src_size = src_res.stat().st_size
            free_dst = shutil.disk_usage(dst_root_res).free
            reserve_b = 128 * 1024 * 1024 if not self.is_simulator else 1024 * 1024
            if free_dst < src_size + reserve_b:
                where_lbl = "NAS" if dest_kind == "nas" else "lokal lagring"
                return {"ok": False, "error": f"For lite ledig plass på {where_lbl} til å flytte videofilen."}
        except OSError as exc:
            return {"ok": False, "error": f"Kunne ikke kontrollere ledig lagringsplass: {exc}"}

        self._stop_hls_sessions_for_movie(uid)
        sidecars = self._find_companion_subtitles(src_res, src_root_res)
        tmp_dst = dst_path.parent / f".{dst_path.name}.moving.part"

        try:
            dst_path.parent.mkdir(parents=True, exist_ok=True)
            tmp_dst.unlink(missing_ok=True)
            with src_res.open("rb") as f_in, tmp_dst.open("wb") as f_out:
                shutil.copyfileobj(f_in, f_out, length=1024 * 1024)
                f_out.flush()
                os.fsync(f_out.fileno())
            if tmp_dst.stat().st_size != src_size:
                tmp_dst.unlink(missing_ok=True)
                return {"ok": False, "error": "Størrelseskontroll feilet under kopiering – originalfilen er urørt."}
            os.replace(tmp_dst, dst_path)

            # Flytt eventuelle tilhørende undertekstfiler (.srt/.vtt/.ass)
            for sc in sidecars:
                sc_dst = dst_path.parent / sc.name
                try:
                    if not sc_dst.exists():
                        shutil.copyfile(sc, sc_dst)
                    sc.unlink(missing_ok=True)
                except OSError:
                    pass

            # Kun etter 100 % verifisert målfil slettes kildefilen
            src_res.unlink()
            self._cleanup_empty_parents(src_res.parent, src_root_res)
        except PermissionError:
            tmp_dst.unlink(missing_ok=True)
            return {
                "ok": False,
                "error": "Tilgang avvist på NAS-mappen. Sjekk at NAS-delingen har skrivetilgang (Read/Write).",
            }
        except OSError as exc:
            tmp_dst.unlink(missing_ok=True)
            return {"ok": False, "error": f"Flytting feilet: {exc}"}

        # Migrer plakat og seerfremdrift til ny UID slik at cover og avspillingsposisjon beholdes
        new_rel_str = str(dst_path.resolve().relative_to(dst_root_res))
        new_uid = "mov_" + hashlib.sha256(f"{dest_kind}::{new_rel_str}".encode("utf-8")).hexdigest()[:20]
        old_poster = self.posters_dir / f"{uid}.jpg"
        new_poster = self.posters_dir / f"{new_uid}.jpg"
        if _safe_is_file(old_poster):
            try:
                old_poster.replace(new_poster)
            except OSError:
                pass
        with self._lock:
            for prof_map in self._progress_by_profile.values():
                if uid in prof_map:
                    entry = dict(prof_map.pop(uid))
                    entry["movie_uid"] = new_uid
                    prof_map[new_uid] = entry
        self._persist_progress()

        # Oppdater minnekatalogen direkte slik at sanntidsbildet alltid er oppdatert umiddelbart
        new_entry = self._build_movie_entry(dest_kind, dst_root_res, dst_path.resolve())
        with self._lock:
            updated_list = [m for m in self._catalog_list if str(m.get("uid") or "") != uid]
            if new_entry is not None:
                updated_list.append(new_entry)
        self._apply_scanned_movies(updated_list, last_scan_ts=time.time())
        self._save_index_cache()
        self._notify_state_changed()
        self.start_background_scan(force=True, reason="movie_move")
        return {
            "ok": True,
            "old_uid": uid,
            "new_uid": new_uid,
            "target_storage": dest_kind,
            "title": mov.get("title") or dst_path.name,
        }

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
        force_transcode: bool = False,
        use_dvd_pipe: bool = False,
    ) -> tuple[list[str], str]:
        """Bygger optimalisert FFmpeg-kommando for remux eller sanntids transkoding til fragmentert MP4."""
        ffmpeg_bin = shutil.which("ffmpeg") or "/usr/bin/ffmpeg"
        seek = max(0.0, float(start_sec or 0.0))
        a_idx = max(0, int(audio_idx or 0))
        fmp4_flags = "frag_keyframe+empty_moov+default_base_moof+negative_cts_offsets"

        cmd = [ffmpeg_bin, "-nostdin", "-hide_banner", "-loglevel", "error", "-fflags", "+genpts"]

        if kind == "dvd":
            with self._dvd_lock:
                disc_snap = dict(self._dvd_disc) if self._dvd_disc else None
            burn_sub_id = resolve_dvd_sub_stream_int(disc_snap, burn_sub_key)
            burn_pos: int | None = None
            if burn_sub_key.startswith("bmp_"):
                try:
                    burn_pos = int(burn_sub_key.split("_", 1)[1])
                except ValueError:
                    burn_pos = None

            if use_dvd_pipe:
                cmd.extend(["-f", "mpeg", "-probesize", "6M", "-analyzeduration", "6M", "-i", "pipe:0"])
                audio_map_spec = f"0:#{resolve_dvd_audio_stream_hex(disc_snap, a_idx)}?"
                sub_filter_spec = f"[0:#0x{burn_sub_id:02x}]" if burn_sub_id is not None else None
            else:
                if seek > 0.5:
                    cmd.extend(["-ss", f"{seek:.2f}"])
                cmd.extend(["-f", "dvdvideo", "-title", str(max(1, int(dvd_title or 1))), "-i", self.dvd_device])
                audio_map_spec = f"0:a:{a_idx}?"
                sub_filter_spec = f"[0:s:{burn_pos}]" if burn_pos is not None else None

            dvd_base_vf = "yadif=0:-1:0,scale=trunc(iw*sar/2)*2:ih,setsar=1"
            if sub_filter_spec is not None:
                cmd.extend(
                    [
                        "-filter_complex",
                        f"[0:v:0]{dvd_base_vf}[base];{sub_filter_spec}[base]scale2ref[sub][base_ref];"
                        f"[base_ref][sub]overlay=eof_action=pass:repeatlast=0,scale='min(1280,iw)':-2,format=yuv420p[v]",
                        "-map",
                        "[v]",
                    ]
                )
            else:
                cmd.extend(["-map", "0:v:0", "-vf", f"{dvd_base_vf},scale='min(1280,iw)':-2,format=yuv420p"])
            cmd.extend(
                [
                    "-map",
                    audio_map_spec,
                    "-c:v",
                    "libx264",
                    "-preset",
                    "ultrafast",
                    "-profile:v",
                    "main",
                    "-level:v",
                    "4.1",
                    "-pix_fmt",
                    "yuv420p",
                    "-crf",
                    "22",
                    "-maxrate",
                    "4200k",
                    "-bufsize",
                    "8400k",
                    "-g",
                    "50",
                    "-af",
                    "aresample=async=1:min_hard_comp=0.100",
                    "-c:a",
                    "aac",
                    "-ar",
                    "48000",
                    "-ac",
                    "2",
                    "-b:a",
                    "192k",
                    "-f",
                    "mp4",
                    "-movflags",
                    fmp4_flags,
                    "pipe:1",
                ]
            )
            return cmd, "transcode"

        assert movie is not None
        src_path = str(movie["path"])
        is_dvd_folder = bool(
            movie.get("is_dvd_folder")
            or movie.get("is_dvd_image")
            or src_path.lower().endswith((".iso", ".img"))
        )
        dvd_main_t = max(1, int(movie.get("dvd_main_title") or 1))
        v_codec = str(movie.get("video_codec") or "").lower()
        v_level = int(movie.get("video_level") or 0)
        pix_fmt = str(movie.get("pix_fmt") or "").lower()

        burn_sub_pos: int | None = None
        if burn_sub_key:
            for s in movie.get("subtitle_tracks") or []:
                if str(s.get("key")) == burn_sub_key and s.get("is_bitmap"):
                    burn_sub_pos = int(s.get("ff_sub_pos") or 0)
                    break

        can_remux_video = bool(
            not force_transcode
            and not is_dvd_folder
            and v_codec == "h264"
            and (v_level <= 0 or v_level <= 42)
            and pix_fmt in {"yuv420p", "yuvj420p", ""}
            and burn_sub_pos is None
        )

        folder_pipe = bool(is_dvd_folder and use_dvd_pipe)
        folder_sub_id = resolve_dvd_sub_stream_int(movie, burn_sub_key) if folder_pipe else None
        if folder_pipe:
            cmd.extend(["-f", "mpeg", "-probesize", "6M", "-analyzeduration", "6M", "-i", "pipe:0"])
            audio_map_spec = f"0:#{resolve_dvd_audio_stream_hex(movie, a_idx)}?"
            sub_filter_spec = f"[0:#0x{folder_sub_id:02x}]" if folder_sub_id is not None else None
        else:
            if seek > 0.5:
                cmd.extend(["-ss", f"{seek:.2f}"])
            if burn_sub_pos is not None and not is_dvd_folder:
                mw = max(720, int(movie.get("width") or 1280))
                mh = max(480, int(movie.get("height") or 720))
                cmd.extend(["-canvas_size", f"{mw}x{mh}"])
            if is_dvd_folder:
                cmd.extend(["-f", "dvdvideo", "-title", str(dvd_main_t), "-i", src_path])
            else:
                cmd.extend(["-i", src_path])
            audio_map_spec = f"0:a:{a_idx}?"
            sub_filter_spec = f"[0:s:{burn_sub_pos}]" if burn_sub_pos is not None else None

        if can_remux_video:
            cmd.extend(
                [
                    "-map",
                    "0:v:0",
                    "-map",
                    audio_map_spec,
                    "-c:v",
                    "copy",
                    "-af",
                    "aresample=async=1:min_hard_comp=0.100",
                    "-c:a",
                    "aac",
                    "-ar",
                    "48000",
                    "-ac",
                    "2",
                    "-b:a",
                    "192k",
                    "-f",
                    "mp4",
                    "-movflags",
                    fmp4_flags,
                    "pipe:1",
                ]
            )
            return cmd, "remux"

        pre_vf = "yadif=0:-1:0,scale=trunc(iw*sar/2)*2:ih,setsar=1" if is_dvd_folder else "null"
        if sub_filter_spec is not None:
            cmd.extend(
                [
                    "-filter_complex",
                    f"[0:v:0]{pre_vf}[base];{sub_filter_spec}[base]scale2ref[sub][base_ref];"
                    f"[base_ref][sub]overlay=eof_action=pass:repeatlast=0,scale='min(1280,iw)':-2,format=yuv420p[v]",
                    "-map",
                    "[v]",
                ]
            )
        elif is_dvd_folder:
            cmd.extend(["-map", "0:v:0", "-vf", f"{pre_vf},scale='min(1280,iw)':-2,format=yuv420p"])
        else:
            cmd.extend(["-map", "0:v:0", "-vf", "scale='min(1280,iw)':-2,format=yuv420p"])

        cmd.extend(
            [
                "-map",
                audio_map_spec,
                "-c:v",
                "libx264",
                "-preset",
                "ultrafast",
                "-profile:v",
                "main",
                "-level:v",
                "4.1",
                "-pix_fmt",
                "yuv420p",
                "-crf",
                "22",
                "-maxrate",
                "4200k",
                "-bufsize",
                "8400k",
                "-g",
                "50",
                "-af",
                "aresample=async=1:min_hard_comp=0.100",
                "-c:a",
                "aac",
                "-ar",
                "48000",
                "-ac",
                "2",
                "-b:a",
                "192k",
                "-f",
                "mp4",
                "-movflags",
                fmp4_flags,
                "pipe:1",
            ]
        )
        return cmd, "transcode"

    def build_ffmpeg_hls_command(
        self,
        *,
        out_dir: Path,
        kind: str,
        movie: dict[str, Any] | None = None,
        dvd_title: int = 1,
        start_sec: float = 0.0,
        audio_idx: int = 0,
        burn_sub_key: str = "",
        force_transcode: bool = False,
        use_dvd_pipe: bool = False,
    ) -> tuple[list[str], str]:
        """Bygger mobilvennlig FFmpeg HLS-strøm (.m3u8 + 3s MPEG-TS-segmenter) for iPhone/iOS Safari og Android."""
        ffmpeg_bin = shutil.which("ffmpeg") or "/usr/bin/ffmpeg"
        seek = max(0.0, float(start_sec or 0.0))
        a_idx = max(0, int(audio_idx or 0))
        seg_tmpl = str(out_dir / "seg_%05d.ts")
        m3u8_path = str(out_dir / "index.m3u8")

        cmd = [ffmpeg_bin, "-nostdin", "-hide_banner", "-loglevel", "error", "-fflags", "+genpts"]
        hls_tail = [
            "-af",
            "aresample=async=1:min_hard_comp=0.100",
            "-c:a",
            "aac",
            "-ar",
            "48000",
            "-ac",
            "2",
            "-b:a",
            "160k",
            "-max_muxing_queue_size",
            "1024",
            "-f",
            "hls",
            "-hls_time",
            "3",
            "-hls_list_size",
            "0",
            "-hls_playlist_type",
            "event",
            "-hls_flags",
            "independent_segments+temp_file",
            "-hls_segment_filename",
            seg_tmpl,
            m3u8_path,
        ]

        if kind == "dvd":
            with self._dvd_lock:
                disc_snap = dict(self._dvd_disc) if self._dvd_disc else None
            burn_sub_id = resolve_dvd_sub_stream_int(disc_snap, burn_sub_key)
            burn_pos: int | None = None
            if burn_sub_key.startswith("bmp_"):
                try:
                    burn_pos = int(burn_sub_key.split("_", 1)[1])
                except ValueError:
                    burn_pos = None

            if use_dvd_pipe:
                cmd.extend(["-f", "mpeg", "-probesize", "6M", "-analyzeduration", "6M", "-i", "pipe:0"])
                audio_map_spec = f"0:#{resolve_dvd_audio_stream_hex(disc_snap, a_idx)}?"
                sub_filter_spec = f"[0:#0x{burn_sub_id:02x}]" if burn_sub_id is not None else None
            else:
                if seek > 0.5:
                    cmd.extend(["-ss", f"{seek:.2f}"])
                cmd.extend(["-f", "dvdvideo", "-title", str(max(1, int(dvd_title or 1))), "-i", self.dvd_device])
                audio_map_spec = f"0:a:{a_idx}?"
                sub_filter_spec = f"[0:s:{burn_pos}]" if burn_pos is not None else None

            dvd_base_vf = "yadif=0:-1:0,scale=trunc(iw*sar/2)*2:ih,setsar=1"
            if sub_filter_spec is not None:
                cmd.extend(
                    [
                        "-filter_complex",
                        f"[0:v:0]{dvd_base_vf}[base];{sub_filter_spec}[base]scale2ref[sub][base_ref];"
                        f"[base_ref][sub]overlay=eof_action=pass:repeatlast=0,scale='min(1280,iw)':-2,format=yuv420p[v]",
                        "-map",
                        "[v]",
                    ]
                )
            else:
                cmd.extend(["-map", "0:v:0", "-vf", f"{dvd_base_vf},scale='min(1280,iw)':-2,format=yuv420p"])
            cmd.extend(
                [
                    "-map",
                    audio_map_spec,
                    "-c:v",
                    "libx264",
                    "-preset",
                    "ultrafast",
                    "-profile:v",
                    "main",
                    "-level:v",
                    "4.1",
                    "-pix_fmt",
                    "yuv420p",
                    "-crf",
                    "23",
                    "-maxrate",
                    "3600k",
                    "-bufsize",
                    "7200k",
                    "-g",
                    "75",
                    "-keyint_min",
                    "75",
                    "-sc_threshold",
                    "0",
                    *hls_tail,
                ]
            )
            return cmd, "transcode"

        assert movie is not None
        src_path = str(movie["path"])
        is_dvd_folder = bool(
            movie.get("is_dvd_folder")
            or movie.get("is_dvd_image")
            or src_path.lower().endswith((".iso", ".img"))
        )
        dvd_main_t = max(1, int(movie.get("dvd_main_title") or 1))
        v_codec = str(movie.get("video_codec") or "").lower()
        v_level = int(movie.get("video_level") or 0)
        pix_fmt = str(movie.get("pix_fmt") or "").lower()

        burn_sub_pos: int | None = None
        if burn_sub_key:
            for s in movie.get("subtitle_tracks") or []:
                if str(s.get("key")) == burn_sub_key and s.get("is_bitmap"):
                    burn_sub_pos = int(s.get("ff_sub_pos") or 0)
                    break

        can_remux_video = bool(
            not force_transcode
            and not is_dvd_folder
            and v_codec == "h264"
            and (v_level <= 0 or v_level <= 42)
            and pix_fmt in {"yuv420p", "yuvj420p", ""}
            and burn_sub_pos is None
        )

        folder_pipe = bool(is_dvd_folder and use_dvd_pipe)
        folder_sub_id = resolve_dvd_sub_stream_int(movie, burn_sub_key) if folder_pipe else None
        if folder_pipe:
            cmd.extend(["-f", "mpeg", "-probesize", "6M", "-analyzeduration", "6M", "-i", "pipe:0"])
            audio_map_spec = f"0:#{resolve_dvd_audio_stream_hex(movie, a_idx)}?"
            sub_filter_spec = f"[0:#0x{folder_sub_id:02x}]" if folder_sub_id is not None else None
        else:
            if seek > 0.5:
                cmd.extend(["-ss", f"{seek:.2f}"])
            if burn_sub_pos is not None and not is_dvd_folder:
                mw = max(720, int(movie.get("width") or 1280))
                mh = max(480, int(movie.get("height") or 720))
                cmd.extend(["-canvas_size", f"{mw}x{mh}"])
            if is_dvd_folder:
                cmd.extend(["-f", "dvdvideo", "-title", str(dvd_main_t), "-i", src_path])
            else:
                cmd.extend(["-i", src_path])
            audio_map_spec = f"0:a:{a_idx}?"
            sub_filter_spec = f"[0:s:{burn_sub_pos}]" if burn_sub_pos is not None else None

        if can_remux_video:
            cmd.extend(
                [
                    "-map",
                    "0:v:0",
                    "-map",
                    audio_map_spec,
                    "-c:v",
                    "copy",
                    "-bsf:v",
                    "h264_mp4toannexb",
                    *hls_tail,
                ]
            )
            return cmd, "remux"

        pre_vf = "yadif=0:-1:0,scale=trunc(iw*sar/2)*2:ih,setsar=1" if is_dvd_folder else "null"
        if sub_filter_spec is not None:
            cmd.extend(
                [
                    "-filter_complex",
                    f"[0:v:0]{pre_vf}[base];{sub_filter_spec}[base]scale2ref[sub][base_ref];"
                    f"[base_ref][sub]overlay=eof_action=pass:repeatlast=0,scale='min(1280,iw)':-2,format=yuv420p[v]",
                    "-map",
                    "[v]",
                ]
            )
        elif is_dvd_folder:
            cmd.extend(["-map", "0:v:0", "-vf", f"{pre_vf},scale='min(1280,iw)':-2,format=yuv420p"])
        else:
            cmd.extend(["-map", "0:v:0", "-vf", "scale='min(1280,iw)':-2,format=yuv420p"])

        cmd.extend(
            [
                "-map",
                audio_map_spec,
                "-c:v",
                "libx264",
                "-preset",
                "ultrafast",
                "-profile:v",
                "main",
                "-level:v",
                "4.1",
                "-pix_fmt",
                "yuv420p",
                "-crf",
                "23",
                "-maxrate",
                "3600k",
                "-bufsize",
                "7200k",
                "-g",
                "75",
                "-keyint_min",
                "75",
                "-sc_threshold",
                "0",
                *hls_tail,
            ]
        )
        return cmd, "transcode"

    def _resume_proc_if_stopped(self, sess: dict[str, Any]) -> None:
        proc = sess.get("proc")
        if sess.get("sigstopped") and proc is not None and proc.poll() is None:
            try:
                os.kill(proc.pid, signal.SIGCONT)
            except OSError:
                pass
            sess["sigstopped"] = False

    def stop_all_dvd_browser_streams(self, except_hls_sid: str = "") -> None:
        """Frigjør fysisk DVD-stasjon (/dev/sr0) umiddelbart før ny DVD-strøm i nettleser eller på HDMI-TV."""
        with self._lock:
            dvd_hls_sids = [
                k for k, v in self._hls_sessions.items()
                if v.get("is_dvd") and k != except_hls_sid
            ]
            dvd_procs = list(self._active_dvd_stream_procs)
            self._active_dvd_stream_procs.clear()
        for d_sid in dvd_hls_sids:
            self.stop_hls_session(d_sid)
        for p in dvd_procs:
            if p.poll() is None:
                try:
                    p.terminate()
                    p.wait(timeout=1.0)
                except (OSError, subprocess.TimeoutExpired):
                    try:
                        p.kill()
                    except OSError:
                        pass

    def stop_hls_session(self, sid: str) -> None:
        clean_sid = (sid or "").strip()
        if not _HLS_SID_SAFE_RE.match(clean_sid):
            return
        with self._lock:
            sess = self._hls_sessions.pop(clean_sid, None)
        if not sess:
            return
        self._resume_proc_if_stopped(sess)
        nav_proc = sess.get("nav_proc")
        if nav_proc is not None and nav_proc.poll() is None:
            try:
                nav_proc.terminate()
                nav_proc.wait(timeout=1.0)
            except (OSError, subprocess.TimeoutExpired):
                try:
                    nav_proc.kill()
                except OSError:
                    pass
        proc = sess.get("proc")
        if proc is not None:
            if proc.poll() is None:
                try:
                    proc.terminate()
                    proc.wait(timeout=1.2)
                except (OSError, subprocess.TimeoutExpired):
                    try:
                        proc.kill()
                    except OSError:
                        pass
            for pipe_s in (proc.stdout, proc.stderr):
                if pipe_s is not None:
                    try:
                        pipe_s.close()
                    except OSError:
                        pass
        if sess.get("is_dvd"):
            with self._dvd_lock:
                self._dvd_active_streams = max(0, self._dvd_active_streams - 1)
        out_dir = sess.get("dir")
        if isinstance(out_dir, Path):
            shutil.rmtree(out_dir, ignore_errors=True)

    def touch_hls_segment(self, sid: str, seg_name: str) -> bool:
        clean_sid = (sid or "").strip()
        m_seg = _HLS_SEG_SAFE_RE.match((seg_name or "").strip())
        if not _HLS_SID_SAFE_RE.match(clean_sid) or not m_seg:
            return False
        seg_idx = int(m_seg.group(1))
        with self._lock:
            sess = self._hls_sessions.get(clean_sid)
            if not sess:
                return False
            sess["last_access_mono"] = time.monotonic()
            if seg_idx > int(sess.get("last_seg_idx", 0)):
                sess["last_seg_idx"] = seg_idx
            if int(sess.get("highest_seg_idx", 0)) - seg_idx <= 12:
                self._resume_proc_if_stopped(sess)
        return True

    def _hls_housekeeping_loop(self) -> None:
        """Strupe- og oppryddingstråd for HLS: holder RAM-bruk i /run/midio/movie_hls under ~25 MB uansett filmlengde."""
        while not self._stop_ev.wait(0.75):
            now = time.monotonic()
            expired_sids: list[str] = []
            with self._lock:
                sids = list(self._hls_sessions.keys())
            for sid in sids:
                with self._lock:
                    sess = self._hls_sessions.get(sid)
                    if not sess:
                        continue
                    age = now - float(sess.get("last_access_mono") or now)
                    if age > 900.0:
                        expired_sids.append(sid)
                        continue
                    out_dir: Path = sess["dir"]
                    last_req = int(sess.get("last_seg_idx") or 0)
                    proc = sess.get("proc")

                seg_nums: list[int] = []
                try:
                    for p in out_dir.iterdir():
                        m = _HLS_SEG_SAFE_RE.match(p.name)
                        if m:
                            seg_nums.append(int(m.group(1)))
                except OSError:
                    continue

                highest = max(seg_nums) if seg_nums else 0
                evict_before = last_req - 6
                if evict_before > 0:
                    for s_num in seg_nums:
                        if s_num < evict_before:
                            try:
                                (out_dir / f"seg_{s_num:05d}.ts").unlink(missing_ok=True)
                            except OSError:
                                pass

                with self._lock:
                    cur_sess = self._hls_sessions.get(sid)
                    if not cur_sess or proc is None or proc.poll() is not None:
                        continue
                    cur_sess["highest_seg_idx"] = highest
                    ahead = highest - int(cur_sess.get("last_seg_idx") or 0)
                    if ahead >= 16 and not cur_sess.get("sigstopped"):
                        try:
                            os.kill(proc.pid, signal.SIGSTOP)
                            cur_sess["sigstopped"] = True
                        except OSError:
                            pass
                    elif ahead <= 12 and cur_sess.get("sigstopped"):
                        self._resume_proc_if_stopped(cur_sess)

            for exp_sid in expired_sids:
                self.stop_hls_session(exp_sid)

    def ensure_hls_playlist(self, req: dict[str, Any]) -> dict[str, Any]:
        """Starter eller gjenbruker sanntids HLS-økt og returnerer klar .m3u8 så snart første segment er skrevet."""
        sid = str(req.get("sid") or "").strip()
        if not _HLS_SID_SAFE_RE.match(sid):
            return {"ok": False, "error": "Ugyldig HLS-sesjons-ID."}
        prev_sid = str(req.get("prev_sid") or "").strip()
        if prev_sid and prev_sid != sid and _HLS_SID_SAFE_RE.match(prev_sid):
            self.stop_hls_session(prev_sid)

        kind = str(req.get("kind") or "movie").strip().lower()
        movie_uid = str(req.get("movie_uid") or "").strip()
        dvd_title = max(1, int(req.get("dvd_title") or 1))
        start_sec = max(0.0, float(req.get("start_sec") or 0.0))
        audio_idx = max(0, int(req.get("audio_idx") or 0))
        burn_sub_key = str(req.get("burn_sub_key") or "").strip()[:32]
        force_transcode = bool(req.get("force_transcode", False))
        spec_sig = f"{kind}:{movie_uid}:{dvd_title}:{start_sec:.1f}:{audio_idx}:{burn_sub_key}:{int(force_transcode)}"

        with self._hls_spawn_lock:
            need_spawn = False
            evict_sids: list[str] = []
            with self._lock:
                existing = self._hls_sessions.get(sid)
                existing_proc = existing.get("proc") if existing else None
                if existing and existing.get("spec_sig") == spec_sig and existing_proc is not None and existing_proc.poll() is None:
                    existing["last_access_mono"] = time.monotonic()
                    out_dir = existing["dir"]
                else:
                    if existing:
                        evict_sids.append(sid)
                    need_spawn = True
                    while len(self._hls_sessions) - len(evict_sids) >= 2:
                        oldest_sid = min(
                            (k for k in self._hls_sessions if k not in evict_sids),
                            key=lambda k: float(self._hls_sessions[k].get("last_access_mono") or 0.0),
                        )
                        evict_sids.append(oldest_sid)
                    out_dir = self.hls_root / sid

            for esid in evict_sids:
                self.stop_hls_session(esid)

            if need_spawn:
                mov: dict[str, Any] | None = None
                is_dvd_stream = False
                disc_snap: dict[str, Any] | None = None
                if kind == "dvd":
                    self.stop_all_dvd_browser_streams(except_hls_sid=sid)
                    with self._dvd_lock:
                        if self._rip_state.get("active"):
                            return {"ok": False, "error": "DVD-platen rippes akkurat nå."}
                        if not self._dvd_disc and not Path(self.dvd_device).exists():
                            return {"ok": False, "error": "Ingen DVD-plate tilgjengelig."}
                        disc_snap = dict(self._dvd_disc) if self._dvd_disc else None
                        self._dvd_active_streams += 1
                        is_dvd_stream = True
                    _lock_optical_dvd_speed(self.dvd_device, rate_kb=2077)
                else:
                    mov = self.get_movie(movie_uid)
                    if not mov or not self.is_safe_media_path(Path(mov["path"])):
                        return {"ok": False, "error": "Fant ikke filmen."}

                shutil.rmtree(out_dir, ignore_errors=True)
                out_dir.mkdir(parents=True, exist_ok=True)
                try:
                    os.chmod(self.hls_root, 0o755)
                    os.chmod(out_dir, 0o755)
                except OSError:
                    pass

                is_mov_dvd_src = bool(
                    mov
                    and (
                        mov.get("is_dvd_folder")
                        or mov.get("is_dvd_image")
                        or str(mov.get("path") or "").lower().endswith((".iso", ".img"))
                    )
                )
                use_dvd_pipe = bool(
                    not self.is_simulator
                    and has_libdvdnav()
                    and (kind == "dvd" or is_mov_dvd_src)
                )
                cmd, mode = self.build_ffmpeg_hls_command(
                    out_dir=out_dir,
                    kind=kind,
                    movie=mov,
                    dvd_title=dvd_title,
                    start_sec=start_sec,
                    audio_idx=audio_idx,
                    burn_sub_key=burn_sub_key,
                    force_transcode=force_transcode,
                    use_dvd_pipe=use_dvd_pipe,
                )
                nav_proc: subprocess.Popen[bytes] | None = None
                r_fd: int | None = None
                try:
                    if use_dvd_pipe:
                        sub_meta = disc_snap if kind == "dvd" else mov
                        dummy_sub = resolve_dvd_sub_stream_int(sub_meta, burn_sub_key)
                        nav_src = self.dvd_device if kind == "dvd" else str(mov["path"])  # type: ignore[index]
                        nav_t = dvd_title if kind == "dvd" else max(1, int((mov or {}).get("dvd_main_title") or 1))
                        nav_proc, r_fd = spawn_dvd_nav_pipe_process(
                            source_path=nav_src,
                            title_num=nav_t,
                            start_sec=start_sec,
                            dummy_sub_id=dummy_sub,
                        )
                    proc = subprocess.Popen(
                        cmd,
                        stdin=r_fd if r_fd is not None else subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.PIPE,
                        umask=0o022,
                    )
                except OSError as exc:
                    if nav_proc is not None and nav_proc.poll() is None:
                        try:
                            nav_proc.terminate()
                        except OSError:
                            pass
                    if is_dvd_stream:
                        with self._dvd_lock:
                            self._dvd_active_streams = max(0, self._dvd_active_streams - 1)
                    shutil.rmtree(out_dir, ignore_errors=True)
                    return {"ok": False, "error": f"Kunne ikke starte HLS-motor: {exc}"}
                finally:
                    if r_fd is not None:
                        try:
                            os.close(r_fd)
                        except OSError:
                            pass

                with self._lock:
                    self._hls_sessions[sid] = {
                        "sid": sid,
                        "spec_sig": spec_sig,
                        "mode": mode,
                        "dir": out_dir,
                        "proc": proc,
                        "nav_proc": nav_proc,
                        "is_dvd": is_dvd_stream,
                        "sigstopped": False,
                        "last_seg_idx": 0,
                        "highest_seg_idx": 0,
                        "last_access_mono": time.monotonic(),
                    }

        m3u8_file = out_dir / "index.m3u8"
        wait_limit = 24.0 if kind == "dvd" else 12.0
        deadline = time.monotonic() + wait_limit
        while time.monotonic() < deadline and not self._stop_ev.is_set():
            if m3u8_file.is_file():
                try:
                    txt = m3u8_file.read_text(encoding="utf-8", errors="replace")
                    if "#EXTM3U" in txt and (
                        "seg_00001.ts" in txt
                        or "#EXT-X-ENDLIST" in txt
                        or (".ts" in txt and (deadline - time.monotonic()) < 3.0)
                    ):
                        return {"ok": True, "sid": sid, "m3u8": txt}
                except OSError:
                    pass
            with self._lock:
                cur_s = self._hls_sessions.get(sid)
                cur_p = cur_s.get("proc") if cur_s else None
            if cur_p is not None and cur_p.poll() is not None:
                err_txt = ""
                if cur_p.stderr is not None:
                    try:
                        err_txt = cur_p.stderr.read().decode("utf-8", errors="replace").strip()[-220:]
                    except OSError:
                        pass
                # Automatisk fallback til full transkoding dersom H.264-remux feilet på sær MKV/MP4-bitstrøm
                if not force_transcode and cur_s and cur_s.get("mode") == "remux":
                    self.stop_hls_session(sid)
                    return self.ensure_hls_playlist({**req, "force_transcode": True})
                self.stop_hls_session(sid)
                return {"ok": False, "error": err_txt or "FFmpeg kunne ikke klargjøre HLS-strømmen."}
            time.sleep(0.08)

        return {"ok": False, "error": "Tidsavbrudd under oppstart av mobilvideostrøm."}

    def _handle_stream_client(self, conn: socket.socket) -> None:
        proc: subprocess.Popen[bytes] | None = None
        nav_proc: subprocess.Popen[bytes] | None = None
        r_fd: int | None = None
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
            force_transcode = bool(req.get("force_transcode", False))

            mov: dict[str, Any] | None = None
            disc_snap: dict[str, Any] | None = None
            dvd_title = max(1, int(req.get("dvd_title") or 1))

            if kind == "dvd":
                self.stop_all_dvd_browser_streams()
                with self._dvd_lock:
                    if self._rip_state.get("active"):
                        conn.sendall(b'{"ok":false,"error":"DVD-platen rippes akkurat na."}\n')
                        return
                    if not self._dvd_disc and not Path(self.dvd_device).exists():
                        conn.sendall(b'{"ok":false,"error":"Ingen DVD-plate tilgjengelig."}\n')
                        return
                    disc_snap = dict(self._dvd_disc) if self._dvd_disc else None
                    self._dvd_active_streams += 1
                    is_dvd_stream = True
                _lock_optical_dvd_speed(self.dvd_device, rate_kb=2077)
            else:
                uid = str(req.get("movie_uid") or "").strip()
                mov = self.get_movie(uid)
                if not mov or not self.is_safe_media_path(Path(mov["path"])):
                    conn.sendall(b'{"ok":false,"error":"Fant ikke filmen."}\n')
                    return

            is_mov_dvd_src = bool(
                mov
                and (
                    mov.get("is_dvd_folder")
                    or mov.get("is_dvd_image")
                    or str(mov.get("path") or "").lower().endswith((".iso", ".img"))
                )
            )
            use_dvd_pipe = bool(
                not self.is_simulator
                and has_libdvdnav()
                and (kind == "dvd" or is_mov_dvd_src)
            )
            cmd, mode = self.build_ffmpeg_stream_command(
                kind=kind,
                movie=mov,
                dvd_title=dvd_title,
                start_sec=start_sec,
                audio_idx=audio_idx,
                burn_sub_key=burn_sub_key,
                force_transcode=force_transcode,
                use_dvd_pipe=use_dvd_pipe,
            )

            # Høyst 2 samtidige FFmpeg-strømmer (frigjør umiddelbart forrige ved spoling)
            with self._lock:
                while len(self._active_stream_procs) >= 2:
                    old_p = self._active_stream_procs.pop(0)
                    try:
                        old_p.terminate()
                    except OSError:
                        pass

            if use_dvd_pipe:
                sub_meta = disc_snap if kind == "dvd" else mov
                dummy_sub = resolve_dvd_sub_stream_int(sub_meta, burn_sub_key)
                nav_src = self.dvd_device if kind == "dvd" else str(mov["path"])  # type: ignore[index]
                nav_t = dvd_title if kind == "dvd" else max(1, int((mov or {}).get("dvd_main_title") or 1))
                nav_proc, r_fd = spawn_dvd_nav_pipe_process(
                    source_path=nav_src,
                    title_num=nav_t,
                    start_sec=start_sec,
                    dummy_sub_id=dummy_sub,
                )
            proc = subprocess.Popen(
                cmd,
                stdin=r_fd if r_fd is not None else subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                bufsize=0,
            )
            if r_fd is not None:
                try:
                    os.close(r_fd)
                except OSError:
                    pass
                r_fd = None
            with self._lock:
                self._active_stream_procs.append(proc)
                if is_dvd_stream:
                    self._active_dvd_stream_procs.append(proc)
                    if nav_proc is not None:
                        self._active_dvd_stream_procs.append(nav_proc)

            conn.settimeout(30.0)
            hdr = json.dumps({"ok": True, "mode": mode, "content_type": "video/mp4"}) + "\n"
            conn.sendall(hdr.encode("utf-8"))

            assert proc.stdout is not None
            out_fd = proc.stdout.fileno()
            while not self._stop_ev.is_set():
                data = os.read(out_fd, 65536)
                if not data:
                    break
                conn.sendall(data)
        except (BrokenPipeError, ConnectionResetError, TimeoutError, OSError, ValueError):
            pass
        finally:
            if r_fd is not None:
                try:
                    os.close(r_fd)
                except OSError:
                    pass
            if is_dvd_stream:
                with self._dvd_lock:
                    self._dvd_active_streams = max(0, self._dvd_active_streams - 1)
            for p_clean in (nav_proc, proc):
                if p_clean is not None:
                    with self._lock:
                        if p_clean in self._active_stream_procs:
                            self._active_stream_procs.remove(p_clean)
                        if p_clean in self._active_dvd_stream_procs:
                            self._active_dvd_stream_procs.remove(p_clean)
                    if p_clean.poll() is None:
                        try:
                            p_clean.terminate()
                            p_clean.wait(timeout=1.5)
                        except (OSError, subprocess.TimeoutExpired):
                            try:
                                p_clean.kill()
                            except OSError:
                                pass
            try:
                conn.close()
            except OSError:
                pass

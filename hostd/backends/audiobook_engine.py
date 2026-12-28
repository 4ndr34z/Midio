"""Dedikert Lydbok-motor for Midio (100 % isolert fra OwnTone/FLAC-musikkbiblioteket).

Funksjoner:
- Indekserer enkeltfils lydbøker (.m4b, .m4a, .mp3 med ID3 CHAP, .opus, .ogg, .flac, .aac, .wav)
  og mappebaserte lydbøker (inkl. CD1/CD2-undermapper, .cue, desc.txt, metadata.json og Calibre/EPUB .opf).
- Ekstraherer kapitler med kumulativ tidslinje, bokbeskrivelse, forfatter, innleser og omslagsbilde.
- Håndterer sikker SMB/CIFS og NFS NAS-montering på /var/lib/midio/audiobooks-nas via root-hook.
- Flerdisks Lydbok-CD -> .m4b-ripper (cdparanoia + FFMETADATA1 kapitler + faststart .m4b).
"""

from __future__ import annotations

from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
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
import unicodedata
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Callable

from hostd.backends.scan_governor import (
    low_priority_subprocess_preexec,
    throttled_media_probe_slot,
)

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
DESC_FILENAMES = ("desc.txt", "description.txt", "summary.txt", "about.txt", "info.txt", "book.txt")
READER_FILENAMES = ("reader.txt", "narrator.txt", "innleser.txt")

_IGNORED_SCAN_DIRS = {
    "__pycache__",
    "__macosx",
    "@eadir",
    "@recycle",
    "#recycle",
    ".@__thumb",
    "$recycle.bin",
    "system volume information",
    "lost+found",
    "filmer",
    "movies",
    "serier",
    "tv-serier",
    "tv series",
    "musikkvideoer",
    "music videos",
    "video_ts",
}

_DISC_DIR_RE = re.compile(
    r"^(?:"
    r"(?:cd|disc|disk|plate|del|part|pt|vol|volume|kapittel|kap|chapter|ch|chapters|side|tape|kassett)\b.*"
    r"|(?:mp3|m4b|m4a|flac|ogg|opus|audio|lyd|files|filer|tracks|spor)"
    r"|\d{1,3}(?:\s*[-_.]\s*\d{1,3})?"
    r")$",
    re.IGNORECASE,
)
_PART_FILE_RE = re.compile(
    r"(?:\b(?:cd|disc|disk|plate|del|part|pt|kapittel|kap|chapter|ch|track|spor)\s*[-_.]?\s*\d+\b|^\s*\d{1,4}\s*[-_.\s])",
    re.IGNORECASE,
)
_GENERIC_CONTAINER_DIRS = {
    "audiobooks",
    "audiobook",
    "lydboker",
    "lydbøker",
    "lydbok",
    "books",
    "boker",
    "bøker",
    "media",
    "nas",
    "smb",
    "share",
    "downloads",
    "incoming",
    "norsk",
    "norske",
    "english",
    "engelsk",
    "barn",
    "ungdom",
    "voksen",
    "krim",
    "romaner",
    "fakta",
    "biografier",
    "fantasy",
    "sci-fi",
}
_NOISE_EXACT_VALUES = {
    "unknown",
    "unknown album",
    "unknown artist",
    "unknown title",
    "ukjent",
    "ukjent album",
    "ukjent artist",
    "ukjent forfatter",
    "various",
    "various artists",
    "audiobook",
    "audiobooks",
    "lydbok",
    "lydbøker",
    "lydboker",
    "untitled",
    "no title",
    "none",
    "n/a",
    "null",
    "other",
    "diverse",
    "title",
    "artist",
    "album",
    "author",
    "writer",
    "narrator",
    "va",
    "v.a.",
    "v.a",
    "track",
    "spor",
}
_PURE_TRACK_OR_CODE_RE = re.compile(
    r"^(?:"
    r"(?:track|audiotrack|spor|chapter|kapittel|kap|ch|part|del|cd|disc|disk|plate|file|fil|side)\s*[-_.#]?\s*\d+(?:\s*(?:av|of|/|-)\s*\d+)?"
    r"|\d{1,5}(?:\s*(?:av|of|/|-)\s*\d{1,5})?"
    r"|b0[0-9a-z]{8}(?:_[a-z0-9]+)?"
    r"|(?:97[89][-_ ]?)?\d{9}[\dxX]"
    r")$",
    re.IGNORECASE,
)
_MACHINE_STEM_RE = re.compile(
    r"(?:^[a-z0-9]{2,6}[-_]\d{6,}|_r\d+$|\b\d{2,3}\s*kbps\b|\b(?:cbr|vbr|lame\d|fhg|eac|flac|mp3|m4b)\b|(?:_[a-z0-9]+){3,})",
    re.IGNORECASE,
)
_TRAILING_DISC_OR_PART_RE = re.compile(
    r"(?:"
    r"(?:[\s\-–—:,/(\[_]+(?:cd|disc|disk|plate|del|part|pt|vol|volume|kapittel|kap|chapter|ch|track|spor)\.?\s*(?:\d+|[ivxlcdm]+)(?:\s*(?:av|of|/|-|_)\s*\d+)?(?:\s*[-–—_]\s*\d{1,3})?\s*[\])]?)"
    r"|(?:\s*[\[(]\s*\d{1,3}\s*(?:av|of|/|_)\s*\d{1,3}\s*[\])])"
    r"|(?:\s+0\d{3,4})"
    r")+\s*$",
    re.IGNORECASE,
)
_EXPLICIT_PART_MARKER_RE = re.compile(
    r"(?:\b(?:cd|disc|disk|plate|del|part|pt)\s*\.?\s*0*\d{1,3}(?:\s*(?:av|of|/|-|_)\s*\d{1,3})?\b|\(\s*\d{1,3}\s*(?:av|of|/|_)\s*\d{1,3}\s*\))",
    re.IGNORECASE,
)
_DUP_COPY_SUFFIX_RE = re.compile(
    r"(?:\s+\d|\s*\(\d+\)|\s*[-_]\s*copy)\s*$",
    re.IGNORECASE,
)
_LRC_TIMESTAMP_RE = re.compile(r"\[\d{1,2}:\d{2}(?:[.:]\d{1,3})?\]")
_EDITION_TAG_NOISE_RE = re.compile(
    r"(?:\s*[\[(]\s*(?:unabridged|abridged|lydbok|audiobook|norsk\s+lydbok|complete|komplett|mp3|m4b|m4a|flac|ogg|opus|\d{2,3}\s*kbps|vbr|cbr)\s*[\])]"
    r"|\s*[-–—]+\s*(?:norsk\s+lydbok|svensk\s+ljudbok|dansk\s+lydbog|unabridged\s+audiobook|lydbok|audiobook)\s*$)",
    re.IGNORECASE,
)
_ENCODER_COMMENT_NOISE_RE = re.compile(
    r"^(?:[0-9a-fA-F]{8}(?:\s+[0-9a-fA-F]{8}){3,}|lame\d|lavf\d|exactaudiocopy|fre:ac|handbrake|itunes|encoded\s+by\b|ripped\s+by\b|http://|https://|www\.)",
    re.IGNORECASE,
)
_NARRATOR_IN_TEXT_RE = re.compile(
    r"(?:^|[\s(;,/|\]\-–—])(?:lest\s+av|innlest\s+av|opplest\s+av|innleser|oppleser|read\s+by|narrated\s+by|narrator|voiced\s+by)\s*[:\-]?\s*([A-ZÆØÅÄÖÜ][\wÆØÅæøåÄÖÜäöüß.'’\-]+(?:\s+[A-ZÆØÅÄÖÜa-zæøåäöü][\wÆØÅæøåÄÖÜäöüß.'’\-]+){0,4})",
    re.IGNORECASE,
)
_NAT_SPLIT_RE = re.compile(r"(\d+)")
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_UNSAFE_FS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
_COVER_ID_RE = re.compile(r"^ab_[a-f0-9]{20}$")
_NAS_SLOT_DIR_RE = re.compile(r"^nas_[a-z0-9]{1,16}$")
_AB_INDEX_SCHEMA_VERSION = 2
_TRAILING_DISC_SUBDIR_RE = re.compile(
    r"^(.+?)[\s\-–—._(\[]+\b(?:cd|disc|disk|plate|del|part|pt)\.?\s*0*(\d{1,3})(?:\s*(?:av|of|/|-)\s*\d{1,3})?\s*[\])]?$",
    re.IGNORECASE,
)
_BOOK_SERIES_COLON_RE = re.compile(
    r"^(.{3,}?)\s*[:–—]\s*(.{2,}?),\s*(?:book|bok|del|part|vol\.?|volume|#)\s*0*(\d{1,3}(?:\.\d+)?)\s*$",
    re.IGNORECASE,
)
_BOOK_SERIES_DASH_PAREN_RE = re.compile(
    r"^(.{3,}?)\s+[-–—]\s+(.{2,}?)\s*[\[(]\s*(?:(?:book|bok|del|#)\s*)?0*(\d{1,2})\s*[\])]\s*$",
    re.IGNORECASE,
)
_BOOK_HASH_OR_BOK_NUM_RE = re.compile(
    r"(?:\s+#0*(\d{1,3})\b|\s*[\[(]\s*(?:bok|book|#)\s*0*(\d{1,3})\s*[\])]|^\s*(?:bok|book)\s*0*(\d{1,3})\s*[-–—:.]+\s*)",
    re.IGNORECASE,
)


def _is_nas_virtual_root(d: Path, root: Path) -> bool:
    return d == root or (d.parent == root and bool(_NAS_SLOT_DIR_RE.match(d.name)))


def _nfc(text: str) -> str:
    raw = text or ""
    if "Ã" in raw or "Â" in raw:
        try:
            repaired = raw.encode("latin-1").decode("utf-8")
            if "Ã" not in repaired and "\ufffd" not in repaired:
                raw = repaired
        except (UnicodeEncodeError, UnicodeDecodeError):
            pass
    return unicodedata.normalize("NFC", raw)


def _fold_ab_search_key(text: str) -> str:
    s = unicodedata.normalize("NFKD", _nfc(text).lower())
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    s = s.replace("ø", "o").replace("æ", "a").replace("ß", "ss").replace("&", " og ")
    s = re.sub(r"aa", "a", s)
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return " ".join(s.split())


def _is_disc_or_part_subdir(dir_name: str, parent_name: str = "") -> bool:
    clean_d = _nfc(dir_name).strip()
    if _DISC_DIR_RE.match(clean_d):
        return True
    m_tr = _TRAILING_DISC_SUBDIR_RE.match(clean_d)
    if m_tr and parent_name:
        pre_f = _fold_ab_search_key(m_tr.group(1))
        par_f = _fold_ab_search_key(parent_name)
        if pre_f and par_f and (pre_f == par_f or pre_f.endswith(" " + par_f) or par_f.endswith(" " + pre_f)):
            return True
    return False


def _natural_key(text: str) -> list[Any]:
    return [int(tok) if tok.isdigit() else tok.lower() for tok in _NAT_SPLIT_RE.split(_nfc(text))]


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


def _parse_cue_header_meta(cue_path: Path) -> dict[str, str]:
    """Leser bokens toppnivå TITLE og PERFORMER fra .cue-header (før første FILE/TRACK)."""
    try:
        raw = cue_path.read_text(encoding="utf-8", errors="replace")[:65536]
    except OSError:
        return {}
    meta: dict[str, str] = {}
    for line in raw.splitlines():
        s = line.strip()
        if re.match(r"^(?:FILE|TRACK)\b", s, re.IGNORECASE):
            break
        m_ti = re.match(r'^TITLE\s+"?([^"]+)"?$', s, re.IGNORECASE)
        if m_ti and m_ti.group(1).strip():
            meta["title"] = m_ti.group(1).strip()[:240]
            continue
        m_pe = re.match(r'^PERFORMER\s+"?([^"]+)"?$', s, re.IGNORECASE)
        if m_pe and m_pe.group(1).strip():
            meta["author"] = m_pe.group(1).strip()[:180]
    return meta


def _parse_nfo_sidecar(nfo_path: Path) -> dict[str, str]:
    """Ekstraherer strukturert bokmetadata (Tittel, Forfatter, Innleser, Serie, Beskrivelse) fra .nfo / info.txt."""
    try:
        raw = nfo_path.read_text(encoding="utf-8", errors="replace")[:131072]
    except OSError:
        return {}

    out: dict[str, str] = {}
    desc_lines: list[str] = []
    in_desc_section = False

    key_map = {
        "title": "title",
        "book title": "title",
        "book": "title",
        "tittel": "title",
        "boktittel": "title",
        "author": "author",
        "authors": "author",
        "written by": "author",
        "writer": "author",
        "forfatter": "author",
        "narrator": "narrator",
        "narrated by": "narrator",
        "read by": "narrator",
        "reader": "narrator",
        "innleser": "narrator",
        "oppleser": "narrator",
        "lest av": "narrator",
        "series": "series",
        "serie": "series",
    }

    for raw_ln in raw.splitlines():
        ln = raw_ln.strip()
        # Hopp over dekorative ASCII-rammer i .nfo-filer
        if not ln or len(set(ln)) <= 2 and all(not ch.isalnum() for ch in ln):
            if in_desc_section and desc_lines and desc_lines[-1] != "":
                desc_lines.append("")
            continue

        m_kv = re.match(r"^([A-Za-zÆØÅæøå ]{3,22})\s*[:.\-]+\s*(.+)$", ln)
        if m_kv:
            k_low = re.sub(r"\s+", " ", m_kv.group(1).strip().lower())
            val = m_kv.group(2).strip(" .:-")
            if k_low in ("description", "summary", "synopsis", "plot", "beskrivelse", "omtale", "handling"):
                in_desc_section = True
                if val:
                    desc_lines.append(val)
                continue
            mapped = key_map.get(k_low)
            if mapped and val:
                in_desc_section = False
                out.setdefault(mapped, val[:240])
                continue

        if in_desc_section:
            desc_lines.append(ln)

    if desc_lines:
        cleaned_d = _clean_description("\n".join(desc_lines))
        if len(cleaned_d) >= 25:
            out["description"] = cleaned_d
    return out


def _is_noise_or_raw_filename(value: str, raw_stems: set[str] | None = None) -> bool:
    """Avgjør om en streng ser ut som et rått filnavn, spornummer, maskinkode eller tom plassholder."""
    s = (value or "").strip()
    if not s:
        return True
    low = re.sub(r"\s+", " ", s.lower()).strip(" ._-")
    if not low or low in _NOISE_EXACT_VALUES:
        return True
    if Path(low).suffix in AUDIOBOOK_EXTS:
        return True
    if _PURE_TRACK_OR_CODE_RE.match(low):
        return True
    if _MACHINE_STEM_RE.search(s):
        return True
    # Avvis strenger som har mange underscores og null mellomrom (typiske rå filnavn)
    if "_" in s and " " not in s and len(s) >= 6:
        return True
    if raw_stems and low in raw_stems:
        # Hvis verdien er 100 % identisk med filstammen OG inneholder ledende spornummer eller tekniske tegn
        if re.match(r"^\d{1,4}\s*[-_.]", s) or "_" in s:
            return True
    return False


_LOWERCASE_NAME_PARTICLES = {"van", "von", "der", "den", "ten", "ter", "del", "della", "de", "af", "av", "og", "och", "and", "da", "di", "du", "la", "le"}


def _clean_person_name(raw: str) -> str:
    s = re.sub(r"\s+", " ", _nfc(raw).strip()).strip(" -–—,:;|/")
    if not s:
        return ""
    # Fjern rolle-etiketter og serienummerstøy som "(forfatter)", "#3", "Bok 6"
    s = re.sub(r"\s*[\[(]\s*(?:author|forfatter|narrator|innleser|reader|oppleser)\s*[\])]", "", s, flags=re.IGNORECASE).strip()
    s = re.sub(r"\s+(?:#\d{1,3}|\b(?:bok|book|del)\s*\d{1,3})\s*$", "", s, flags=re.IGNORECASE).strip(" -–—,:;|/")
    if _is_noise_or_raw_filename(s):
        return ""
    # Konverter "Etternavn, Fornavn" (kun ett komma, ingen &/og/and) til "Fornavn Etternavn"
    if s.count(",") == 1 and not re.search(r"\b(?:and|og|&)\b", s, re.IGNORECASE):
        last, first = [p.strip() for p in s.split(",", 1)]
        if first and last and len(first.split()) <= 3 and len(last.split()) <= 2:
            s = f"{first} {last}"
    # Normaliser initialer uten avsluttende punktum ("C.S Lewis" -> "C.S. Lewis")
    s = re.sub(r"\b([A-ZÆØÅ])\.([A-ZÆØÅ])(?=\s+[A-ZÆØÅa-zæøå])", r"\1.\2.", s)
    # Rett opp ALL CAPS ("JAN GUILLOU" -> "Jan Guillou") og tilfeldig småbokstav i etternavn ("Robert jordan" -> "Robert Jordan")
    alpha_chars = [ch for ch in s if ch.isalpha()]
    if len(alpha_chars) >= 4 and all(ch.isupper() for ch in alpha_chars):
        s = " ".join(
            (w.lower() if (idx > 0 and w.lower() in _LOWERCASE_NAME_PARTICLES) else "-".join(p[:1].upper() + p[1:].lower() for p in w.split("-")))
            for idx, w in enumerate(s.split(" "))
        )
    words = s.split(" ")
    if len(words) >= 2:
        fixed_words: list[str] = []
        for idx, w in enumerate(words):
            if w.islower() and len(w) >= 3 and (idx == 0 or w not in _LOWERCASE_NAME_PARTICLES) and w[:1].isalpha():
                fixed_words.append(w[:1].upper() + w[1:])
            else:
                fixed_words.append(w)
        s = " ".join(fixed_words)
    return s[:180]


def _clean_book_title_candidate(raw: str, author_hint: str = "", raw_stems: set[str] | None = None) -> str:
    """Renser en boktittel-kandidat fra metadata for CD/Del/Track-suffikser, formatstøy og forfatterprefiks."""
    s = _nfc(raw).strip()
    if not s:
        return ""
    # Fjern evt. lydfilendelse dersom et rippeverktøy skrev filnavn med endelse i taggen
    if Path(s).suffix.lower() in AUDIOBOOK_EXTS:
        s = Path(s).stem
    if _MACHINE_STEM_RE.search(s) or ("_" in s and " " not in s and re.search(r"\d", s)):
        return ""

    s = s.replace("_", " ")
    for _ in range(4):
        next_s = _EDITION_TAG_NOISE_RE.sub("", s)
        next_s = _TRAILING_DISC_OR_PART_RE.sub("", next_s).strip(" -–—,:;|")
        if next_s == s or not next_s:
            break
        s = next_s

    s = re.sub(r"\s+", " ", s).strip(" -–—,:;|")
    if author_hint:
        a_clean = _nfc(author_hint).strip()
        if a_clean:
            pref_pat = re.compile(r"^" + re.escape(a_clean) + r"\s*[-–—:]+\s*(.+)$", re.IGNORECASE)
            m_p = pref_pat.match(s)
            if m_p and m_p.group(1).strip():
                s = m_p.group(1).strip()

    # Fjern ledende spor-/plateindekser ("01 ", "1-01 ", "01 4-1 ", "1. "), men bevar ekte årstall/talltitler ("1984", "2001: ...", "11.22.63")
    for _ in range(2):
        m_lead = re.match(
            r"^(?:"
            r"(?!19\d\d\b|20\d\d\b)0*\d{1,2}\s*[-_]\s*0*\d{1,3}(?:[\s\-–—._)]+)"
            r"|0+\d{1,3}\s+"
            r"|(?!19\d\d\b|20\d\d\b)0*\d{1,3}\s*[-–—_)]+\s*"
            r"|(?!19\d\d\b|20\d\d\b)0*\d{1,3}\.\s+"
            r")(.+)$",
            s,
        )
        if not m_lead:
            break
        cand_after = m_lead.group(1).strip()
        if len(cand_after) < 2 or _PURE_TRACK_OR_CODE_RE.match(cand_after):
            break
        s = cand_after

    for _ in range(2):
        next_s = _TRAILING_DISC_OR_PART_RE.sub("", _EDITION_TAG_NOISE_RE.sub("", s)).strip(" -–—,:;|")
        if next_s == s or not next_s:
            break
        s = next_s

    if _is_noise_or_raw_filename(s, raw_stems=raw_stems):
        return ""
    return s[:240]


def _extract_embedded_series_from_title(raw_title: str) -> tuple[str, str, str]:
    """Utleder (ren_tittel, serie, boknummer) fra strukturerte boktitler ('Title: Series, Book 5', 'Series - Title (1)', 'Title #3')."""
    s = re.sub(r"\s+", " ", _nfc(raw_title)).strip()
    if not s:
        return "", "", ""
    m_col = _BOOK_SERIES_COLON_RE.match(s)
    if m_col:
        return m_col.group(1).strip(" -–—:"), m_col.group(2).strip(" -–—:"), m_col.group(3).strip()
    m_dp = _BOOK_SERIES_DASH_PAREN_RE.match(s)
    if m_dp:
        # Behold full, utvetydig boktittel ("Gone - Pesten (4)", "Alex Rider - Stormbreaker (1)"),
        # men populér samtidig series og series_part slik at seriegruppering og søk fungerer sømløst.
        return s, m_dp.group(1).strip(" -–—:"), m_dp.group(3).strip()
    part_num = ""
    m_hn = _BOOK_HASH_OR_BOK_NUM_RE.search(s)
    if m_hn:
        part_num = (m_hn.group(1) or m_hn.group(2) or m_hn.group(3) or "").strip()
        s = (_BOOK_HASH_OR_BOK_NUM_RE.sub(" ", s)).strip(" -–—:,")
        s = re.sub(r"\s+", " ", s).strip()
    return s, "", part_num


def _humanize_directory_structure(book_dir: Path, root: Path) -> tuple[str, str, str, str]:
    """Utleder (title, author, series, series_part) intelligent fra mappehierarki når tags mangler eller er ufullstendige."""
    if book_dir == root or not book_dir.is_relative_to(root):
        return "", "", "", ""

    rel_parts = [p for p in book_dir.relative_to(root).parts if p]
    if rel_parts and _NAS_SLOT_DIR_RE.match(rel_parts[0]):
        rel_parts.pop(0)
    # Skrell bort tekniske undermapper nederst (CD1, "... CD 01", MP3, Audio osv.) og generiske kategorimapper øverst
    while rel_parts and _is_disc_or_part_subdir(rel_parts[-1], rel_parts[-2] if len(rel_parts) >= 2 else ""):
        rel_parts.pop()
    while len(rel_parts) > 1 and rel_parts[0].strip().lower() in _GENERIC_CONTAINER_DIRS:
        rel_parts.pop(0)

    if not rel_parts:
        return "", "", "", ""

    def _clean_dir_label(seg: str) -> str:
        txt = _nfc(seg).replace("_", " ").strip()
        txt = _EDITION_TAG_NOISE_RE.sub("", txt)
        txt = re.sub(r"\s*[\[(]\s*(?:19|20)\d{2}\s*[\])]\s*", " ", txt)
        txt = _TRAILING_DISC_OR_PART_RE.sub("", txt)
        txt = re.sub(r"^0*\d{1,3}\s*[-–—._)]+\s*", "", txt)
        return re.sub(r"\s+", " ", txt).strip(" -–—,.")

    leaf_raw = _clean_dir_label(rel_parts[-1])
    author_cand = ""
    series_cand = ""
    series_part_cand = ""
    title_cand = leaf_raw

    if len(rel_parts) >= 3:
        author_cand = _clean_person_name(_clean_dir_label(rel_parts[0]))
        series_cand = _clean_dir_label(rel_parts[1])[:140]
    elif len(rel_parts) == 2:
        p0 = _clean_dir_label(rel_parts[0])
        if p0.lower() not in _GENERIC_CONTAINER_DIRS:
            author_cand = _clean_person_name(p0)

    # Sjekk 3-leddet bokmappe: "Forfatter - Serie (eller Bok N) - Boktittel #N"
    dash_segs = [p.strip() for p in re.split(r"\s+[-–—]\s+", title_cand) if p.strip()]
    if len(dash_segs) >= 3:
        first_seg = dash_segs[0]
        mid_seg = dash_segs[1]
        rest_title = " – ".join(dash_segs[2:])
        is_first_author = bool(
            (author_cand and first_seg.lower() == author_cand.lower())
            or (not author_cand and len(first_seg.split()) in (2, 3, 4) and not re.search(r"\d", first_seg))
        )
        if is_first_author:
            if not author_cand:
                author_cand = _clean_person_name(first_seg)
            m_bok_only = re.match(r"^(?:bok|book|del|part|bind)\s*0*(\d{1,3})$", mid_seg, re.IGNORECASE)
            if m_bok_only:
                series_part_cand = m_bok_only.group(1)
            elif not series_cand:
                series_cand = mid_seg[:140]
            title_cand = rest_title
    elif " - " in title_cand or " – " in title_cand:
        parts_split = re.split(r"\s+[-–—]\s+", title_cand, maxsplit=1)
        if len(parts_split) == 2:
            left_p, right_p = parts_split[0].strip(), parts_split[1].strip()
            if author_cand and left_p.lower() == author_cand.lower() and right_p:
                title_cand = right_p
            elif not author_cand and left_p and right_p and len(left_p.split()) in (2, 3, 4) and not re.search(r"\d", left_p):
                author_cand = _clean_person_name(left_p)
                title_cand = right_p

    t_extracted, s_extracted, sp_extracted = _extract_embedded_series_from_title(title_cand)
    if t_extracted:
        title_cand = t_extracted
    if s_extracted and not series_cand:
        series_cand = s_extracted
    if sp_extracted and not series_part_cand:
        series_part_cand = sp_extracted

    if _is_noise_or_raw_filename(title_cand):
        title_cand = ""
    return title_cand[:240], author_cand[:180], series_cand[:140], series_part_cand[:24]


def _parse_index_number(raw: str | None) -> int | None:
    if not raw:
        return None
    m = re.match(r"^\s*(\d{1,5})(?:\s*/\s*\d{1,5})?\s*$", str(raw))
    if m:
        return int(m.group(1))
    return None


def _parse_total_count(raw: str | None) -> int | None:
    if not raw:
        return None
    m = re.match(r"^\s*\d{1,5}\s*/\s*(\d{1,5})\s*$", str(raw))
    if m:
        return int(m.group(1))
    return None


def _extract_filename_multipart_book_stem(path: Path) -> str:
    """Utleder kanonisk boktittel fra filnavn KUN når filnavnet tydelig bærer flerdel-/CD-/kapittelnummerering."""
    stem = _nfc(path.stem).strip()
    if not stem:
        return ""
    has_marker = bool(
        _EXPLICIT_PART_MARKER_RE.search(stem)
        or re.match(r"^0*\d{1,2}\s*-\s*0*\d{1,3}\s+\S", stem)
        or re.search(r"\s+0\d{3,4}$", stem)
        or re.search(r"_(?:kap|kapittel|ch|chapter|del|part)\s*\d+$", stem, re.IGNORECASE)
    )
    if not has_marker:
        return ""
    norm = re.sub(r"_(?:kap|kapittel|ch|chapter|del|part)\s*\d+$", "", stem, flags=re.IGNORECASE)
    norm = norm.replace("_", " ")
    # Fjern ev. "Forfatter - Boktittel" prefiks kun hvis resten fortsatt er en gyldig boktittel
    cand = _clean_book_title_candidate(norm)
    if not cand:
        return ""
    if " - " in cand:
        sp = [p.strip() for p in re.split(r"\s+[-–—]\s+", cand, maxsplit=1)]
        if len(sp) == 2 and len(sp[0].split()) in (2, 3, 4) and not re.search(r"\d", sp[0]) and len(sp[1]) >= 3:
            cand = sp[1]
    if _is_noise_or_raw_filename(cand):
        return ""
    return cand


def _pick_consensus_value(candidates: list[str]) -> str:
    """Velger den vanligste / mest konsistente ikke-tomme metadata-verdien på tvers av filene i boken."""
    cleaned = [c.strip() for c in candidates if c and c.strip()]
    if not cleaned:
        return ""
    norm_to_display: dict[str, str] = {}
    counts: Counter[str] = Counter()
    for c in cleaned:
        key = re.sub(r"\s+", " ", c.lower())
        counts[key] += 1
        # Foretrekk variant med rikest tegnsetting / store bokstaver fremfor ren lowercase
        prev = norm_to_display.get(key)
        if prev is None or (prev.islower() and not c.islower()):
            norm_to_display[key] = c
    best_key, _ = counts.most_common(1)[0]
    return norm_to_display[best_key]


def _extract_common_title_prefix(raw_titles: list[str], author_hint: str = "") -> str:
    """Finner felles boktittel i flerfilsbøker der album-tag mangler, men title-tags heter 'Boktittel - Del 1' osv."""
    usable: list[str] = []
    for rt in raw_titles:
        c = _clean_book_title_candidate(rt, author_hint=author_hint)
        if c:
            usable.append(c)
    if len(usable) >= 2:
        # 1. Hvis rensing av Del/Kapittel-suffiks allerede ga en tydelig majoritetstittel
        counts = Counter(u.lower() for u in usable)
        top_low, top_cnt = counts.most_common(1)[0]
        if top_cnt >= max(2, int(len(usable) * 0.55)):
            for u in usable:
                if u.lower() == top_low:
                    return u
        # 2. Sjekk felles prefiks før skilletegn (' - ', ' – ', ': ', ' (')
        prefixes: list[str] = []
        for u in usable:
            parts = re.split(r"\s*(?:[-–—:]|\()\s*", u, maxsplit=1)
            if len(parts) == 2 and len(parts[0].strip()) >= 3:
                p0 = parts[0].strip()
                if not _is_noise_or_raw_filename(p0) and p0.lower() != (author_hint or "").strip().lower():
                    prefixes.append(p0)
        if len(prefixes) >= max(2, int(len(usable) * 0.55)):
            return _pick_consensus_value(prefixes)
    return ""


def _clean_chapter_display_title(
    raw_ch_title: str,
    *,
    chapter_num: int,
    book_title: str,
    author: str,
    is_single_file_without_subchapters: bool = False,
) -> str:
    """ produserer et rent, lesevennlig kapittelnavn fra metadata – bruker ALDRI rått filnavn."""
    fallback = "Hele lydboken" if is_single_file_without_subchapters else f"Kapittel {chapter_num}"
    s = (raw_ch_title or "").strip()
    if not s:
        return fallback

    if Path(s).suffix.lower() in AUDIOBOOK_EXTS:
        s = Path(s).stem
    if _MACHINE_STEM_RE.search(s) or ("_" in s and " " not in s):
        return fallback

    s = re.sub(r"\s+", " ", s).strip()

    # Fjern gjentatt forfatter- og boktittelprefiks i kapittel-tag (f.eks. "Jo Nesbø - Snømannen - Kapittel 3: Spor")
    for prefix in (author, book_title, f"{author} - {book_title}" if author and book_title else ""):
        p_clean = (prefix or "").strip()
        if not p_clean:
            continue
        pat = re.compile(r"^" + re.escape(p_clean) + r"\s*[-–—:,|]+\s*(.+)$", re.IGNORECASE)
        m = pat.match(s)
        if m and m.group(1).strip():
            s = m.group(1).strip()

    s = _EDITION_TAG_NOISE_RE.sub("", _nfc(s)).strip(" -–—,:;|")
    stripped_part = _TRAILING_DISC_OR_PART_RE.sub("", s).strip(" -–—,:;|")
    b_low = _nfc(book_title).strip().lower()
    a_low = _nfc(author).strip().lower()
    if not s or s.lower() in {b_low, a_low} or (stripped_part and stripped_part.lower() == b_low):
        return fallback

    # Hvis det som står igjen bare er et nakent tall ("01", "3", "03/24") eller "Track 03" / "AudioTrack 03" -> "Kapittel X"
    if re.match(r"^(?:(?:track|audiotrack|spor|file|fil)\s*[-_.#]?\s*)?\d{1,5}(?:\s*(?:av|of|/|-)\s*\d{1,5})?$", s, re.IGNORECASE):
        return fallback

    # Normaliser "Chapter 04" / "Kapittel 04" til pent format, men bevar undertitler som "Kapittel 4 – Politihuset"
    m_ch_only = re.match(r"^(?:chapter|kapittel|kap|ch)\.?\s*0*(\d{1,4})$", s, re.IGNORECASE)
    if m_ch_only:
        return f"Kapittel {int(m_ch_only.group(1))}"

    if _is_noise_or_raw_filename(s):
        return fallback

    return s[:220]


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
        on_state_change_cb: Any = None,
    ) -> None:
        self.run_dir = run_dir
        self.state_dir = state_dir
        self.is_simulator = is_simulator
        self._on_state_change_cb = on_state_change_cb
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
        self._scan_run_lock = threading.Lock()
        self._pending_rescan = False
        self._books_by_uid: dict[str, dict[str, Any]] = {}
        self._alt_uid_to_primary: dict[str, str] = {}
        self._file_probe_cache: dict[str, dict[str, Any]] = {}
        self._last_scan_ts = 0.0
        self._scan_status: dict[str, Any] = {
            "scanning": False,
            "phase": "idle",
            "processed": 0,
            "total": 0,
            "books_count": 0,
            "last_scan_ts": 0,
            "last_reason": "",
        }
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
            if isinstance(raw, dict):
                if isinstance(raw.get("probes"), dict):
                    self._file_probe_cache = raw["probes"]
                schema_ver = int(raw.get("schema_version") or 1)
                if schema_ver >= _AB_INDEX_SCHEMA_VERSION and isinstance(raw.get("books"), list):
                    loaded_books: dict[str, dict[str, Any]] = {}
                    alt_map: dict[str, str] = {}
                    for b in raw["books"]:
                        if isinstance(b, dict) and b.get("book_uid"):
                            buid = str(b["book_uid"])
                            loaded_books[buid] = b
                            for auid in (b.get("alternate_uids") or []):
                                if auid:
                                    alt_map[str(auid)] = buid
                    if loaded_books:
                        self._books_by_uid = loaded_books
                        self._alt_uid_to_primary = alt_map
                        saved_ts = float(raw.get("last_scan_ts") or raw.get("saved_at") or 0.0)
                        self._last_scan_ts = saved_ts
                        self._scan_status["books_count"] = len(loaded_books)
                        self._scan_status["last_scan_ts"] = int(saved_ts)
                self._sync_cached_covers_to_run()
        except (OSError, ValueError):
            self._file_probe_cache = {}

    def _save_probe_cache(self, books_snapshot: list[dict[str, Any]] | None = None) -> None:
        try:
            tmp = self.index_cache_path.with_suffix(".tmp")
            with self._lock:
                books_to_save = (
                    books_snapshot
                    if books_snapshot is not None
                    else list(self._books_by_uid.values())
                )
                probes_copy = dict(self._file_probe_cache)
                last_ts = self._last_scan_ts
            payload = {
                "schema_version": _AB_INDEX_SCHEMA_VERSION,
                "saved_at": time.time(),
                "last_scan_ts": last_ts,
                "probes": probes_copy,
                "books": books_to_save,
            }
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
            sim_mounts: dict[str, dict[str, Any]] = dict(getattr(self, "_sim_nas_mounts", None) or {})
            has_files = self.nas_root.is_dir() and any(self.nas_root.iterdir())
            legacy_mounted = bool(getattr(self, "_sim_nas_mounted", False) or (has_files and not sim_mounts))
            if legacy_mounted and not sim_mounts:
                src0 = getattr(self, "_sim_nas_source", "simulator://nas/audiobooks")
                sim_mounts = {
                    "legacy": {
                        "mounted": True,
                        "slot_id": "",
                        "source": src0,
                        "target": str(self.nas_root),
                        "fstype": "sim",
                    }
                }
            mounted = len(sim_mounts) > 0
            sources = [m["source"] for m in sim_mounts.values() if m.get("source")]
            return {
                "ok": True,
                "mounted": mounted,
                "mounted_count": len(sim_mounts),
                "target": str(self.nas_root),
                "source": sources[0] if sources else "",
                "sources": sources,
                "fstype": "sim" if mounted else "",
                "mounts": sim_mounts,
            }
        target = str(self.nas_root)
        prefix = target + "/"
        mounts: dict[str, dict[str, Any]] = {}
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
                mounts[slot_key] = {
                    "mounted": True,
                    "slot_id": "" if slot_key == "legacy" else slot_key,
                    "source": parts[0].replace("\\040", " "),
                    "target": mp,
                    "fstype": parts[2],
                }
        except OSError:
            pass
        if mounts:
            ordered = list(mounts.values())
            sources = [m["source"] for m in ordered if m.get("source")]
            return {
                "ok": True,
                "mounted": True,
                "mounted_count": len(ordered),
                "source": sources[0] if sources else "",
                "sources": sources,
                "target": target,
                "fstype": ordered[0].get("fstype", ""),
                "mounts": mounts,
            }
        return {"ok": True, "mounted": False, "mounted_count": 0, "target": target, "source": "", "sources": [], "fstype": "", "mounts": {}}

    def mount_nas_share(self, cfg: dict[str, Any]) -> dict[str, Any]:
        raw_slot = str(cfg.get("slot_id") or cfg.get("id") or "").strip().lower()
        slot_id = raw_slot if _NAS_SLOT_DIR_RE.match(raw_slot) else ""
        if self.is_simulator:
            self.nas_root.mkdir(parents=True, exist_ok=True)
            target_dir = (self.nas_root / slot_id) if slot_id else self.nas_root
            target_dir.mkdir(parents=True, exist_ok=True)
            sub = str(cfg.get("subdir") or "").strip("/")
            share_disp = f"{cfg.get('share', '')}/{sub}".strip("/")
            src_str = f"//{cfg.get('host', '')}/{share_disp}"
            auth_m = str(cfg.get("auth_mode") or ("anonymous" if not cfg.get("username") else "credentials"))
            sim_mounts = dict(getattr(self, "_sim_nas_mounts", None) or {})
            if slot_id:
                sim_mounts.pop("legacy", None)
                sim_mounts[slot_id] = {
                    "mounted": True,
                    "slot_id": slot_id,
                    "source": src_str,
                    "target": str(target_dir),
                    "fstype": "sim",
                    "auth_mode": auth_m,
                }
            else:
                sim_mounts = {
                    "legacy": {
                        "mounted": True,
                        "slot_id": "",
                        "source": src_str,
                        "target": str(self.nas_root),
                        "fstype": "sim",
                        "auth_mode": auth_m,
                    }
                }
            self._sim_nas_mounts = sim_mounts
            self._sim_nas_mounted = True
            self._sim_nas_source = src_str
            return {
                "ok": True,
                "mounted": True,
                "slot_id": slot_id,
                "mounted_count": len(sim_mounts),
                "target": str(target_dir),
                "source": src_str,
                "fstype": "sim",
                "auth_mode": auth_m,
                "mounts": sim_mounts,
            }
        hook = self._hook_path()
        payload = {
            "target": "audiobooks",
            "slot_id": slot_id,
            "protocol": str(cfg.get("protocol") or "smb").strip().lower(),
            "auth_mode": str(cfg.get("auth_mode") or "").strip().lower(),
            "host": str(cfg.get("host") or "").strip(),
            "share": str(cfg.get("share") or "").strip(),
            "subdir": str(cfg.get("subdir") or "").strip(),
            "username": str(cfg.get("username") or "").strip(),
            "password": str(cfg.get("password") or ""),
            "domain": str(cfg.get("domain") or "").strip(),
            "smb_version": str(cfg.get("smb_version") or "auto").strip().lower(),
            "uid": os.getuid(),
            "gid": os.getgid(),
        }
        try:
            res = subprocess.run(
                ["sudo", "-n", "/usr/bin/python3", str(hook), "mount"],
                input=json.dumps(payload, ensure_ascii=False),
                capture_output=True,
                text=True,
                timeout=22.0,
                check=False,
            )
            data = json.loads((res.stdout or "{}").strip() or "{}")
            if isinstance(data, dict):
                if data.get("ok"):
                    self.start_background_scan(force=True, reason="nas_mount")
                    data["scanning"] = True
                return data
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            return {"ok": False, "error": f"Kunne ikke montere NAS-mappe: {exc}"}
        return {"ok": False, "error": "Ukjent feil ved NAS-montering."}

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
            if not self._sim_nas_mounted:
                self._sim_nas_source = ""
            return self.get_nas_mount_status()
        hook = self._hook_path()
        try:
            if clean_slot:
                res = subprocess.run(
                    ["sudo", "-n", "/usr/bin/python3", str(hook), "mount"],
                    input=json.dumps({"action": "unmount_slot", "target": "audiobooks", "slot_id": clean_slot}, ensure_ascii=False),
                    capture_output=True,
                    text=True,
                    timeout=12.0,
                    check=False,
                )
            else:
                res = subprocess.run(
                    ["sudo", "-n", "/usr/bin/python3", str(hook), "unmount", "--target", "audiobooks"],
                    capture_output=True,
                    text=True,
                    timeout=10.0,
                    check=False,
                )
            data = json.loads((res.stdout or "{}").strip() or "{}")
            with self._lock:
                if clean_slot:
                    slot_prefix = f"{clean_slot}/"
                    self._books_by_uid = {
                        uid: b
                        for uid, b in self._books_by_uid.items()
                        if not (
                            b.get("source_kind") == "nas"
                            and (str(b.get("rel_path") or "") == clean_slot or str(b.get("rel_path") or "").startswith(slot_prefix))
                        )
                    }
                else:
                    self._books_by_uid = {
                        uid: b for uid, b in self._books_by_uid.items() if b.get("source_kind") != "nas"
                    }
                self._scan_status["books_count"] = len(self._books_by_uid)
            self.start_background_scan(force=True, reason="nas_unmount")
            if isinstance(data, dict):
                return data
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            return {"ok": False, "error": f"Kunne ikke avmontere NAS: {exc}"}
        return self.get_nas_mount_status()

    # -------------------------------------------------------------------------
    # Metadata, Kapittel- og Omslagsskanning
    # -------------------------------------------------------------------------
    @staticmethod
    def _is_usable_cached_probe(cached: Any, expected_sig: str) -> bool:
        if not isinstance(cached, dict) or cached.get("sig") != expected_sig:
            return False
        return float(cached.get("duration_sec") or 0.0) > 0.0 or bool(cached.get("tags"))

    def _probe_audio_file(self, path: Path) -> dict[str, Any]:
        try:
            st = path.stat()
        except OSError:
            return {"duration_sec": 0.0, "tags": {}, "chapters": [], "has_embedded_art": False, "codec": ""}

        if st.st_size <= 0:
            return {"duration_sec": 0.0, "tags": {}, "chapters": [], "has_embedded_art": False, "codec": ""}

        cache_key = str(path)
        sig = f"{int(st.st_mtime)}:{st.st_size}"
        cached = self._file_probe_cache.get(cache_key)
        if self._is_usable_cached_probe(cached, sig):
            return cached

        ffprobe_bin = shutil.which("ffprobe")
        duration = 0.0
        tags: dict[str, str] = {}
        chapters: list[dict[str, Any]] = []
        has_pic = False
        codec_name = path.suffix.lstrip(".").upper()
        probe_succeeded = not bool(ffprobe_bin)

        if ffprobe_bin:
            # Rask header-først probing (256 KB) slik at store .m4b/.mp3 over SMB/Wi-Fi aldri leser 5 MB unødvendig eller timer ut.
            # Faller tilbake til dyp 5 MB-analyse kun dersom varighet fortsatt er 0.
            preexec = None if (self.is_simulator or os.name != "posix") else low_priority_subprocess_preexec
            for probesize, analyzedur, tout in (("256k", "500k", 25.0), ("5M", "5M", 35.0)):
                try:
                    with throttled_media_probe_slot(is_simulator=self.is_simulator):
                        res = subprocess.run(
                            [
                                ffprobe_bin,
                                "-v",
                                "quiet",
                                "-probesize",
                                probesize,
                                "-analyzeduration",
                                analyzedur,
                                "-print_format",
                                "json",
                                "-show_format",
                                "-show_chapters",
                                "-show_streams",
                                str(path),
                            ],
                            capture_output=True,
                            text=True,
                            timeout=tout,
                            check=False,
                            preexec_fn=preexec,
                        )
                    if res.returncode == 0 and res.stdout:
                        pdata = json.loads(res.stdout)
                        probe_succeeded = True
                        fmt = pdata.get("format") or {}
                        duration = max(0.0, float(fmt.get("duration") or 0.0))
                        raw_tags = fmt.get("tags") or {}
                        if isinstance(raw_tags, dict):
                            for k, v in raw_tags.items():
                                if v is not None:
                                    tags[str(k).strip().lower()] = _nfc(str(v).strip())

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
                                        tags[kl] = _nfc(str(v).strip())

                        raw_chaps = pdata.get("chapters") or []
                        chapters = []
                        for idx, ch in enumerate(raw_chaps):
                            if not isinstance(ch, dict):
                                continue
                            c_start = max(0.0, float(ch.get("start_time") or 0.0))
                            c_end = max(c_start, float(ch.get("end_time") or duration or c_start))
                            c_tags = ch.get("tags") or {}
                            c_title = ""
                            if isinstance(c_tags, dict):
                                c_title = _nfc(str(c_tags.get("title") or c_tags.get("TITLE") or "").strip())
                            chapters.append(
                                {
                                    "index": idx,
                                    "title": (c_title or f"Kapittel {idx + 1}")[:220],
                                    "start_sec": int(round(c_start)),
                                    "end_sec": int(round(c_end)),
                                    "duration_sec": max(1, int(round(c_end - c_start))),
                                }
                            )
                        if duration > 0.0:
                            break
                except (OSError, ValueError, subprocess.SubprocessError):
                    continue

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
                            nm = _nfc(tags.get(f"chapter{num_s}name") or f"Kapittel {int(num_s)}")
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
        # Mellomlagre ALDRI feilede/avbrutte prober (0 sek og tomme tags), slik at nettverkshikke på SMB aldri låser enkeltfiler!
        if probe_succeeded and (duration > 0.0 or bool(tags) or not ffprobe_bin):
            self._file_probe_cache[cache_key] = probed
        return probed

    def _ensure_book_cover(
        self,
        book_uid: str,
        book_dir: Path,
        embedded_audio_candidates: list[Path],
        extra_search_dirs: list[Path] | None = None,
        book_dir_is_container: bool = False,
        primary_stem: str = "",
    ) -> str:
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

        # 2. Sidecar cover.jpg / folder.jpg (eller matching <stem>.jpg i samlemapper)
        ffmpeg_bin = shutil.which("ffmpeg")
        img_candidates: list[Path] = []
        if book_dir_is_container:
            if primary_stem and book_dir.is_dir():
                for ext in (".jpg", ".jpeg", ".png", ".webp"):
                    cand = book_dir / f"{primary_stem}{ext}"
                    if cand.is_file():
                        img_candidates.append(cand)
        else:
            search_dirs: list[Path] = []
            for d in [book_dir, *(extra_search_dirs or [])]:
                if d.is_dir() and d not in search_dirs:
                    search_dirs.append(d)
            for d in search_dirs:
                for cname in COVER_FILENAMES:
                    cand = d / cname
                    if cand.is_file():
                        img_candidates.append(cand)
                if not img_candidates and d == book_dir:
                    try:
                        any_imgs = sorted(
                            p
                            for p in d.iterdir()
                            if p.is_file()
                            and not p.name.startswith(".")
                            and p.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp"}
                        )
                        img_candidates.extend(any_imgs[:2])
                    except OSError:
                        pass

        for cand in img_candidates:
            try:
                sz = cand.stat().st_size
            except OSError:
                continue
            if 256 < sz <= 12 * 1024 * 1024:
                try:
                    if cand.suffix.lower() in {".jpg", ".jpeg"} or not ffmpeg_bin:
                        shutil.copyfile(cand, store_jpg)
                    else:
                        subprocess.run(
                            [ffmpeg_bin, "-nostdin", "-y", "-loglevel", "error", "-i", str(cand), "-vf", "scale='min(640,iw)':-2", str(store_jpg)],
                            timeout=4.0,
                            check=False,
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                        )
                    if store_jpg.is_file() and store_jpg.stat().st_size > 256:
                        shutil.copyfile(store_jpg, run_jpg)
                        return cover_id
                except (OSError, subprocess.SubprocessError):
                    continue

        # 3. Innebygd omslag i .m4b / .mp3 / .flac / .opus (rask ekstraksjon uten å dekode lydstrømmen)
        if ffmpeg_bin:
            for audio_cand in embedded_audio_candidates[:2]:
                if not audio_cand.is_file():
                    continue
                try:
                    subprocess.run(
                        [
                            ffmpeg_bin,
                            "-nostdin",
                            "-threads",
                            "1",
                            "-y",
                            "-loglevel",
                            "error",
                            "-probesize",
                            "4M",
                            "-analyzeduration",
                            "2M",
                            "-i",
                            str(audio_cand),
                            "-an",
                            "-sn",
                            "-dn",
                            "-map",
                            "0:v:0",
                            "-vf",
                            "scale='min(640,iw)':-2",
                            "-frames:v",
                            "1",
                            str(store_jpg),
                        ],
                        timeout=6.0,
                        check=False,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                    if store_jpg.is_file() and store_jpg.stat().st_size > 256:
                        shutil.copyfile(store_jpg, run_jpg)
                        return cover_id
                except (OSError, subprocess.SubprocessError):
                    continue
        return ""

    @staticmethod
    def _has_book_defining_sidecar(folder: Path) -> bool:
        if not folder.is_dir():
            return False
        for fn in ("midio_book.json", "metadata.json", "book.json", "abs_metadata.json"):
            if (folder / fn).is_file():
                return True
        try:
            for p in folder.iterdir():
                if p.is_file() and p.suffix.lower() in {".opf", ".cue", ".nfo"}:
                    return True
        except OSError:
            pass
        return False

    def _read_folder_sidecars(self, folder: Path) -> dict[str, Any]:
        meta: dict[str, Any] = {}
        if not folder.is_dir():
            return meta

        # 1. Audiobookshelf / Plex / Midio metadata.json
        for jname in ("midio_book.json", "metadata.json", "book.json", "abs_metadata.json"):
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
                        series_val = jdata.get("seriesName") or jdata.get("series")
                        if isinstance(series_val, list) and series_val:
                            s0 = series_val[0]
                            if isinstance(s0, dict):
                                if s0.get("name"):
                                    meta.setdefault("series", str(s0["name"]).strip()[:140])
                                if s0.get("sequence"):
                                    meta.setdefault("series_part", str(s0["sequence"]).strip()[:24])
                            elif isinstance(s0, str) and s0.strip():
                                meta.setdefault("series", s0.strip()[:140])
                        elif isinstance(series_val, str) and series_val.strip():
                            meta.setdefault("series", series_val.strip()[:140])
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

        # 3. .cue toppnivå TITLE / PERFORMER
        for cue in sorted(folder.glob("*.cue"))[:2]:
            cue_meta = _parse_cue_header_meta(cue)
            for k, v in cue_meta.items():
                if v:
                    meta.setdefault(k, v)

        # 4. .nfo strukturert bokinfo (Title / Author / Narrator / Description)
        for nfo in sorted(folder.glob("*.nfo"))[:2]:
            nfo_meta = _parse_nfo_sidecar(nfo)
            for k, v in nfo_meta.items():
                if v:
                    meta.setdefault(k, v)

        # 5. desc.txt / info.txt / reader.txt
        for dname in DESC_FILENAMES:
            dp = folder / dname
            if dp.is_file() and dp.stat().st_size <= 131_072:
                nfo_like = _parse_nfo_sidecar(dp)
                for k, v in nfo_like.items():
                    if v:
                        meta.setdefault(k, v)
                if "description" not in meta:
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

    @staticmethod
    def _extract_file_canonical_book_identity(probe: dict[str, Any]) -> tuple[str, str]:
        """Returnerer (kanonisk_boktittel, kanonisk_forfatter) kun fra innebygd metadata (aldri filnavn)."""
        tags = probe.get("tags") or {}
        raw_author = (
            tags.get("author")
            or tags.get("authors")
            or tags.get("writer")
            or tags.get("album_artist")
            or tags.get("albumartist")
            or tags.get("album artist")
            or tags.get("tpe2")
            or tags.get("aart")
            or tags.get("artist")
            or tags.get("tpe1")
            or ""
        )
        author = _clean_person_name(str(raw_author))
        for t_key in ("book_title", "booktitle", "book", "album", "talb", "work", "contentgroup", "tit1", "sort_album", "album-sort"):
            raw_b = str(tags.get(t_key) or "").strip()
            if raw_b:
                cleaned_b = _clean_book_title_candidate(raw_b, author_hint=author)
                if cleaned_b:
                    return cleaned_b, author
        return "", author

    def _collect_book_units_in_root(self, root: Path, source_kind: str) -> list[dict[str, Any]]:
        if not root.is_dir():
            return []

        try:
            resolved_root = root.resolve()
        except OSError:
            resolved_root = root

        dir_audio_map: dict[Path, list[Path]] = {}
        visited_real_paths: set[str] = set()

        for dirpath, dirnames, filenames in os.walk(root, followlinks=True):
            cur_dir = Path(dirpath)
            try:
                real_cur = cur_dir.resolve()
                if not real_cur.is_relative_to(resolved_root):
                    dirnames[:] = []
                    continue
                real_key = str(real_cur)
                if real_key in visited_real_paths:
                    dirnames[:] = []
                    continue
                visited_real_paths.add(real_key)
            except OSError:
                dirnames[:] = []
                continue

            # Filtrer bort skjulte mapper og NAS-/OS-systemmapper (@Recently-Snapshot, @eaDir, #recycle, __MACOSX, $RECYCLE.BIN osv.)
            valid_subdirs: list[str] = []
            for d in dirnames:
                d_strip = d.strip()
                if not d_strip or d_strip.startswith((".", "@", "#")) or d_strip.lower() in _IGNORED_SCAN_DIRS:
                    continue
                cand_sub = cur_dir / d
                try:
                    if cand_sub.is_symlink() and not cand_sub.resolve().is_relative_to(resolved_root):
                        continue
                except OSError:
                    continue
                valid_subdirs.append(d)
            dirnames[:] = sorted(valid_subdirs, key=_natural_key)

            audio_files: list[Path] = []
            for fn in filenames:
                if fn.startswith(".") or fn.startswith("._"):
                    continue
                if Path(fn).suffix.lower() not in AUDIOBOOK_EXTS:
                    continue
                fp = cur_dir / fn
                try:
                    if fp.is_symlink() and not fp.resolve().is_relative_to(resolved_root):
                        continue
                    if fp.stat().st_size <= 0:
                        continue
                except OSError:
                    continue
                audio_files.append(fp)

            if audio_files:
                audio_files.sort(key=lambda p: _natural_key(p.name))
                dir_audio_map[cur_dir] = audio_files

        if not dir_audio_map:
            return []

        # Parallell metadata-probing av nye/endrede filer (samt selvheling av tidligere tomme/avbrutte prober)
        all_audio_files = [fp for flist in dir_audio_map.values() for fp in flist]
        uncached_files: list[Path] = []
        for fp in all_audio_files:
            try:
                st = fp.stat()
                if st.st_size <= 0:
                    continue
                sig = f"{int(st.st_mtime)}:{st.st_size}"
                c = self._file_probe_cache.get(str(fp))
                if not self._is_usable_cached_probe(c, sig):
                    uncached_files.append(fp)
            except OSError:
                pass
        if len(uncached_files) > 0:
            with self._lock:
                self._scan_status["phase"] = "probing"
                self._scan_status["total"] = int(self._scan_status.get("total") or 0) + len(uncached_files)
            workers = 1 if self.is_simulator else 2
            if len(uncached_files) > 1:
                done_batch = 0
                with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="ab-probe") as pool:
                    futures = [pool.submit(self._probe_audio_file, uf) for uf in uncached_files]
                    for _fut in as_completed(futures):
                        done_batch += 1
                        with self._lock:
                            self._scan_status["processed"] = int(self._scan_status.get("processed") or 0) + 1
                        if not self.is_simulator and done_batch % 60 == 0:
                            self._save_probe_cache()
            else:
                self._probe_audio_file(uncached_files[0])
                with self._lock:
                    self._scan_status["processed"] = int(self._scan_status.get("processed") or 0) + 1

        # 1. Rekursiv sammenslåing av tekniske undermapper (CD1, "... CD 01", Disc 1 of 6, Del 1, Kapittel 1-10, 01, MP3...)
        #    eller når en overordnet bokmappe (!= root) har en bokdefinerende sidecar (.opf / metadata.json / .cue / .nfo)
        grouped_dirs: dict[Path, list[Path]] = {}
        for folder, files in sorted(dir_audio_map.items(), key=lambda kv: _natural_key(str(kv[0]))):
            target_dir = folder
            while (
                not _is_nas_virtual_root(target_dir, root)
                and not _is_nas_virtual_root(target_dir.parent, root)
                and _is_disc_or_part_subdir(target_dir.name, target_dir.parent.name)
            ):
                target_dir = target_dir.parent
            # Sjekk om en forfedremappe (!= root / slot-root) har bok-sidecar (.opf / metadata.json) som samler alle undermapper til én bok
            anc = target_dir.parent
            while not _is_nas_virtual_root(anc, root) and anc.is_relative_to(root):
                if self._has_book_defining_sidecar(anc):
                    target_dir = anc
                    break
                anc = anc.parent
            grouped_dirs.setdefault(target_dir, []).extend(files)

        # 2. Metadata- og navnestamme-basert sammenslåing av søsken-undermapper som deler samme kanoniske boktittel i samme overmappe
        #    (f.eks. Bok/Del 1 - Høst/ + Bok/Del 2 - Vinter/, eller Forfatter/Bok CD 01/ + Forfatter/Bok CD 02/)
        by_parent: dict[Path, list[Path]] = {}
        for bdir in list(grouped_dirs.keys()):
            if not _is_nas_virtual_root(bdir, root) and not _is_nas_virtual_root(bdir.parent, root):
                by_parent.setdefault(bdir.parent, []).append(bdir)
        for parent_dir, child_dirs in by_parent.items():
            if len(child_dirs) < 2:
                continue
            # 2A. Gruppér evt. delsett av søskenmapper som slutter med "... CD 01", "... CD 02" med identisk bokstamme
            cd_stem_clusters: dict[str, list[Path]] = {}
            for cd in child_dirs:
                m_tr = _TRAILING_DISC_SUBDIR_RE.match(_nfc(cd.name).strip())
                if m_tr:
                    stem_k = _fold_ab_search_key(m_tr.group(1))
                    if stem_k:
                        cd_stem_clusters.setdefault(stem_k, []).append(cd)
            if (
                len(cd_stem_clusters) == 1
                and len(next(iter(cd_stem_clusters.values()))) == len(child_dirs)
                and not _is_nas_virtual_root(parent_dir, root)
                and parent_dir.name.strip().lower() not in _GENERIC_CONTAINER_DIRS
            ):
                p_fold = _fold_ab_search_key(parent_dir.name)
                only_stem_k = next(iter(cd_stem_clusters.keys()))
                if p_fold and only_stem_k and (
                    only_stem_k == p_fold
                    or only_stem_k in p_fold
                    or p_fold in only_stem_k
                ):
                    merged_files_cd: list[Path] = []
                    for cd in sorted(child_dirs, key=lambda p: _natural_key(str(p))):
                        merged_files_cd.extend(grouped_dirs.pop(cd, []))
                    grouped_dirs.setdefault(parent_dir, []).extend(merged_files_cd)
                    continue
            for _stem_k, stem_dirs in cd_stem_clusters.items():
                if len(stem_dirs) >= 2:
                    ordered_sd = sorted(stem_dirs, key=lambda p: _natural_key(str(p)))
                    anchor_dir = ordered_sd[0]
                    for extra_sd in ordered_sd[1:]:
                        grouped_dirs[anchor_dir].extend(grouped_dirs.pop(extra_sd, []))
                    if anchor_dir in child_dirs:
                        child_dirs = [d for d in child_dirs if d not in ordered_sd[1:]]

            if len(child_dirs) < 2:
                continue
            # 2B. Sjekk kanonisk album/boktittel for hver undermappe
            child_titles: dict[Path, str] = {}
            for cd in child_dirs:
                t_cands = [
                    self._extract_file_canonical_book_identity(self._probe_audio_file(f))[0]
                    for f in grouped_dirs.get(cd, [])
                ]
                cons = _pick_consensus_value(t_cands)
                if cons:
                    child_titles[cd] = cons
            if len(child_titles) == len(child_dirs) and len({_fold_ab_search_key(v) for v in child_titles.values()}) == 1:
                merged_files: list[Path] = []
                for cd in sorted(child_dirs, key=lambda p: _natural_key(str(p))):
                    merged_files.extend(grouped_dirs.pop(cd, []))
                grouped_dirs.setdefault(parent_dir, []).extend(merged_files)

        # Finn mapper som selv inneholder andre bok-undermapper (forfatter-/seriemapper)
        parent_container_dirs: set[Path] = set()
        for bdir in grouped_dirs:
            cur_anc = bdir.parent
            while not _is_nas_virtual_root(cur_anc, root) and cur_anc.is_relative_to(root):
                parent_container_dirs.add(cur_anc)
                cur_anc = cur_anc.parent

        # 3. Intelligent metadata-basert gruppering og splitting av filer innenfor hver mappe (inkl. root / slot-root!)
        books: list[dict[str, Any]] = []
        for book_dir, raw_files in sorted(grouped_dirs.items(), key=lambda kv: _natural_key(str(kv[0]))):
            files = sorted(
                raw_files,
                key=lambda p: _natural_key(
                    str(p.relative_to(book_dir))
                    if p.is_relative_to(book_dir)
                    else (str(p.relative_to(root)) if p.is_relative_to(root) else p.name)
                ),
            )
            is_vroot = _is_nas_virtual_root(book_dir, root)
            is_container_dir = is_vroot or (book_dir in parent_container_dirs)
            if len(files) == 1:
                sf = files[0]
                rk = str(sf.relative_to(root)) if is_container_dir else str(book_dir.relative_to(root))
                built = self._build_book_record(
                    root=root,
                    source_kind=source_kind,
                    book_dir=book_dir,
                    files=[sf],
                    rel_key=rk,
                    book_dir_is_container=is_container_dir,
                )
                if built:
                    books.append(built)
                continue

            # Mappe med >1 lydfil: bruk innebygd metadata til å skille flere ulike bøker vs. kapittelfiler i samme bok!
            folder_has_sidecar = (not is_vroot) and self._has_book_defining_sidecar(book_dir)
            if folder_has_sidecar:
                built = self._build_book_record(
                    root=root,
                    source_kind=source_kind,
                    book_dir=book_dir,
                    files=files,
                    rel_key=str(book_dir.relative_to(root)),
                )
                if built:
                    books.append(built)
                continue

            # Separer frittstående enkeltboks-.m4b-filer (f.eks. trk=1/1 uten Part/Del/CD-markør) i samlemapper,
            # slik at ulike bøker i samme serie (f.eks. "1. Artemis Fowl" og "3. Artemis Fowl - Evighetskoden") aldri slås sammen,
            # mens flerdelte .m4b-bøker ("Part 1" + "Part 2" / trk=1/2 + 2/2) holdes samlet!
            standalone_m4bs: list[Path] = []
            candidate_files: list[Path] = []
            for f in files:
                pr = self._probe_audio_file(f)
                if f.suffix.lower() == ".m4b" and not self._is_multipart_m4b(f, pr):
                    standalone_m4bs.append(f)
                else:
                    candidate_files.append(f)

            for sf in standalone_m4bs:
                built = self._build_book_record(
                    root=root,
                    source_kind=source_kind,
                    book_dir=sf.parent,
                    files=[sf],
                    rel_key=str(sf.relative_to(root)),
                    book_dir_is_container=True,
                )
                if built:
                    books.append(built)

            if not candidate_files:
                continue
            if len(candidate_files) == 1:
                sf = candidate_files[0]
                rk = str(sf.relative_to(root)) if (is_container_dir or standalone_m4bs) else str(book_dir.relative_to(root))
                built = self._build_book_record(
                    root=root,
                    source_kind=source_kind,
                    book_dir=sf.parent if (is_container_dir or standalone_m4bs) else book_dir,
                    files=[sf],
                    rel_key=rk,
                    book_dir_is_container=bool(is_container_dir or standalone_m4bs),
                )
                if built:
                    books.append(built)
                continue

            files = candidate_files
            per_file_book_title: list[str] = []
            per_file_single_title: list[str] = []
            per_file_has_part_title: list[bool] = []
            per_file_fn_book: list[str] = []
            for f in files:
                pr = self._probe_audio_file(f)
                b_title, b_auth = self._extract_file_canonical_book_identity(pr)
                per_file_book_title.append(b_title)
                t_raw = str((pr.get("tags") or {}).get("title") or "").strip()
                per_file_single_title.append(_clean_book_title_candidate(t_raw, author_hint=b_auth))
                per_file_has_part_title.append(bool(_EXPLICIT_PART_MARKER_RE.search(t_raw)))
                per_file_fn_book.append(_extract_filename_multipart_book_stem(f))

            distinct_album_keys = {bt.lower() for bt in per_file_book_title if bt}
            m4b_only = all(f.suffix.lower() == ".m4b" for f in files)
            looks_multipart = any(
                _PART_FILE_RE.search(f.stem)
                or _EXPLICIT_PART_MARKER_RE.search(f.stem)
                or _TRAILING_DISC_OR_PART_RE.search(str((self._probe_audio_file(f).get("tags") or {}).get("album") or ""))
                or _TRAILING_DISC_OR_PART_RE.search(str((self._probe_audio_file(f).get("tags") or {}).get("title") or ""))
                for f in files
            )

            if len(distinct_album_keys) > 1 or (len(distinct_album_keys) == 1 and is_container_dir and any(not bt for bt in per_file_book_title)):
                # Mappen inneholder flere lydbøker (eller en samlemappe med både merkede og umerkede filer)
                clusters: dict[str, list[Path]] = {}
                untagged_entries: list[tuple[Path, str, bool, str]] = []
                for f, bt, st_title, has_pt, fn_b in zip(
                    files, per_file_book_title, per_file_single_title, per_file_has_part_title, per_file_fn_book
                ):
                    if bt:
                        clusters.setdefault(bt.lower(), []).append(f)
                    elif has_pt and st_title:
                        clusters.setdefault(st_title.lower(), []).append(f)
                    else:
                        untagged_entries.append((f, st_title, has_pt, fn_b))

                # Knytt umerkede flerfilsbøker enten til eksisterende kluster (hvis en enkeltfil manglet ID3-tag)
                # eller slå sammen 2+ umerkede filer med samme flerfils-bokstamme i filnavn / title-tag!
                pending_fn_groups: dict[str, list[Path]] = {}
                leftover_untagged: list[Path] = []
                for uf, st_title, _has_pt, fn_b in untagged_entries:
                    cand_key = (fn_b or "").strip().lower()
                    if cand_key and cand_key in clusters:
                        clusters[cand_key].append(uf)
                    elif cand_key:
                        pending_fn_groups.setdefault(cand_key, []).append(uf)
                    elif st_title and st_title.lower() in clusters:
                        clusters[st_title.lower()].append(uf)
                    else:
                        leftover_untagged.append(uf)

                for fn_key, fn_files in pending_fn_groups.items():
                    if len(fn_files) >= 2:
                        clusters.setdefault(fn_key, []).extend(fn_files)
                    else:
                        leftover_untagged.extend(fn_files)

                base_rel = "" if book_dir == root else str(book_dir.relative_to(root))
                for c_key, c_files in clusters.items():
                    if len(c_files) == 1:
                        rk = str(c_files[0].relative_to(root))
                    else:
                        rk = f"{base_rel}::book::{c_key}" if base_rel else f"root::book::{c_key}"
                    built = self._build_book_record(
                        root=root,
                        source_kind=source_kind,
                        book_dir=book_dir,
                        files=c_files,
                        rel_key=rk,
                        book_dir_is_container=True,
                    )
                    if built:
                        books.append(built)
                for uf in leftover_untagged:
                    built = self._build_book_record(
                        root=root,
                        source_kind=source_kind,
                        book_dir=uf.parent,
                        files=[uf],
                        rel_key=str(uf.relative_to(root)),
                        book_dir_is_container=True,
                    )
                    if built:
                        books.append(built)
            elif len(distinct_album_keys) == 1:
                only_key = next(iter(distinct_album_keys))
                rk = f"root::book::{only_key}" if book_dir == root else str(book_dir.relative_to(root))
                built = self._build_book_record(
                    root=root,
                    source_kind=source_kind,
                    book_dir=book_dir,
                    files=files,
                    rel_key=rk,
                    book_dir_is_container=is_container_dir,
                )
                if built:
                    books.append(built)
            else:
                # Ingen album-tag på noen av filene:
                # I samlemappe (root / forfattermappe) forsøk først gruppering på flerfils-filnavnstamme per bok,
                # deretter felles title-prefiks eller dedikert undermappe.
                if is_container_dir:
                    fn_clusters: dict[str, list[Path]] = {}
                    no_fn_files: list[Path] = []
                    for f, st_title, has_pt, fn_b in zip(files, per_file_single_title, per_file_has_part_title, per_file_fn_book):
                        gk = (fn_b or (st_title if has_pt else "")).strip().lower()
                        if gk:
                            fn_clusters.setdefault(gk, []).append(f)
                        else:
                            no_fn_files.append(f)
                    multi_fn = {k: v for k, v in fn_clusters.items() if len(v) >= 2}
                    if multi_fn:
                        base_rel = "" if book_dir == root else str(book_dir.relative_to(root))
                        for c_key, c_files in multi_fn.items():
                            rk = f"{base_rel}::book::{c_key}" if base_rel else f"root::book::{c_key}"
                            built = self._build_book_record(
                                root=root,
                                source_kind=source_kind,
                                book_dir=book_dir,
                                files=c_files,
                                rel_key=rk,
                                book_dir_is_container=True,
                            )
                            if built:
                                books.append(built)
                        for k, v in fn_clusters.items():
                            if len(v) == 1:
                                no_fn_files.extend(v)
                        for sf in no_fn_files:
                            built = self._build_book_record(
                                root=root,
                                source_kind=source_kind,
                                book_dir=sf.parent,
                                files=[sf],
                                rel_key=str(sf.relative_to(root)),
                                book_dir_is_container=True,
                            )
                            if built:
                                books.append(built)
                        continue

                common_from_titles = _extract_common_title_prefix(
                    [str((self._probe_audio_file(f).get("tags") or {}).get("title") or "") for f in files]
                )
                distinct_single_titles = {t.lower() for t in per_file_single_title if t}
                has_embedded_multichap = any(len(self._probe_audio_file(f).get("chapters") or []) > 1 for f in files)

                if common_from_titles or (book_dir != root and not m4b_only and not has_embedded_multichap):
                    rk = (
                        f"root::book::{common_from_titles.lower()}"
                        if book_dir == root
                        else str(book_dir.relative_to(root))
                    )
                    built = self._build_book_record(
                        root=root,
                        source_kind=source_kind,
                        book_dir=book_dir,
                        files=files,
                        rel_key=rk,
                    )
                    if built:
                        books.append(built)
                elif book_dir == root and looks_multipart and not m4b_only and len(distinct_single_titles) <= 1:
                    built = self._build_book_record(
                        root=root,
                        source_kind=source_kind,
                        book_dir=book_dir,
                        files=files,
                        rel_key="root::multipart_audiobook",
                    )
                    if built:
                        books.append(built)
                else:
                    for sf in files:
                        built = self._build_book_record(
                            root=root,
                            source_kind=source_kind,
                            book_dir=sf.parent,
                            files=[sf],
                            rel_key=str(sf.relative_to(root)),
                            book_dir_is_container=True,
                        )
                        if built:
                            books.append(built)

        return books

    @staticmethod
    def _is_multipart_m4b(path: Path, probe: dict[str, Any]) -> bool:
        """Avgjør om en .m4b-fil er én del av en flerfilsbok (f.eks. Part 1 / Part 2 eller trk=1/2) fremfor en frittstående enkeltbok."""
        tags = probe.get("tags") or {}
        tot_trk = _parse_total_count(tags.get("track") or tags.get("trck") or tags.get("tracknumber"))
        if tot_trk is not None and tot_trk >= 2:
            return True
        tot_dsc = _parse_total_count(tags.get("disc") or tags.get("tpos") or tags.get("discnumber"))
        if tot_dsc is not None and tot_dsc >= 2:
            return True
        for text_cand in (path.stem, str(tags.get("title") or ""), str(tags.get("album") or "")):
            if text_cand and _EXPLICIT_PART_MARKER_RE.search(text_cand):
                return True
        return False

    def _build_book_record(
        self,
        *,
        root: Path,
        source_kind: str,
        book_dir: Path,
        files: list[Path],
        rel_key: str,
        book_dir_is_container: bool = False,
    ) -> dict[str, Any] | None:
        if not files:
            return None

        book_uid = _compute_book_uid(source_kind, rel_key)
        raw_probes = [self._probe_audio_file(f) for f in files]

        # Filtrer ut identiske duplikatkopier i samme bok (f.eks. Finder/iTunes "Part 1 1.m4b" ved siden av "Part 1.m4b")
        # slik at samme del ikke spilles to ganger på rad.
        if len(files) > 1:
            by_exact_stem: dict[tuple[Path, str, str], tuple[int, int]] = {}
            file_stats: list[tuple[int, int, str]] = []
            for f_p, pr in zip(files, raw_probes):
                try:
                    f_sz = int(f_p.stat().st_size)
                except OSError:
                    f_sz = 0
                dur_i = int(round(float(pr.get("duration_sec") or 0.0)))
                s_low = _nfc(f_p.stem).strip().lower()
                by_exact_stem[(f_p.parent, s_low, f_p.suffix.lower())] = (f_sz, dur_i)
                file_stats.append((f_sz, dur_i, s_low))

            filtered_files: list[Path] = []
            filtered_probes: list[dict[str, Any]] = []
            for f_p, pr, (f_sz, dur_i, s_low) in zip(files, raw_probes, file_stats):
                m_dup = _DUP_COPY_SUFFIX_RE.search(s_low)
                if m_dup and f_sz > 512 and dur_i > 0:
                    orig_stem = s_low[: m_dup.start()].strip()
                    orig_info = by_exact_stem.get((f_p.parent, orig_stem, f_p.suffix.lower()))
                    if orig_info is not None and orig_info[0] == f_sz and abs(orig_info[1] - dur_i) <= 1:
                        continue
                filtered_files.append(f_p)
                filtered_probes.append(pr)
            files = filtered_files
            raw_probes = filtered_probes

        # Sorter flerfilsbøker primært etter (disc, track)-metadata + plate-/sporindeks fra filnavn når tag mangler,
        # slik at flerplatebøker ("1-01 .. 2-01" / "CD 01 .. CD 02") aldri flettes på tvers av plater!
        if len(files) > 1:
            indexed_pairs: list[tuple[int, int, list[Any], Path, dict[str, Any]]] = []
            valid_track_count = 0
            seen_disc_track: set[tuple[int, int]] = set()
            for f_p, pr in zip(files, raw_probes):
                t_map = pr.get("tags") or {}
                tr_n = _parse_index_number(t_map.get("track") or t_map.get("trck") or t_map.get("tracknumber") or t_map.get("part"))
                dc_n = _parse_index_number(t_map.get("disc") or t_map.get("tpos") or t_map.get("discnumber"))
                stem_nfc = _nfc(f_p.stem).strip()

                # Hvis filen mangler disc-tag: sjekk undermappe (CD2/), "CD 02" i filnavn, eller ledende "2-01 " i filnavn
                if dc_n is None and f_p.parent != book_dir:
                    m_sub_d = re.search(r"(\d{1,3})", f_p.parent.name)
                    if m_sub_d and _DISC_DIR_RE.match(f_p.parent.name):
                        dc_n = int(m_sub_d.group(1))
                if dc_n is None:
                    m_fn_cd = re.search(r"\b(?:cd|disc|disk|plate)\s*\.?\s*0*(\d{1,3})\b", stem_nfc, re.IGNORECASE)
                    if m_fn_cd:
                        dc_n = int(m_fn_cd.group(1))
                    else:
                        m_fn_dt = re.match(r"^0*(\d{1,2})\s*-\s*0*(\d{2,3})(?:\s|[_.-])", stem_nfc)
                        if m_fn_dt:
                            dc_n = int(m_fn_dt.group(1))
                            if tr_n is None:
                                tr_n = int(m_fn_dt.group(2))

                if tr_n is None:
                    m_pt = re.search(
                        r"\b(?:part|del|pt|spor|track|audiotrack|kapittel|kap|chapter)\s*\.?\s*0*(\d{1,4})\b",
                        stem_nfc,
                        re.IGNORECASE,
                    )
                    if m_pt:
                        tr_n = int(m_pt.group(1))
                    else:
                        m_seq = re.search(r"\s0*(\d{3,5})$", stem_nfc)
                        if m_seq:
                            tr_n = int(m_seq.group(1))

                eff_disc = dc_n if dc_n is not None else 1
                if tr_n is not None and tr_n > 0:
                    valid_track_count += 1
                    seen_disc_track.add((eff_disc, tr_n))
                rel_for_nat = str(f_p.relative_to(book_dir)) if f_p.is_relative_to(book_dir) else f_p.name
                indexed_pairs.append((eff_disc, tr_n if (tr_n is not None and tr_n > 0) else 999_999, _natural_key(rel_for_nat), f_p, pr))

            if valid_track_count >= max(2, int(len(files) * 0.7)) and len(seen_disc_track) >= max(2, int(valid_track_count * 0.8)):
                indexed_pairs.sort(key=lambda item: (item[0], item[1], item[2]))
                files = [item[3] for item in indexed_pairs]
                probes = [item[4] for item in indexed_pairs]
            else:
                probes = raw_probes
        else:
            probes = raw_probes

        raw_stems_low = {f.stem.strip().lower() for f in files}

        # Les sidecar-metadata fra bokmappen (og eventuelt nærmeste undermappe som CD1/ eller overordnet bokmappe)
        sidecar: dict[str, Any] = {}
        if book_dir != root:
            sidecar.update(self._read_folder_sidecars(book_dir))
        elif len(files) > 1:
            sidecar.update(self._read_folder_sidecars(root))
        sub_parents = []
        for f in files:
            if f.parent != book_dir and f.parent not in sub_parents:
                sub_parents.append(f.parent)
        for sp in sub_parents[:2]:
            for k, v in self._read_folder_sidecars(sp).items():
                if v:
                    sidecar.setdefault(k, v)

        override = self._load_override_meta(book_uid)
        dir_title, dir_author, dir_series, dir_series_part = _humanize_directory_structure(book_dir, root)
        if book_dir_is_container and not _is_nas_virtual_root(book_dir, root):
            # Mappen er en forfatter-/seriemappe som også har undermapper med andre bøker:
            # bruk mappenavnet som forfatter-hint, ikke som boktittel!
            if not dir_author and dir_title:
                dir_author = _clean_person_name(dir_title)
            dir_title = ""

        # --- 1. Utled FORFATTER via konsensus på tvers av alle lydfilenes tags + sidecars + mappestruktur ---
        author_votes_primary: list[str] = []
        author_votes_secondary: list[str] = []
        narrator_from_text_cands: list[str] = []

        for pr in probes:
            tg = pr.get("tags") or {}
            for ak in ("author", "authors", "writer", "album_artist", "albumartist", "album artist", "tpe2", "aart", "sort_album_artist"):
                val = str(tg.get(ak) or "").strip()
                if val:
                    m_nar = _NARRATOR_IN_TEXT_RE.search(val)
                    if m_nar:
                        narrator_from_text_cands.append(_clean_person_name(m_nar.group(1)))
                        val = val[: m_nar.start()].strip(" -–—,:;(/")
                    c_a = _clean_person_name(val)
                    if c_a:
                        author_votes_primary.append(c_a)
                        break
            for ak2 in ("artist", "tpe1", "original artist", "tope", "sort_artist"):
                val2 = str(tg.get(ak2) or "").strip()
                if val2:
                    m_nar2 = _NARRATOR_IN_TEXT_RE.search(val2)
                    if m_nar2:
                        narrator_from_text_cands.append(_clean_person_name(m_nar2.group(1)))
                        val2 = val2[: m_nar2.start()].strip(" -–—,:;(/")
                    c_a2 = _clean_person_name(val2)
                    if c_a2:
                        author_votes_secondary.append(c_a2)
                        break

        author = str(
            override.get("author")
            or _clean_person_name(str(sidecar.get("author") or ""))
            or _pick_consensus_value(author_votes_primary)
            or _pick_consensus_value(author_votes_secondary)
            or dir_author
            or ""
        ).strip()[:180]
        if "\ufffd" in author and dir_author and "\ufffd" not in dir_author:
            author = dir_author[:180]

        # --- 2. Utled BOKTITTEL via konsensus i metadata + sidecars (ALDRI stol på rått filnavn!) ---
        book_tag_votes: list[str] = []
        raw_track_titles: list[str] = []
        for pr in probes:
            tg = pr.get("tags") or {}
            if tg.get("title"):
                raw_track_titles.append(str(tg["title"]).strip())
            for bk in ("book_title", "booktitle", "book", "album", "talb", "work", "contentgroup", "tit1", "sort_album", "album-sort"):
                val_b = str(tg.get(bk) or "").strip()
                if val_b:
                    cleaned_b = _clean_book_title_candidate(val_b, author_hint=author, raw_stems=raw_stems_low)
                    if cleaned_b:
                        book_tag_votes.append(cleaned_b)
                        break

        title = ""
        if override.get("title"):
            title = str(override["title"]).strip()[:240]
        if not title and sidecar.get("title"):
            title = _clean_book_title_candidate(str(sidecar["title"]), author_hint=author) or str(sidecar["title"]).strip()[:240]
        if not title:
            title = _pick_consensus_value(book_tag_votes)
            # For frittstående enkeltfils-.m4b der album-tag kun var serieprefikset ("3. Artemis Fowl"),
            # men title-tag har full undertittel ("3. Artemis Fowl - Evighetskoden"), bruk den mer spesifikke tittelen!
            if len(files) == 1 and raw_track_titles:
                cand_full = _clean_book_title_candidate(raw_track_titles[0], author_hint=author, raw_stems=raw_stems_low)
                if cand_full and (not title or (len(cand_full) > len(title) and cand_full.lower().startswith(title.lower()))):
                    title = cand_full
        if not title:
            if len(files) == 1 and raw_track_titles:
                title = _clean_book_title_candidate(raw_track_titles[0], author_hint=author, raw_stems=raw_stems_low)
            elif len(files) > 1 and raw_track_titles:
                title = _extract_common_title_prefix(raw_track_titles, author_hint=author)
        if not title and dir_title:
            title = dir_title
        if not title and len(files) > 1:
            fn_votes = [s for s in (_extract_filename_multipart_book_stem(f) for f in files) if s]
            if fn_votes:
                title = _pick_consensus_value(fn_votes)
        if not title and len(files) == 1:
            # Siste mulighet for enkeltfil uten både tags, sidecars og bokmappe: kun aksepter humanisert tittel hvis den IKKE er støy/kode
            cand_single = _clean_book_title_candidate(files[0].stem, author_hint=author)
            title = cand_single
        if title and (" - " in title or " – " in title) and not author:
            sp_parts = [p.strip() for p in re.split(r"\s+[-–—]\s+", title, maxsplit=1)]
            if len(sp_parts) == 2 and len(sp_parts[0].split()) in (2, 3, 4) and not re.search(r"\d", sp_parts[0]) and len(sp_parts[1]) >= 2:
                cand_auth = _clean_person_name(sp_parts[0])
                if cand_auth:
                    author = cand_auth
                    title = sp_parts[1]
        if "\ufffd" in title and dir_title and "\ufffd" not in dir_title:
            title = dir_title[:240]
        emb_clean_t, emb_series, emb_part = _extract_embedded_series_from_title(title)
        if emb_clean_t and not override.get("title"):
            title = emb_clean_t
        if not title:
            title = "Ukjent lydbok"

        # --- 3. Utled INNLESER (eksplisitt tag -> composer/performer -> tekstuttrekk fra kommentar/beskrivelse) ---
        explicit_narrator_votes: list[str] = []
        composer_narrator_votes: list[str] = []
        for pr in probes:
            tg = pr.get("tags") or {}
            for nk in ("narrator", "narrators", "read_by", "readby", "reader", "voiced_by", "nrt"):
                nv = _clean_person_name(str(tg.get(nk) or ""))
                if nv:
                    explicit_narrator_votes.append(nv)
                    break
            for ck in ("composer", "tcom", "performer", "conductor", "tpe3"):
                cv = _clean_person_name(str(tg.get(ck) or ""))
                if cv and cv.lower() != author.lower():
                    composer_narrator_votes.append(cv)
                    break
            for dk in ("comment", "description", "longdescription", "synopsis", "subtitle", "lyrics"):
                dtxt = str(tg.get(dk) or "")
                if dtxt:
                    m_nt = _NARRATOR_IN_TEXT_RE.search(dtxt)
                    if m_nt:
                        cn = _clean_person_name(m_nt.group(1))
                        if cn:
                            narrator_from_text_cands.append(cn)

        narrator = str(
            override.get("narrator")
            or _clean_person_name(str(sidecar.get("narrator") or ""))
            or _pick_consensus_value(explicit_narrator_votes)
            or _pick_consensus_value(composer_narrator_votes)
            or _pick_consensus_value([n for n in narrator_from_text_cands if n])
            or ""
        ).strip()[:180]

        # --- 4. Utled BESKRIVELSE (inkl. Audiobook Builder 'lyrics'-tag, filtrert for LAME / Lavf / LRC-tidskoder) ---
        desc_candidates: list[str] = []
        for pr in probes[:5]:
            tg = pr.get("tags") or {}
            for dk in ("description", "longdescription", "ldes", "synopsis", "summary", "desc", "lyrics", "comment"):
                raw_d = str(tg.get(dk) or "").strip()
                if not raw_d or _ENCODER_COMMENT_NOISE_RE.match(raw_d) or _LRC_TIMESTAMP_RE.search(raw_d):
                    continue
                cleaned_d = _clean_description(raw_d)
                if cleaned_d and len(cleaned_d) >= 12 and not _ENCODER_COMMENT_NOISE_RE.match(cleaned_d):
                    if cleaned_d.lower() not in {title.lower(), author.lower()}:
                        desc_candidates.append(cleaned_d)
                        break

        raw_desc = (
            override.get("description")
            or sidecar.get("description")
            or (max(desc_candidates, key=len) if desc_candidates else "")
        )
        description = _clean_description(str(raw_desc))

        # --- 5. Utled SERIE & BOKNUMMER ---
        series_votes: list[str] = []
        series_part_votes: list[str] = []
        for pr in probes[:5]:
            tg = pr.get("tags") or {}
            sv = str(tg.get("series") or tg.get("movement") or tg.get("movement name") or tg.get("mvnm") or tg.get("show") or "").strip()
            if sv and not _is_noise_or_raw_filename(sv) and sv.lower() != title.lower():
                series_votes.append(sv[:140])
            spv = str(tg.get("series-part") or tg.get("series_index") or tg.get("movement_index") or tg.get("mvin") or "").strip()
            if spv:
                series_part_votes.append(spv[:24])

        series = str(sidecar.get("series") or _pick_consensus_value(series_votes) or dir_series or emb_series or "").strip()[:140]
        if series.lower() in {title.lower(), author.lower()}:
            series = ""
        # Sjekk også om enkeltfils filnavn bærer eksplisitt boknummer ("01 1. Drømmen om Narnia.m4b" -> bok 1)
        fn_book_num = ""
        if len(files) == 1:
            m_fnb = re.match(r"^(?:0+\d{1,2}\s+)?0*([1-9]\d?)\.\s+[A-ZÆØÅÄÖ]", _nfc(files[0].stem).strip())
            if m_fnb:
                fn_book_num = m_fnb.group(1)
        series_part = str(
            sidecar.get("series_part")
            or _pick_consensus_value(series_part_votes)
            or dir_series_part
            or emb_part
            or fn_book_num
            or ""
        ).strip()[:24]

        # --- 6. Bygg samlet kapittel-tidslinje (100 % fri for rå filnavn!) ---
        chapters: list[dict[str, Any]] = []
        file_entries: list[dict[str, Any]] = []
        cum_sec = 0.0

        total_size_bytes = 0
        _mime_by_ext = {
            ".m4b": "audio/mp4",
            ".m4a": "audio/mp4",
            ".mp4": "audio/mp4",
            ".mp3": "audio/mpeg",
            ".aac": "audio/aac",
            ".flac": "audio/flac",
            ".wav": "audio/wav",
            ".ogg": "audio/ogg",
            ".oga": "audio/ogg",
            ".opus": "audio/ogg",
        }
        for f_idx, (f_path, pr) in enumerate(zip(files, probes)):
            f_dur = max(1.0, float(pr.get("duration_sec") or 0.0))
            f_rel = str(f_path.relative_to(root)).replace("\\", "/")
            f_start = int(round(cum_sec))
            f_end = int(round(cum_sec + f_dur))
            try:
                f_size = max(0, int(f_path.stat().st_size))
            except OSError:
                f_size = 0
            total_size_bytes += f_size
            f_ext = f_path.suffix.lower()
            file_entries.append(
                {
                    "file_index": f_idx,
                    "file_rel_path": f_rel,
                    "abs_path": str(f_path),
                    "start_sec": f_start,
                    "end_sec": f_end,
                    "duration_sec": max(1, int(round(f_dur))),
                    "size_bytes": f_size,
                    "ext": f_ext,
                    "mime_type": _mime_by_ext.get(f_ext, "audio/mp4"),
                }
            )

            emb_chaps = pr.get("chapters") or []
            if len(files) == 1 and emb_chaps:
                for ch in emb_chaps:
                    c_st = max(0, int(ch.get("start_sec") or 0))
                    c_en = max(c_st + 1, int(ch.get("end_sec") or f_end))
                    ch_num = len(chapters) + 1
                    ch_disp = _clean_chapter_display_title(
                        str(ch.get("title") or ""),
                        chapter_num=ch_num,
                        book_title=title,
                        author=author,
                    )
                    chapters.append(
                        {
                            "index": len(chapters),
                            "title": ch_disp,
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
                    ch_num = len(chapters) + 1
                    ch_disp = _clean_chapter_display_title(
                        str(ch.get("title") or ""),
                        chapter_num=ch_num,
                        book_title=title,
                        author=author,
                    )
                    chapters.append(
                        {
                            "index": len(chapters),
                            "title": ch_disp,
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
                raw_ch_tag = str(f_tags.get("title") or "").strip()
                ch_num = len(chapters) + 1
                ch_label = _clean_chapter_display_title(
                    raw_ch_tag,
                    chapter_num=ch_num,
                    book_title=title,
                    author=author,
                    is_single_file_without_subchapters=(len(files) == 1),
                )
                chapters.append(
                    {
                        "index": len(chapters),
                        "title": ch_label,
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
        embedded_art_files = [f for f, p in zip(files, probes) if p.get("has_embedded_art")]
        cover_id = self._ensure_book_cover(
            book_uid,
            book_dir,
            embedded_art_files,
            extra_search_dirs=sub_parents[:3],
            book_dir_is_container=book_dir_is_container,
            primary_stem=files[0].stem if len(files) == 1 else "",
        )
        cover_url = f"/artwork/audiobook/{cover_id}" if cover_id else ""

        latest_mtime = max((f.stat().st_mtime for f in files if f.exists()), default=0.0)
        built_record = {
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
            "total_size_bytes": total_size_bytes,
            "cover_id": cover_id,
            "cover_url": cover_url,
            "added_ts": int(latest_mtime),
            "chapters": chapters,
            "files": file_entries,
        }
        # Publiser nye bøker inkrementelt kun under aller første innlesing på tomt arkiv,
        # slik at reskanninger bytter indeks atomisk uten å blande gamle enkeltfil-UIDer med nye samlede bøker.
        with self._lock:
            if self._last_scan_ts == 0.0 and book_uid not in self._books_by_uid:
                self._books_by_uid[book_uid] = built_record
                self._scan_status["books_count"] = len(self._books_by_uid)
        return built_record

    def get_scan_status(self) -> dict[str, Any]:
        with self._lock:
            st = dict(self._scan_status)
            st["books_count"] = len(self._books_by_uid)
            return st

    def start_background_scan(self, force: bool = True, reason: str = "manual") -> dict[str, Any]:
        if self.is_simulator:
            self.scan_library(force=force, reason=reason)
            if callable(self._on_state_change_cb):
                try:
                    self._on_state_change_cb()
                except Exception:
                    pass
            return self.get_scan_status()

        with self._lock:
            if self._scan_status.get("scanning"):
                if force:
                    self._pending_rescan = True
                return dict(self._scan_status)
            self._scan_status["scanning"] = True
            self._scan_status["phase"] = "discovering"
            self._scan_status["processed"] = 0
            self._scan_status["total"] = 0
            self._scan_status["last_reason"] = reason

        def _worker() -> None:
            cur_force = force
            cur_reason = reason
            while True:
                try:
                    self.scan_library(force=cur_force, reason=cur_reason)
                    if callable(self._on_state_change_cb):
                        try:
                            self._on_state_change_cb()
                        except Exception:
                            pass
                except Exception as exc:
                    logger.warning("Bakgrunnsskanning av lydbøker feilet: %s", exc)
                    with self._lock:
                        self._scan_status["scanning"] = False
                        self._scan_status["phase"] = "idle"
                    break
                with self._lock:
                    if self._pending_rescan:
                        self._pending_rescan = False
                        cur_force = True
                        cur_reason = "followup"
                        self._scan_status["scanning"] = True
                        self._scan_status["phase"] = "discovering"
                        self._scan_status["processed"] = 0
                        self._scan_status["total"] = 0
                        continue
                    self._scan_status["scanning"] = False
                    self._scan_status["phase"] = "idle"
                    break

        threading.Thread(target=_worker, name="midio-ab-scan", daemon=True).start()
        return self.get_scan_status()

    @staticmethod
    def _deduplicate_books_list(raw_books: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], dict[str, str]]:
        """Slår sammen dupliserte lydbøker på tvers av monterte SMB-shares (f.eks. nas_1 + nas_2) og velger beste utgave."""
        if len(raw_books) <= 1:
            return raw_books, {}

        def _book_quality_score(b: dict[str, Any]) -> tuple[int, int, int, int, int]:
            files = b.get("files") or []
            is_m4b = 1 if (files and all(str(fe.get("ext") or "").lower() == ".m4b" for fe in files)) else 0
            clean_unicode = 1 if ("\ufffd" not in (b.get("title") or "") and "\ufffd" not in (b.get("author") or "")) else 0
            has_meta = (
                (2 if b.get("has_cover") else 0)
                + (2 if b.get("description") else 0)
                + (1 if b.get("series") else 0)
                + (1 if b.get("narrator") else 0)
            )
            chap_cnt = int(b.get("chapter_count") or len(b.get("chapters") or []))
            return (clean_unicode, is_m4b, has_meta, chap_cnt, -len(files))

        # 1. Primær gruppering på (source_kind, fold(title), fold(author))
        by_exact_key: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
        authorless: list[dict[str, Any]] = []
        for b in raw_books:
            sk = str(b.get("source_kind") or "local")
            tf = _fold_ab_search_key(b.get("title") or "")
            af = _fold_ab_search_key(b.get("author") or "")
            if not tf:
                by_exact_key[(sk, str(b.get("book_uid")), "")] = [b]
            elif not af:
                authorless.append(b)
            else:
                by_exact_key.setdefault((sk, tf, af), []).append(b)

        # Knytt duplikater med manglende forfatter ("Arven etter Arn" av "Va"/"") til matchende tittel+varighet
        title_index: dict[tuple[str, str], list[tuple[str, str, str]]] = {}
        for k_tup in by_exact_key:
            title_index.setdefault((k_tup[0], k_tup[1]), []).append(k_tup)
        for ab in authorless:
            sk = str(ab.get("source_kind") or "local")
            tf = _fold_ab_search_key(ab.get("title") or "")
            cands = title_index.get((sk, tf)) or []
            ab_dur = float(ab.get("duration_sec") or 0.0)
            matched_k = None
            for ck in cands:
                ref_b = by_exact_key[ck][0]
                ref_dur = float(ref_b.get("duration_sec") or 0.0)
                if ab_dur <= 0 or ref_dur <= 0 or abs(ab_dur - ref_dur) / max(ab_dur, ref_dur) <= 0.08:
                    matched_k = ck
                    break
            if matched_k is not None:
                by_exact_key[matched_k].append(ab)
            else:
                by_exact_key.setdefault((sk, tf, ""), []).append(ab)

        merged_out: list[dict[str, Any]] = []
        alt_map: dict[str, str] = {}
        for _k, grp in by_exact_key.items():
            if len(grp) == 1:
                merged_out.append(grp[0])
                continue
            grp.sort(key=_book_quality_score, reverse=True)
            best = dict(grp[0])
            alt_uids: list[str] = list(best.get("alternate_uids") or [])
            for other in grp[1:]:
                ouid = str(other.get("book_uid") or "")
                if ouid and ouid != best["book_uid"] and ouid not in alt_uids:
                    alt_uids.append(ouid)
                    alt_map[ouid] = str(best["book_uid"])
                for fld in ("author", "narrator", "description", "series", "series_part", "cover_id"):
                    if not best.get(fld) and other.get(fld):
                        best[fld] = other[fld]
                if not best.get("has_cover") and other.get("has_cover"):
                    best["has_cover"] = True
            if alt_uids:
                best["alternate_uids"] = alt_uids
            merged_out.append(best)

        # 2. Foren små stavevariasjoner i samme forfatters navn på tvers av bøker (f.eks. "Alistair Maclean" -> "Alistair MacLean")
        auth_variants: dict[str, list[str]] = {}
        for b in merged_out:
            a = str(b.get("author") or "").strip()
            if a:
                auth_variants.setdefault(_fold_ab_search_key(a), []).append(a)
        canon_authors: dict[str, str] = {}
        for af, alist in auth_variants.items():
            # Foretrekk variant med flest store bokstaver inni etternavn ("MacLean") eller rikest tegnsetting ("C.S. Lewis")
            canon_authors[af] = max(alist, key=lambda x: (sum(1 for c in x if c.isupper()), x.count("."), Counter(alist)[x]))
        for b in merged_out:
            a = str(b.get("author") or "").strip()
            if a:
                b["author"] = canon_authors.get(_fold_ab_search_key(a), a)

        return merged_out, alt_map

    def scan_library(self, force: bool = False, reason: str = "auto") -> list[dict[str, Any]]:
        now = time.time()
        with self._lock:
            if not force and self._books_by_uid and (now - self._last_scan_ts) < 8.0:
                return [self._summary_view(b) for b in self._books_by_uid.values()]

        with self._scan_run_lock:
            now2 = time.time()
            with self._lock:
                if not force and self._books_by_uid and (now2 - self._last_scan_ts) < 8.0:
                    return [self._summary_view(b) for b in self._books_by_uid.values()]
                self._scan_status["scanning"] = True
                self._scan_status["phase"] = "discovering"
                self._scan_status["processed"] = 0
                self._scan_status["total"] = 0
                self._scan_status["last_reason"] = reason

            try:
                books_list: list[dict[str, Any]] = []
                books_list.extend(self._collect_book_units_in_root(self.local_root, "local"))
                if self.nas_root.is_dir():
                    with self._lock:
                        self._scan_status["phase"] = "indexing_nas"
                    books_list.extend(self._collect_book_units_in_root(self.nas_root, "nas"))

                books_list, alt_map = self._deduplicate_books_list(books_list)
                books_list.sort(
                    key=lambda b: (
                        _natural_key(b["author"]),
                        _natural_key(b["series"] or ""),
                        _natural_key(b.get("series_part") or ""),
                        _natural_key(b["title"]),
                    )
                )
                by_uid = {b["book_uid"]: b for b in books_list}
                done_ts = time.time()
                with self._lock:
                    self._books_by_uid = by_uid
                    self._alt_uid_to_primary = alt_map
                    self._last_scan_ts = done_ts
                    self._scan_status["books_count"] = len(by_uid)
                    self._scan_status["last_scan_ts"] = int(done_ts)
                self._save_probe_cache(books_snapshot=books_list)
                return [self._summary_view(b) for b in books_list]
            finally:
                with self._lock:
                    if not self._pending_rescan:
                        self._scan_status["scanning"] = False
                        self._scan_status["phase"] = "idle"

    @staticmethod
    def _summary_view(book: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in book.items() if k not in {"chapters", "files"}}

    def list_books(self, query: str = "", force_rescan: bool = False) -> list[dict[str, Any]]:
        if self.is_simulator:
            items = self.scan_library(force=force_rescan)
        else:
            now = time.time()
            with self._lock:
                has_cached = bool(self._books_by_uid)
                last_ts = self._last_scan_ts
                currently_scanning = bool(self._scan_status.get("scanning"))
            if force_rescan:
                self.start_background_scan(force=True, reason="manual")
            elif not currently_scanning and (last_ts == 0.0 or not has_cached and (now - last_ts) > 15.0):
                self.start_background_scan(force=True, reason="initial")
            elif not currently_scanning and (now - last_ts) > 300.0:
                self.start_background_scan(force=False, reason="auto_check")

            with self._lock:
                sorted_books = sorted(
                    self._books_by_uid.values(),
                    key=lambda b: (
                        _natural_key(b.get("author") or ""),
                        _natural_key(b.get("series") or ""),
                        _natural_key(b.get("series_part") or ""),
                        _natural_key(b.get("title") or ""),
                    ),
                )
                items = [self._summary_view(b) for b in sorted_books]

        q_fold = _fold_ab_search_key(query or "")
        if not q_fold:
            return items
        q_tokens = q_fold.split()
        matched: list[dict[str, Any]] = []
        for b in items:
            hay = _fold_ab_search_key(
                f"{b.get('title') or ''} {b.get('author') or ''} {b.get('narrator') or ''} {b.get('series') or ''} {b.get('description') or ''}"
            )
            if all(tok in hay for tok in q_tokens) or q_fold.replace(" ", "") in hay.replace(" ", ""):
                matched.append(b)
        return matched

    def _heal_book_slot_file_paths(self, book: dict[str, Any]) -> None:
        """Selvheler filstier dersom en NAS-mappe er migrert fra direkte rotmontering til nas_1..nas_12-spor før ny skanning er ferdig."""
        if not isinstance(book, dict) or book.get("source_kind") != "nas":
            return
        files = book.get("files")
        if not isinstance(files, list) or not files or not self.nas_root.is_dir():
            return
        slot_dirs: list[Path] | None = None
        for fe in files:
            if not isinstance(fe, dict):
                continue
            cur_abs = Path(str(fe.get("abs_path") or ""))
            if cur_abs.is_file():
                continue
            rel_raw = str(fe.get("file_rel_path") or "").replace("\\", "/").strip("/")
            if not rel_raw:
                continue
            segs = [p for p in rel_raw.split("/") if p and p not in {".", ".."}]
            if not segs:
                continue
            stripped = segs[1:] if (len(segs) > 1 and _NAS_SLOT_DIR_RE.match(segs[0].lower())) else segs
            if slot_dirs is None:
                try:
                    slot_dirs = [
                        d
                        for d in sorted(self.nas_root.iterdir(), key=lambda p: p.name)
                        if _NAS_SLOT_DIR_RE.match(d.name.lower()) and not d.is_symlink() and d.is_dir()
                    ]
                except OSError:
                    slot_dirs = []
            candidates = [*(sd.joinpath(*stripped) for sd in slot_dirs), self.nas_root.joinpath(*stripped)]
            for cand in candidates:
                try:
                    if cand.is_file():
                        fe["abs_path"] = str(cand)
                        fe["file_rel_path"] = str(cand.relative_to(self.nas_root)).replace("\\", "/")
                        break
                except (OSError, ValueError):
                    continue

    def _lookup_book_locked(self, book_uid: str) -> dict[str, Any] | None:
        b = self._books_by_uid.get(book_uid)
        if b is None and book_uid in self._alt_uid_to_primary:
            b = self._books_by_uid.get(self._alt_uid_to_primary[book_uid])
        return b

    def get_book(self, book_uid: str) -> dict[str, Any] | None:
        with self._lock:
            b = self._lookup_book_locked(book_uid)
        if b is None:
            if self.is_simulator:
                self.scan_library(force=True)
                with self._lock:
                    b = self._lookup_book_locked(book_uid)
            else:
                self.start_background_scan(force=True, reason="lookup")
        if b is None:
            return None
        self._heal_book_slot_file_paths(b)
        # Returner offentlig kopi uten interne abs_path i files
        copy_b = dict(b)
        copy_b["files"] = [{k: v for k, v in dict(fe).items() if k != "abs_path"} for fe in (b.get("files") or [])]
        copy_b["chapters"] = [dict(c) for c in b.get("chapters", [])]
        return copy_b

    def ensure_aac_compat_file(self, book_uid: str, file_index: int) -> dict[str, Any]:
        """Konverterer .opus/.ogg lydbokfil til kapittelbevarende AAC .m4a i /run/midio/ab_aac_cache for eldre iOS-enheter."""
        with self._lock:
            raw_b = self._lookup_book_locked(book_uid)
        if not raw_b:
            return {"ok": False, "error": "Fant ikke lydboken."}
        self._heal_book_slot_file_paths(raw_b)
        files = raw_b.get("files") or []
        if file_index < 0 or file_index >= len(files):
            return {"ok": False, "error": "Ugyldig filindeks."}
        fe = files[file_index]
        src_path = Path(str(fe.get("abs_path") or ""))
        if not src_path.is_file():
            return {"ok": False, "error": "Lydfilen er ikke tilgjengelig."}
        ffmpeg_bin = shutil.which("ffmpeg")
        if not ffmpeg_bin:
            return {"ok": False, "error": "ffmpeg mangler for AAC-konvertering."}

        cache_dir = self.run_dir / "ab_aac_cache"
        cache_dir.mkdir(parents=True, exist_ok=True)
        key = hashlib.sha1(f"{book_uid}:{file_index}:{src_path.stat().st_mtime_ns}".encode("utf-8")).hexdigest()[:24]
        out_m4a = cache_dir / f"ab_{key}.m4a"
        if not out_m4a.is_file() or out_m4a.stat().st_size < 256:
            # Hold maks 6 konverterte filer i /run tmpfs om gangen
            existing = sorted(cache_dir.glob("ab_*.m4a"), key=lambda p: p.stat().st_mtime)
            for old_p in existing[:-5]:
                old_p.unlink(missing_ok=True)
            tmp_m4a = cache_dir / f".ab_{key}.tmp.m4a"
            proc = subprocess.run(
                [
                    ffmpeg_bin,
                    "-y",
                    "-loglevel",
                    "error",
                    "-i",
                    str(src_path),
                    "-vn",
                    "-map_metadata",
                    "0",
                    "-map_chapters",
                    "0",
                    "-c:a",
                    "aac",
                    "-b:a",
                    "96k",
                    "-movflags",
                    "+faststart",
                    str(tmp_m4a),
                ],
                timeout=240.0,
                check=False,
            )
            if proc.returncode != 0 or not tmp_m4a.is_file():
                tmp_m4a.unlink(missing_ok=True)
                return {"ok": False, "error": "Kunne ikke konvertere lydbokfil til iOS AAC."}
            tmp_m4a.replace(out_m4a)

        return {
            "ok": True,
            "cache_filename": out_m4a.name,
            "size_bytes": int(out_m4a.stat().st_size),
            "mime_type": "audio/mp4",
        }

    def resolve_playback_target(self, book_uid: str, book_position_sec: int = 0) -> dict[str, Any] | None:
        """Oversetter ønsket bok-posisjon (sekunder i hele boka) til riktig kapittelfil, lokal offset og aktivt kapittel."""
        with self._lock:
            b = self._lookup_book_locked(book_uid)
        if b is None:
            self.scan_library(force=True)
            with self._lock:
                b = self._lookup_book_locked(book_uid)
        if b is None:
            return None
        self._heal_book_slot_file_paths(b)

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

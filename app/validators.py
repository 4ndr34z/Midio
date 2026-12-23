"""Streng input-validering, SSRF-vern og sti-validering (Zero Trust)."""

from __future__ import annotations

from copy import deepcopy
import ipaddress
import re
import socket
from typing import Any
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,100}$")
TIME_HHMM_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
MAC_RE = re.compile(r"^([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}$")
SINK_ID_RE = re.compile(r"^[a-zA-Z0-9_.:@-]{1,120}$")


class ValidationError(ValueError):
    """Kastes ved ugyldig brukerinput."""


def slugify_name(name: str) -> str:
    lowered = (
        name.lower()
        .replace("æ", "ae")
        .replace("ø", "o")
        .replace("å", "a")
    )
    cleaned = re.sub(r"[^a-z0-9]+", "-", lowered).strip("-")
    slug = cleaned[:90] or "kanal"
    if len(slug) < 2:
        slug = f"kanal-{slug}"
    return slug


def assert_public_hostname(hostname: str, port: int) -> None:
    """Løser DNS og avviser alle private, loopback-, link-local- og reserverte IP-adresser (SSRF-vern)."""
    if not hostname or hostname.lower() in {"localhost", "midio.local"} or hostname.endswith(".local"):
        raise ValidationError("Lokal nettverksadresse er ikke tillatt for eksterne strømmer.")

    try:
        infos = socket.getaddrinfo(hostname, port, proto=socket.IPPROTO_TCP)
    except socket.gaierror as exc:
        raise ValidationError("Kunne ikke slå opp vertsnavnet for strømme-URL.") from exc

    if not infos:
        raise ValidationError("Fant ingen IP-adresse for oppgitt URL.")

    for info in infos:
        ip_str = info[4][0]
        ip_obj = ipaddress.ip_address(ip_str)
        if (
            ip_obj.is_private
            or ip_obj.is_loopback
            or ip_obj.is_link_local
            or ip_obj.is_multicast
            or ip_obj.is_reserved
            or ip_obj.is_unspecified
        ):
            raise ValidationError("Interne eller reserverte IP-adresser er blokkert av sikkerhetshensyn.")


def validate_public_stream_url(raw_url: str) -> str:
    """Validerer at strømme-URL kun bruker http/https mot offentlig IP uten innebygde legitimasjonsdata."""
    url = (raw_url or "").strip()
    if not url or len(url) > 2048:
        raise ValidationError("Strømme-URL må være mellom 1 og 2048 tegn.")

    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme not in {"http", "https"}:
        raise ValidationError("Kun http:// og https:// er tillatt for radiostrømmer.")
    if parsed.username or parsed.password:
        raise ValidationError("URL kan ikke inneholde brukernavn eller passord.")
    if not parsed.hostname:
        raise ValidationError("URL mangler gyldig vertsnavn.")

    try:
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
    except ValueError as exc:
        raise ValidationError("Ugyldig portnummer i URL.") from exc

    assert_public_hostname(parsed.hostname, port)
    return url


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Sikrer at eventuelle HTTP-redirects også valideres mot SSRF-reglene."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        abs_url = urllib.parse.urljoin(req.full_url, newurl)
        validate_public_stream_url(abs_url)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def safe_fetch_bytes(
    url: str,
    timeout: float = 5.0,
    max_bytes: int = 262_144,
    allow_truncate: bool = False,
) -> tuple[bytes, str]:
    """Laster ned begrensede data fra en offentlig URL med SSRF-sikker redirect-sjekk."""
    validated = validate_public_stream_url(url)
    opener = urllib.request.build_opener(_SafeRedirectHandler())
    req = urllib.request.Request(
        validated,
        headers={
            "User-Agent": "Midio/2.0 (+SelfHosted HiFi)",
            "Accept": "application/json, application/rss+xml, application/xml, text/xml, image/*;q=0.8, */*;q=0.5",
        },
    )
    try:
        with opener.open(req, timeout=timeout) as resp:
            content_type = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            data = resp.read(max_bytes + 1)
            if len(data) > max_bytes:
                if allow_truncate:
                    return data[:max_bytes], content_type
                raise ValidationError("Ekstern ressurs overskrider tillatt størrelsesgrense.")
            return data, content_type
    except urllib.error.URLError as exc:
        raise ValidationError("Kunne ikke hente data fra ekstern tjeneste.") from exc


def resolve_contained_path(base_dir: Path, filename: str) -> Path:
    """Sikrer at filstien ligger strengt innenfor base_dir (forhindrer Path Traversal)."""
    if not filename or "/" in filename or "\\" in filename or ".." in filename:
        raise ValidationError("Ugyldig filnavn.")
    base_resolved = base_dir.resolve()
    candidate = (base_resolved / filename).resolve()
    if base_resolved not in candidate.parents:
        raise ValidationError("Tilgang utenfor tillatt katalog ble avvist.")
    return candidate


ALLOWED_HOME_MODULES: tuple[str, ...] = (
    "now_playing",
    "continue_media",
    "favorites",
    "sources",
    "vu_meter",
    "mood_lights",
    "podcasts",
    "family_hub",
    "intercom",
)
ALLOWED_HOME_SPANS: frozenset[str] = frozenset({"full", "half"})
ALLOWED_DOCK_TABS: tuple[str, ...] = (
    "listen",
    "radio",
    "podcasts",
    "audiobooks",
    "library",
    "tv",
)

DEFAULT_UI_LAYOUT: dict[str, Any] = {
    "version": 1,
    "modules": [
        {"id": "now_playing", "enabled": False, "span": "full"},
        {"id": "continue_media", "enabled": True, "span": "full"},
        {"id": "favorites", "enabled": True, "span": "full"},
        {"id": "sources", "enabled": True, "span": "full"},
        {"id": "vu_meter", "enabled": False, "span": "full"},
        {"id": "mood_lights", "enabled": False, "span": "half"},
        {"id": "podcasts", "enabled": True, "span": "full"},
        {"id": "family_hub", "enabled": False, "span": "half"},
        {"id": "intercom", "enabled": False, "span": "half"},
    ],
    "dock_tabs": ["listen", "radio", "podcasts", "audiobooks", "library", "tv"],
    "auto_hide_disconnected_sources": True,
}

_DEFAULT_MODULE_MAP: dict[str, dict[str, Any]] = {
    m["id"]: m for m in DEFAULT_UI_LAYOUT["modules"]
}


def get_default_ui_layout() -> dict[str, Any]:
    """Returnerer en dyp kopi av standard oppsett for startside og bunnmeny."""
    return deepcopy(DEFAULT_UI_LAYOUT)


def validate_ui_layout_config(raw: Any, *, strict: bool = True) -> dict[str, Any]:
    """Validerer og normaliserer oppsett for startside-moduler, bunnmeny og kildefilter."""
    if not isinstance(raw, dict):
        if strict:
            raise ValidationError("Ugyldig oppsettformat for startside.")
        return get_default_ui_layout()

    allowed_mod_set = set(ALLOWED_HOME_MODULES)
    allowed_tab_set = set(ALLOWED_DOCK_TABS)

    raw_modules = raw.get("modules")
    normalized_modules: list[dict[str, Any]] = []
    seen_modules: set[str] = set()

    if raw_modules is not None:
        if not isinstance(raw_modules, list) or len(raw_modules) > 32:
            if strict:
                raise ValidationError("Ugyldig modulliste for startside.")
            raw_modules = []
        for entry in raw_modules:
            if not isinstance(entry, dict):
                if strict:
                    raise ValidationError("Hver modul må være et objekt.")
                continue
            mod_id = str(entry.get("id") or "").strip()
            if mod_id not in allowed_mod_set:
                if strict:
                    raise ValidationError(f"Ukjent modul-ID: {mod_id[:40]}")
                continue
            if mod_id in seen_modules:
                continue
            raw_enabled = entry.get("enabled", _DEFAULT_MODULE_MAP[mod_id]["enabled"])
            if strict and not isinstance(raw_enabled, bool):
                raise ValidationError(f"Ugyldig av/på-verdi for modul {mod_id}.")
            raw_span = str(entry.get("span") or _DEFAULT_MODULE_MAP[mod_id]["span"]).strip().lower()
            if raw_span not in ALLOWED_HOME_SPANS:
                if strict:
                    raise ValidationError(f"Ugyldig breddevalg for modul {mod_id}.")
                raw_span = _DEFAULT_MODULE_MAP[mod_id]["span"]
            seen_modules.add(mod_id)
            normalized_modules.append({
                "id": mod_id,
                "enabled": bool(raw_enabled),
                "span": raw_span,
            })

    for mod_id in ALLOWED_HOME_MODULES:
        if mod_id not in seen_modules:
            normalized_modules.append(deepcopy(_DEFAULT_MODULE_MAP[mod_id]))

    # Sikre at minst én modul er aktiv på startsiden i strict-modus
    if not any(m["enabled"] for m in normalized_modules):
        normalized_modules[0]["enabled"] = True

    raw_tabs = raw.get("dock_tabs")
    normalized_tabs: list[str] = ["listen"]
    if raw_tabs is None:
        normalized_tabs = list(DEFAULT_UI_LAYOUT["dock_tabs"])
    else:
        if not isinstance(raw_tabs, list) or len(raw_tabs) > 16:
            if strict:
                raise ValidationError("Ugyldig faneliste for bunnmeny.")
            normalized_tabs = list(DEFAULT_UI_LAYOUT["dock_tabs"])
        else:
            for tab in raw_tabs:
                if not isinstance(tab, str):
                    if strict:
                        raise ValidationError("Hvert fanenavn må være en tekststreng.")
                    continue
                tab_id = tab.strip()
                if tab_id not in allowed_tab_set:
                    if strict:
                        raise ValidationError(f"Ukjent fane-ID: {tab_id[:40]}")
                    continue
                if tab_id not in normalized_tabs:
                    normalized_tabs.append(tab_id)

    raw_auto_hide = raw.get("auto_hide_disconnected_sources", True)
    if strict and not isinstance(raw_auto_hide, bool):
        raise ValidationError("Ugyldig verdi for automatisk skjuling av frakoblede kilder.")

    return {
        "version": 1,
        "modules": normalized_modules,
        "dock_tabs": normalized_tabs,
        "auto_hide_disconnected_sources": bool(raw_auto_hide),
    }

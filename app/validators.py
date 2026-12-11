"""Streng input-validering, SSRF-vern og sti-validering (Zero Trust)."""

from __future__ import annotations

import ipaddress
import re
import socket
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
    if not url or len(url) > 1024:
        raise ValidationError("Strømme-URL må være mellom 1 og 1024 tegn.")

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

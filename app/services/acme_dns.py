"""
Innebygd ACME v2 (RFC 8555) DNS-01 TLS-sertifikatklient for Midio.
Støtter Let's Encrypt (Produksjon & Staging) uten åpne brannmurporter (fungerer bak NAT på 192.168.x.x),
med direkte DNS-API-støtte for Domeneshop.no, Cloudflare, Hetzner, DigitalOcean, Porkbun, deSEC og DuckDNS.
"""

from __future__ import annotations

import base64
import datetime as dt
import fcntl
import hashlib
import hmac
import json
import logging
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from cryptography import x509
from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.x509.oid import ExtensionOID, NameOID

from app.validators import ValidationError

logger = logging.getLogger("midio.acme")

LETSENCRYPT_PROD_DIR = "https://acme-v02.api.letsencrypt.org/directory"
LETSENCRYPT_STAGING_DIR = "https://acme-staging-v02.api.letsencrypt.org/directory"

_DOMAIN_LABEL_RE = re.compile(r"^(\*\.)?([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")
_EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]+\.[a-zA-Z]{2,24}$")

DNS_PROVIDERS: list[dict[str, Any]] = [
    {
        "id": "domeneshop",
        "name": "Domeneshop.no",
        "fields": ["api_token", "api_secret"],
        "token_label_nb": "Domeneshop API-token",
        "token_label_en": "Domeneshop API Token",
        "secret_label_nb": "Domeneshop API-hemlighet (Secret)",
        "secret_label_en": "Domeneshop API Secret",
        "help_nb": "Opprett API-nøkkel på domeneshop.no → Min konto → API-tilgang.",
        "help_en": "Create an API key at domeneshop.no → My Account → API Access.",
    },
    {
        "id": "cloudflare",
        "name": "Cloudflare DNS",
        "fields": ["api_token"],
        "token_label_nb": "Cloudflare API Token (Zone:DNS:Edit)",
        "token_label_en": "Cloudflare API Token (Zone:DNS:Edit)",
        "secret_label_nb": "",
        "secret_label_en": "",
        "help_nb": "Opprett et Scoped API Token med rettigheten Zone → DNS → Edit.",
        "help_en": "Create a Scoped API Token with Zone → DNS → Edit permission.",
    },
    {
        "id": "hetzner",
        "name": "Hetzner DNS",
        "fields": ["api_token"],
        "token_label_nb": "Hetzner DNS API-token",
        "token_label_en": "Hetzner DNS API Token",
        "secret_label_nb": "",
        "secret_label_en": "",
        "help_nb": "Fra dns.hetzner.com → API Tokens.",
        "help_en": "From dns.hetzner.com → API Tokens.",
    },
    {
        "id": "digitalocean",
        "name": "DigitalOcean DNS",
        "fields": ["api_token"],
        "token_label_nb": "DigitalOcean Personal Access Token",
        "token_label_en": "DigitalOcean Personal Access Token",
        "secret_label_nb": "",
        "secret_label_en": "",
        "help_nb": "Personal Access Token med skrive-tilgang til Networking/Domains.",
        "help_en": "Personal Access Token with write access to Networking/Domains.",
    },
    {
        "id": "porkbun",
        "name": "Porkbun DNS",
        "fields": ["api_token", "api_secret"],
        "token_label_nb": "Porkbun API Key (pk1_...)",
        "token_label_en": "Porkbun API Key (pk1_...)",
        "secret_label_nb": "Porkbun Secret Key (sk1_...)",
        "secret_label_en": "Porkbun Secret Key (sk1_...)",
        "help_nb": "Husk å skru på «API Access» for domenet inne i Porkbun-panelet.",
        "help_en": "Make sure 'API Access' is enabled on the domain in your Porkbun dashboard.",
    },
    {
        "id": "desec",
        "name": "deSEC.io",
        "fields": ["api_token"],
        "token_label_nb": "deSEC Token",
        "token_label_en": "deSEC Token",
        "secret_label_nb": "",
        "secret_label_en": "",
        "help_nb": "API-token fra desec.io → Token Management.",
        "help_en": "API token from desec.io → Token Management.",
    },
    {
        "id": "duckdns",
        "name": "DuckDNS.org",
        "fields": ["api_token"],
        "token_label_nb": "DuckDNS Token (UUID)",
        "token_label_en": "DuckDNS Token (UUID)",
        "secret_label_nb": "",
        "secret_label_en": "",
        "help_nb": "Bruk ditt <navn>.duckdns.org-domene og DuckDNS-token.",
        "help_en": "Use your <name>.duckdns.org domain and DuckDNS token.",
    },
]

PROVIDER_MAP: dict[str, dict[str, Any]] = {p["id"]: p for p in DNS_PROVIDERS}


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _derive_fernet(secret_key: str) -> Fernet:
    raw = hmac.new(secret_key.encode("utf-8"), b"midio-acme-dns-credentials-v1", hashlib.sha256).digest()
    return Fernet(base64.urlsafe_b64encode(raw))


def encrypt_credentials(secret_key: str, creds: dict[str, str]) -> str:
    f = _derive_fernet(secret_key)
    payload = json.dumps({
        "api_token": (creds.get("api_token") or "").strip(),
        "api_secret": (creds.get("api_secret") or "").strip(),
    }).encode("utf-8")
    return f.encrypt(payload).decode("ascii")


def decrypt_credentials(secret_key: str, token_str: str) -> dict[str, str]:
    if not token_str:
        return {"api_token": "", "api_secret": ""}
    try:
        f = _derive_fernet(secret_key)
        raw = f.decrypt(token_str.encode("ascii"))
        parsed = json.loads(raw.decode("utf-8"))
        if isinstance(parsed, dict):
            return {
                "api_token": str(parsed.get("api_token") or "").strip(),
                "api_secret": str(parsed.get("api_secret") or "").strip(),
            }
    except (InvalidToken, ValueError, TypeError):
        pass
    return {"api_token": "", "api_secret": ""}


def mask_secret_preview(val: str) -> str:
    s = (val or "").strip()
    if not s:
        return ""
    if len(s) <= 6:
        return "••••••"
    return f"{s[:4]}••••{s[-2:]}"


def parse_and_validate_domains(raw_domains: str | list[str]) -> list[str]:
    if isinstance(raw_domains, list):
        parts = [str(x).strip().lower() for x in raw_domains]
    else:
        parts = [p.strip().lower() for p in re.split(r"[,;\s]+", str(raw_domains or "")) if p.strip()]

    cleaned: list[str] = []
    seen: set[str] = set()
    for dom in parts:
        d = dom.rstrip(".")
        if not d:
            continue
        if d.endswith(".local") or d.endswith(".lan"):
            raise ValidationError(f"Offentlige Let's Encrypt-sertifikater kan ikke utstedes for '{d}' (.local). Bruk et ekte domene (f.eks. midio.dittdomene.no).")
        if len(d) > 253 or not _DOMAIN_LABEL_RE.match(d):
            raise ValidationError(f"Ugyldig domenenavn: '{d}'.")
        if d not in seen:
            seen.add(d)
            cleaned.append(d)

    if not cleaned:
        raise ValidationError("Oppgi minst ett gyldig domenenavn (f.eks. midio.dittdomene.no).")
    if len(cleaned) > 5:
        raise ValidationError("Maks 5 domenenavn (SAN) per sertifikat.")
    return cleaned


def validate_acme_email(email: str) -> str:
    cleaned = (email or "").strip()[:160]
    if not cleaned:
        return ""
    if not _EMAIL_RE.match(cleaned):
        raise ValidationError("Ugyldig e-postadresse for Let's Encrypt-varsler.")
    return cleaned


# ==============================================================================
# DNS-01 Leverandør-drivere (Domeneshop.no, Cloudflare, Hetzner, DO, Porkbun, deSEC, DuckDNS)
# ==============================================================================

def _http_json(
    url: str,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    body: dict[str, Any] | list[Any] | None = None,
    timeout: float = 12.0,
) -> tuple[int, Any, dict[str, str]]:
    hdrs = {"User-Agent": "Midio-ACME/2.0", "Accept": "application/json"}
    if headers:
        hdrs.update(headers)
    data_bytes = None
    if body is not None:
        data_bytes = json.dumps(body).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")

    req = urllib.request.Request(url, data=data_bytes, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(1_048_576).decode("utf-8", errors="replace").strip()
            resp_headers = {k.lower(): v for k, v in resp.headers.items()}
            parsed = json.loads(raw) if raw else {}
            return resp.status, parsed, resp_headers
    except urllib.error.HTTPError as exc:
        err_body = ""
        try:
            err_body = exc.read(65_536).decode("utf-8", errors="replace").strip()
        except Exception:
            pass
        raise ValidationError(f"DNS-API svarte med HTTP {exc.code}: {err_body[:220] or exc.reason}") from exc
    except urllib.error.URLError as exc:
        raise ValidationError(f"Kunne ikke kontakte DNS-API: {exc.reason}") from exc


def _acme_fqdn_for_domain(domain: str) -> str:
    base = domain[2:] if domain.startswith("*.") else domain
    return f"_acme-challenge.{base.rstrip('.')}"


def _relative_host(fqdn: str, zone_name: str) -> str:
    fq = fqdn.rstrip(".").lower()
    zn = zone_name.rstrip(".").lower()
    if fq == zn:
        return "@"
    suffix = f".{zn}"
    if fq.endswith(suffix):
        return fq[: -len(suffix)]
    return fq


class BaseDnsDriver:
    def __init__(self, api_token: str, api_secret: str = "") -> None:
        self.api_token = api_token.strip()
        self.api_secret = api_secret.strip()

    def test_zone_access(self, domains: list[str]) -> str:
        raise NotImplementedError

    def create_txt(self, domain: str, txt_value: str) -> dict[str, Any]:
        raise NotImplementedError

    def delete_txt(self, handle: dict[str, Any]) -> None:
        raise NotImplementedError


class DomeneshopDnsDriver(BaseDnsDriver):
    """Offisiell Domeneshop.no REST API v0 driver (https://api.domeneshop.no/v0)."""

    API_BASE = "https://api.domeneshop.no/v0"

    def _auth_header(self) -> dict[str, str]:
        if not self.api_token or not self.api_secret:
            raise ValidationError("Domeneshop krever både API-token og API-hemlighet (Secret).")
        b64 = base64.b64encode(f"{self.api_token}:{self.api_secret}".encode("utf-8")).decode("ascii")
        return {"Authorization": f"Basic {b64}"}

    def _list_domains(self) -> list[dict[str, Any]]:
        _, data, _ = _http_json(f"{self.API_BASE}/domains", headers=self._auth_header())
        if not isinstance(data, list):
            raise ValidationError("Uventet svar fra Domeneshop /v0/domains.")
        return data

    def _find_zone(self, target_domain: str, all_domains: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        base = (target_domain[2:] if target_domain.startswith("*.") else target_domain).rstrip(".").lower()
        doms = all_domains if all_domains is not None else self._list_domains()
        best: dict[str, Any] | None = None
        for item in doms:
            if not isinstance(item, dict):
                continue
            zname = str(item.get("domain") or "").rstrip(".").lower()
            if not zname:
                continue
            if base == zname or base.endswith(f".{zname}"):
                if best is None or len(zname) > len(str(best.get("domain") or "")):
                    best = item
        if not best:
            raise ValidationError(f"Fant ikke hoveddomenet for '{target_domain}' på Domeneshop-kontoen din.")
        return best

    def test_zone_access(self, domains: list[str]) -> str:
        all_doms = self._list_domains()
        matched_zones: list[str] = []
        for d in domains:
            z = self._find_zone(d, all_doms)
            zname = str(z.get("domain") or "")
            if zname not in matched_zones:
                matched_zones.append(zname)
        return f"Domeneshop API OK – fant sone: {', '.join(matched_zones)}"

    def create_txt(self, domain: str, txt_value: str) -> dict[str, Any]:
        zone = self._find_zone(domain)
        domain_id = int(zone["id"])
        zone_name = str(zone["domain"])
        fqdn = _acme_fqdn_for_domain(domain)
        host = _relative_host(fqdn, zone_name)

        payload = {
            "host": host,
            "type": "TXT",
            "data": txt_value,
            "ttl": 300,
        }
        _, resp_data, resp_headers = _http_json(
            f"{self.API_BASE}/domains/{domain_id}/dns",
            method="POST",
            headers=self._auth_header(),
            body=payload,
        )
        record_id = 0
        if isinstance(resp_data, dict) and resp_data.get("id"):
            record_id = int(resp_data["id"])
        elif "location" in resp_headers:
            m = re.search(r"/dns/(\d+)\b", resp_headers["location"])
            if m:
                record_id = int(m.group(1))

        return {
            "domain_id": domain_id,
            "record_id": record_id,
            "host": host,
            "data": txt_value,
        }

    def delete_txt(self, handle: dict[str, Any]) -> None:
        domain_id = int(handle.get("domain_id") or 0)
        record_id = int(handle.get("record_id") or 0)
        host = str(handle.get("host") or "")
        txt_val = str(handle.get("data") or "")
        if not domain_id:
            return

        ids_to_delete: list[int] = [record_id] if record_id > 0 else []
        if not ids_to_delete and host:
            q = urllib.parse.urlencode({"host": host, "type": "TXT"})
            _, records, _ = _http_json(
                f"{self.API_BASE}/domains/{domain_id}/dns?{q}",
                headers=self._auth_header(),
            )
            if isinstance(records, list):
                for rec in records:
                    if isinstance(rec, dict) and str(rec.get("type") or "").upper() == "TXT":
                        if not txt_val or str(rec.get("data") or "").strip('"') == txt_val:
                            if rec.get("id"):
                                ids_to_delete.append(int(rec["id"]))

        for rid in ids_to_delete:
            try:
                _http_json(
                    f"{self.API_BASE}/domains/{domain_id}/dns/{rid}",
                    method="DELETE",
                    headers=self._auth_header(),
                )
            except Exception as exc:
                logger.warning("Kunne ikke fjerne midlertidig Domeneshop TXT-post %s: %s", rid, exc)


class CloudflareDnsDriver(BaseDnsDriver):
    API_BASE = "https://api.cloudflare.com/client/v4"

    def _headers(self) -> dict[str, str]:
        if not self.api_token:
            raise ValidationError("Cloudflare API Token mangler.")
        return {"Authorization": f"Bearer {self.api_token}"}

    def _find_zone_id(self, target_domain: str) -> tuple[str, str]:
        base = (target_domain[2:] if target_domain.startswith("*.") else target_domain).rstrip(".").lower()
        _, data, _ = _http_json(f"{self.API_BASE}/zones?per_page=50&status=active", headers=self._headers())
        zones = data.get("result", []) if isinstance(data, dict) else []
        best: tuple[str, str] | None = None
        for z in zones:
            if not isinstance(z, dict):
                continue
            zname = str(z.get("name") or "").lower()
            zid = str(z.get("id") or "")
            if zname and zid and (base == zname or base.endswith(f".{zname}")):
                if best is None or len(zname) > len(best[1]):
                    best = (zid, zname)
        if not best:
            raise ValidationError(f"Fant ikke aktiv Cloudflare-sone for '{target_domain}'.")
        return best

    def test_zone_access(self, domains: list[str]) -> str:
        zones = sorted({self._find_zone_id(d)[1] for d in domains})
        return f"Cloudflare API OK – fant sone: {', '.join(zones)}"

    def create_txt(self, domain: str, txt_value: str) -> dict[str, Any]:
        zone_id, _ = self._find_zone_id(domain)
        fqdn = _acme_fqdn_for_domain(domain)
        _, data, _ = _http_json(
            f"{self.API_BASE}/zones/{zone_id}/dns_records",
            method="POST",
            headers=self._headers(),
            body={"type": "TXT", "name": fqdn, "content": txt_value, "ttl": 120},
        )
        rec_id = str((data.get("result") or {}).get("id") or "") if isinstance(data, dict) else ""
        return {"zone_id": zone_id, "record_id": rec_id}

    def delete_txt(self, handle: dict[str, Any]) -> None:
        zid = handle.get("zone_id")
        rid = handle.get("record_id")
        if zid and rid:
            try:
                _http_json(f"{self.API_BASE}/zones/{zid}/dns_records/{rid}", method="DELETE", headers=self._headers())
            except Exception:
                pass


class HetznerDnsDriver(BaseDnsDriver):
    API_BASE = "https://dns.hetzner.com/api/v1"

    def _headers(self) -> dict[str, str]:
        if not self.api_token:
            raise ValidationError("Hetzner DNS API-token mangler.")
        return {"Auth-API-Token": self.api_token}

    def _find_zone(self, target_domain: str) -> tuple[str, str]:
        base = (target_domain[2:] if target_domain.startswith("*.") else target_domain).rstrip(".").lower()
        _, data, _ = _http_json(f"{self.API_BASE}/zones", headers=self._headers())
        zones = data.get("zones", []) if isinstance(data, dict) else []
        best: tuple[str, str] | None = None
        for z in zones:
            if not isinstance(z, dict):
                continue
            zname = str(z.get("name") or "").lower()
            zid = str(z.get("id") or "")
            if zname and zid and (base == zname or base.endswith(f".{zname}")):
                if best is None or len(zname) > len(best[1]):
                    best = (zid, zname)
        if not best:
            raise ValidationError(f"Fant ikke Hetzner DNS-sone for '{target_domain}'.")
        return best

    def test_zone_access(self, domains: list[str]) -> str:
        zones = sorted({self._find_zone(d)[1] for d in domains})
        return f"Hetzner DNS API OK – fant sone: {', '.join(zones)}"

    def create_txt(self, domain: str, txt_value: str) -> dict[str, Any]:
        zid, zname = self._find_zone(domain)
        host = _relative_host(_acme_fqdn_for_domain(domain), zname)
        _, data, _ = _http_json(
            f"{self.API_BASE}/records",
            method="POST",
            headers=self._headers(),
            body={"zone_id": zid, "type": "TXT", "name": host, "value": f'"{txt_value}"', "ttl": 120},
        )
        rec_id = str((data.get("record") or {}).get("id") or "") if isinstance(data, dict) else ""
        return {"record_id": rec_id}

    def delete_txt(self, handle: dict[str, Any]) -> None:
        rid = handle.get("record_id")
        if rid:
            try:
                _http_json(f"{self.API_BASE}/records/{rid}", method="DELETE", headers=self._headers())
            except Exception:
                pass


class DigitalOceanDnsDriver(BaseDnsDriver):
    API_BASE = "https://api.digitalocean.com/v2"

    def _headers(self) -> dict[str, str]:
        if not self.api_token:
            raise ValidationError("DigitalOcean API-token mangler.")
        return {"Authorization": f"Bearer {self.api_token}"}

    def _find_zone(self, target_domain: str) -> str:
        base = (target_domain[2:] if target_domain.startswith("*.") else target_domain).rstrip(".").lower()
        _, data, _ = _http_json(f"{self.API_BASE}/domains?per_page=100", headers=self._headers())
        doms = data.get("domains", []) if isinstance(data, dict) else []
        best = ""
        for d in doms:
            zname = str((d or {}).get("name") or "").lower()
            if zname and (base == zname or base.endswith(f".{zname}")) and len(zname) > len(best):
                best = zname
        if not best:
            raise ValidationError(f"Fant ikke DigitalOcean-domene for '{target_domain}'.")
        return best

    def test_zone_access(self, domains: list[str]) -> str:
        zones = sorted({self._find_zone(d) for d in domains})
        return f"DigitalOcean DNS OK – fant sone: {', '.join(zones)}"

    def create_txt(self, domain: str, txt_value: str) -> dict[str, Any]:
        zname = self._find_zone(domain)
        host = _relative_host(_acme_fqdn_for_domain(domain), zname)
        _, data, _ = _http_json(
            f"{self.API_BASE}/domains/{zname}/records",
            method="POST",
            headers=self._headers(),
            body={"type": "TXT", "name": host, "data": txt_value, "ttl": 120},
        )
        rid = int((data.get("domain_record") or {}).get("id") or 0) if isinstance(data, dict) else 0
        return {"zone": zname, "record_id": rid}

    def delete_txt(self, handle: dict[str, Any]) -> None:
        zname = handle.get("zone")
        rid = handle.get("record_id")
        if zname and rid:
            try:
                _http_json(f"{self.API_BASE}/domains/{zname}/records/{rid}", method="DELETE", headers=self._headers())
            except Exception:
                pass


class PorkbunDnsDriver(BaseDnsDriver):
    API_BASE = "https://api.porkbun.com/api/json/v3"

    def _creds_body(self) -> dict[str, Any]:
        if not self.api_token or not self.api_secret:
            raise ValidationError("Porkbun krever både API Key og Secret API Key.")
        return {"apikey": self.api_token, "secretapikey": self.api_secret}

    def _find_zone(self, target_domain: str) -> str:
        base = (target_domain[2:] if target_domain.startswith("*.") else target_domain).rstrip(".").lower()
        parts = base.split(".")
        for i in range(len(parts) - 1):
            cand = ".".join(parts[i:])
            try:
                _, data, _ = _http_json(f"{self.API_BASE}/dns/retrieve/{cand}", method="POST", body=self._creds_body())
                if isinstance(data, dict) and str(data.get("status") or "").upper() == "SUCCESS":
                    return cand
            except ValidationError:
                continue
        raise ValidationError(f"Fant ikke Porkbun-domene (eller API Access er ikke skrudd på) for '{target_domain}'.")

    def test_zone_access(self, domains: list[str]) -> str:
        zones = sorted({self._find_zone(d) for d in domains})
        return f"Porkbun API OK – fant sone: {', '.join(zones)}"

    def create_txt(self, domain: str, txt_value: str) -> dict[str, Any]:
        zname = self._find_zone(domain)
        host = _relative_host(_acme_fqdn_for_domain(domain), zname)
        body = {
            **self._creds_body(),
            "name": "" if host == "@" else host,
            "type": "TXT",
            "content": txt_value,
            "ttl": "600",
        }
        _, data, _ = _http_json(f"{self.API_BASE}/dns/create/{zname}", method="POST", body=body)
        rid = str(data.get("id") or "") if isinstance(data, dict) else ""
        return {"zone": zname, "record_id": rid}

    def delete_txt(self, handle: dict[str, Any]) -> None:
        zname = handle.get("zone")
        rid = handle.get("record_id")
        if zname and rid:
            try:
                _http_json(f"{self.API_BASE}/dns/delete/{zname}/{rid}", method="POST", body=self._creds_body())
            except Exception:
                pass


class DesecDnsDriver(BaseDnsDriver):
    API_BASE = "https://desec.io/api/v1"

    def _headers(self) -> dict[str, str]:
        if not self.api_token:
            raise ValidationError("deSEC API-token mangler.")
        return {"Authorization": f"Token {self.api_token}"}

    def _find_zone(self, target_domain: str) -> str:
        base = (target_domain[2:] if target_domain.startswith("*.") else target_domain).rstrip(".").lower()
        _, data, _ = _http_json(f"{self.API_BASE}/domains/", headers=self._headers())
        best = ""
        if isinstance(data, list):
            for d in data:
                zname = str((d or {}).get("name") or "").lower()
                if zname and (base == zname or base.endswith(f".{zname}")) and len(zname) > len(best):
                    best = zname
        if not best:
            raise ValidationError(f"Fant ikke deSEC-domene for '{target_domain}'.")
        return best

    def test_zone_access(self, domains: list[str]) -> str:
        zones = sorted({self._find_zone(d) for d in domains})
        return f"deSEC API OK – fant sone: {', '.join(zones)}"

    def create_txt(self, domain: str, txt_value: str) -> dict[str, Any]:
        zname = self._find_zone(domain)
        sub = _relative_host(_acme_fqdn_for_domain(domain), zname)
        subname = "" if sub == "@" else sub
        existing_records: list[str] = []
        try:
            _, cur, _ = _http_json(f"{self.API_BASE}/domains/{zname}/rrsets/{subname}/TXT/", headers=self._headers())
            if isinstance(cur, dict) and isinstance(cur.get("records"), list):
                existing_records = [str(r) for r in cur["records"]]
        except ValidationError:
            pass

        quoted = f'"{txt_value}"'
        if quoted not in existing_records:
            existing_records.append(quoted)

        _http_json(
            f"{self.API_BASE}/domains/{zname}/rrsets/",
            method="PUT",
            headers=self._headers(),
            body=[{"subname": subname, "type": "TXT", "ttl": 3600, "records": existing_records}],
        )
        return {"zone": zname, "subname": subname}

    def delete_txt(self, handle: dict[str, Any]) -> None:
        zname = handle.get("zone")
        subname = handle.get("subname", "")
        if zname:
            try:
                _http_json(
                    f"{self.API_BASE}/domains/{zname}/rrsets/",
                    method="PUT",
                    headers=self._headers(),
                    body=[{"subname": subname, "type": "TXT", "ttl": 3600, "records": []}],
                )
            except Exception:
                pass


class DuckDnsDriver(BaseDnsDriver):
    def _extract_sub(self, domain: str) -> str:
        base = (domain[2:] if domain.startswith("*.") else domain).rstrip(".").lower()
        if not base.endswith(".duckdns.org"):
            raise ValidationError(f"DuckDNS støtter kun *.duckdns.org-domener (fikk '{domain}').")
        parts = base[: -len(".duckdns.org")].split(".")
        return parts[-1]

    def test_zone_access(self, domains: list[str]) -> str:
        if not self.api_token:
            raise ValidationError("DuckDNS-token mangler.")
        subs = sorted({self._extract_sub(d) for d in domains})
        url = f"https://www.duckdns.org/update?domains={subs[0]}&token={urllib.parse.quote(self.api_token)}&verbose=true"
        req = urllib.request.Request(url, headers={"User-Agent": "Midio-ACME/2.0"})
        with urllib.request.urlopen(req, timeout=10.0) as resp:
            txt = resp.read(256).decode("utf-8", errors="replace").strip()
        if not txt.startswith("OK"):
            raise ValidationError("DuckDNS avviste tokenet eller subdomenet (svarte KO).")
        return f"DuckDNS OK – subdomene: {', '.join(s + '.duckdns.org' for s in subs)}"

    def create_txt(self, domain: str, txt_value: str) -> dict[str, Any]:
        sub = self._extract_sub(domain)
        q = urllib.parse.urlencode({"domains": sub, "token": self.api_token, "txt": txt_value})
        req = urllib.request.Request(f"https://www.duckdns.org/update?{q}", headers={"User-Agent": "Midio-ACME/2.0"})
        with urllib.request.urlopen(req, timeout=10.0) as resp:
            out = resp.read(256).decode("utf-8", errors="replace").strip()
        if not out.startswith("OK"):
            raise ValidationError(f"DuckDNS TXT-oppdatering feilet for {sub}.duckdns.org.")
        return {"sub": sub}

    def delete_txt(self, handle: dict[str, Any]) -> None:
        sub = handle.get("sub")
        if sub:
            try:
                q = urllib.parse.urlencode({"domains": sub, "token": self.api_token, "txt": "", "clear": "true"})
                req = urllib.request.Request(f"https://www.duckdns.org/update?{q}", headers={"User-Agent": "Midio-ACME/2.0"})
                urllib.request.urlopen(req, timeout=8.0).read(128)
            except Exception:
                pass


def build_dns_driver(provider_id: str, api_token: str, api_secret: str = "") -> BaseDnsDriver:
    pid = (provider_id or "").strip().lower()
    drivers: dict[str, type[BaseDnsDriver]] = {
        "domeneshop": DomeneshopDnsDriver,
        "cloudflare": CloudflareDnsDriver,
        "hetzner": HetznerDnsDriver,
        "digitalocean": DigitalOceanDnsDriver,
        "porkbun": PorkbunDnsDriver,
        "desec": DesecDnsDriver,
        "duckdns": DuckDnsDriver,
    }
    cls = drivers.get(pid)
    if not cls:
        raise ValidationError(f"Ukjent DNS-leverandør: '{pid}'.")
    return cls(api_token=api_token, api_secret=api_secret)


# ==============================================================================
# DNS-propageringssjekk over DoH (Cloudflare & Google JSON DNS)
# ==============================================================================

def _check_public_txt_propagated(fqdn: str, expected_txt: str) -> bool:
    endpoints = [
        f"https://cloudflare-dns.com/dns-query?name={urllib.parse.quote(fqdn)}&type=TXT",
        f"https://dns.google/resolve?name={urllib.parse.quote(fqdn)}&type=TXT",
    ]
    for ep in endpoints:
        try:
            req = urllib.request.Request(
                ep,
                headers={"Accept": "application/dns-json", "User-Agent": "Midio-ACME/2.0"},
            )
            with urllib.request.urlopen(req, timeout=4.5) as resp:
                data = json.loads(resp.read(65_536).decode("utf-8", errors="replace"))
            answers = data.get("Answer", []) if isinstance(data, dict) else []
            for ans in answers:
                raw_val = str((ans or {}).get("data") or "").strip().strip('"')
                if expected_txt in raw_val:
                    return True
        except Exception:
            continue
    return False


# ==============================================================================
# RFC 8555 ACME v2 Klient (ECDSA P-256 / ES256)
# ==============================================================================

class AcmeV2Session:
    def __init__(self, tls_dir: Path, staging: bool = False) -> None:
        self.tls_dir = tls_dir
        self.staging = staging
        self.directory_url = LETSENCRYPT_STAGING_DIR if staging else LETSENCRYPT_PROD_DIR
        self.account_file = tls_dir / ("acme_account_staging.json" if staging else "acme_account_prod.json")
        self.directory: dict[str, Any] = {}
        self.nonce: str = ""
        self.account_key: ec.EllipticCurvePrivateKey | None = None
        self.account_kid: str = ""

    def _load_or_create_account_key(self) -> ec.EllipticCurvePrivateKey:
        self.tls_dir.mkdir(parents=True, exist_ok=True)
        if self.account_file.is_file():
            try:
                saved = json.loads(self.account_file.read_text(encoding="utf-8"))
                pem = str(saved.get("key_pem") or "").encode("ascii")
                key = serialization.load_pem_private_key(pem, password=None)
                if isinstance(key, ec.EllipticCurvePrivateKey):
                    self.account_kid = str(saved.get("kid") or "")
                    return key
            except Exception:
                pass

        key = ec.generate_private_key(ec.SECP256R1())
        self._save_account_file(key, "")
        return key

    def _save_account_file(self, key: ec.EllipticCurvePrivateKey, kid: str) -> None:
        pem = key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        ).decode("ascii")
        tmp = self.account_file.with_suffix(".tmp")
        tmp.write_text(json.dumps({"key_pem": pem, "kid": kid}, indent=2), encoding="utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.account_file)

    def _jwk(self) -> dict[str, str]:
        assert self.account_key is not None
        nums = self.account_key.public_key().public_numbers()
        return {
            "crv": "P-256",
            "kty": "EC",
            "x": _b64url(nums.x.to_bytes(32, "big")),
            "y": _b64url(nums.y.to_bytes(32, "big")),
        }

    def thumbprint(self) -> str:
        canonical = json.dumps(self._jwk(), sort_keys=True, separators=(",", ":")).encode("utf-8")
        return _b64url(hashlib.sha256(canonical).digest())

    def _fetch_directory(self) -> None:
        _, data, _ = _http_json(self.directory_url)
        if not isinstance(data, dict) or "newNonce" not in data:
            raise ValidationError("Kunne ikke lese Let's Encrypt ACME-katalog.")
        self.directory = data

    def _get_nonce(self) -> str:
        if self.nonce:
            n, self.nonce = self.nonce, ""
            return n
        req = urllib.request.Request(
            self.directory["newNonce"],
            headers={"User-Agent": "Midio-ACME/2.0"},
            method="HEAD",
        )
        with urllib.request.urlopen(req, timeout=10.0) as resp:
            return str(resp.headers.get("Replay-Nonce") or "")

    def _signed_request(
        self,
        url: str,
        payload: dict[str, Any] | None,
        use_jwk: bool = False,
        accept: str = "application/json",
    ) -> tuple[int, bytes, dict[str, str]]:
        assert self.account_key is not None
        for attempt in range(3):
            protected: dict[str, Any] = {
                "alg": "ES256",
                "nonce": self._get_nonce(),
                "url": url,
            }
            if use_jwk or not self.account_kid:
                protected["jwk"] = self._jwk()
            else:
                protected["kid"] = self.account_kid

            protected_b64 = _b64url(json.dumps(protected, separators=(",", ":")).encode("utf-8"))
            payload_b64 = "" if payload is None else _b64url(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
            signing_input = f"{protected_b64}.{payload_b64}".encode("ascii")

            der_sig = self.account_key.sign(signing_input, ec.ECDSA(hashes.SHA256()))
            r_int, s_int = decode_dss_signature(der_sig)
            raw_sig = r_int.to_bytes(32, "big") + s_int.to_bytes(32, "big")

            jws_body = json.dumps({
                "protected": protected_b64,
                "payload": payload_b64,
                "signature": _b64url(raw_sig),
            }).encode("utf-8")

            req = urllib.request.Request(
                url,
                data=jws_body,
                headers={
                    "Content-Type": "application/jose+json",
                    "Accept": accept,
                    "User-Agent": "Midio-ACME/2.0",
                },
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=15.0) as resp:
                    new_nonce = resp.headers.get("Replay-Nonce")
                    if new_nonce:
                        self.nonce = str(new_nonce)
                    hdrs = {k.lower(): v for k, v in resp.headers.items()}
                    return resp.status, resp.read(1_048_576), hdrs
            except urllib.error.HTTPError as exc:
                new_nonce = exc.headers.get("Replay-Nonce") if exc.headers else None
                if new_nonce:
                    self.nonce = str(new_nonce)
                err_raw = ""
                try:
                    err_raw = exc.read(65_536).decode("utf-8", errors="replace")
                except Exception:
                    pass
                if "badNonce" in err_raw and attempt < 2:
                    continue
                raise ValidationError(f"Let's Encrypt ACME-feil ({exc.code}): {err_raw[:260] or exc.reason}") from exc
        raise ValidationError("Let's Encrypt ACME-forespørsel feilet etter 3 nonce-forsøk.")

    def ensure_account(self, email: str = "") -> None:
        self._fetch_directory()
        self.account_key = self._load_or_create_account_key()
        payload: dict[str, Any] = {"termsOfServiceAgreed": True}
        if email:
            payload["contact"] = [f"mailto:{email}"]

        _, _, hdrs = self._signed_request(self.directory["newAccount"], payload, use_jwk=True)
        loc = hdrs.get("location", "")
        if not loc and not self.account_kid:
            raise ValidationError("Let's Encrypt returnerte ingen konto-URL (Location).")
        if loc:
            self.account_kid = loc
            self._save_account_file(self.account_key, loc)

    def create_order(self, domains: list[str]) -> tuple[str, dict[str, Any]]:
        identifiers = [{"type": "dns", "value": d} for d in domains]
        _, raw, hdrs = self._signed_request(self.directory["newOrder"], {"identifiers": identifiers})
        order = json.loads(raw.decode("utf-8"))
        order_url = hdrs.get("location", "")
        return order_url, order

    def fetch_json(self, url: str) -> dict[str, Any]:
        _, raw, _ = self._signed_request(url, None)
        return json.loads(raw.decode("utf-8"))

    def trigger_challenge(self, challenge_url: str) -> dict[str, Any]:
        _, raw, _ = self._signed_request(challenge_url, {})
        return json.loads(raw.decode("utf-8"))

    def finalize_and_download(self, order_url: str, finalize_url: str, domains: list[str]) -> tuple[bytes, bytes]:
        cert_key = ec.generate_private_key(ec.SECP256R1())
        csr_builder = (
            x509.CertificateSigningRequestBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, domains[0])]))
            .add_extension(
                x509.SubjectAlternativeName([x509.DNSName(d) for d in domains]),
                critical=False,
            )
        )
        csr = csr_builder.sign(cert_key, hashes.SHA256())
        csr_der = csr.public_bytes(serialization.Encoding.DER)

        self._signed_request(finalize_url, {"csr": _b64url(csr_der)})

        cert_url = ""
        for _ in range(25):
            ord_data = self.fetch_json(order_url)
            st = str(ord_data.get("status") or "")
            if st == "valid" and ord_data.get("certificate"):
                cert_url = str(ord_data["certificate"])
                break
            if st == "invalid":
                raise ValidationError(f"Let's Encrypt avviste sertifikatordren: {json.dumps(ord_data)[:240]}")
            time.sleep(2.0)

        if not cert_url:
            raise ValidationError("Tidsavbrudd mens Let's Encrypt utstedte sertifikatet.")

        _, cert_pem, _ = self._signed_request(cert_url, None, accept="application/pem-certificate-chain")
        key_pem = cert_key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.TraditionalOpenSSL,
            encryption_algorithm=serialization.NoEncryption(),
        )
        return cert_pem, key_pem


# ==============================================================================
# Sertifikatinspeksjon, filbasert fremdrift (delt mellom Gunicorn-workers) & utstedelse
# ==============================================================================

def get_certificate_info(tls_dir: Path) -> dict[str, Any]:
    cert_path = tls_dir / "midio.crt"
    if not cert_path.is_file():
        return {
            "exists": False,
            "subject_cn": "Ingen",
            "issuer_cn": "Ingen",
            "san_domains": [],
            "not_after": "",
            "days_remaining": 0,
            "is_self_signed": True,
            "is_staging": False,
        }

    try:
        pem_bytes = cert_path.read_bytes()
        cert = x509.load_pem_x509_certificate(pem_bytes)
        subj_attrs = cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
        iss_attrs = cert.issuer.get_attributes_for_oid(NameOID.COMMON_NAME)
        subject_cn = str(subj_attrs[0].value) if subj_attrs else "midio.local"
        issuer_cn = str(iss_attrs[0].value) if iss_attrs else "Self-Signed"

        san_domains: list[str] = []
        try:
            ext = cert.extensions.get_extension_for_oid(ExtensionOID.SUBJECT_ALTERNATIVE_NAME)
            san_domains = [str(n) for n in ext.value.get_values_for_type(x509.DNSName)]
        except x509.ExtensionNotFound:
            san_domains = [subject_cn]

        not_after = cert.not_valid_after_utc
        now_utc = dt.datetime.now(dt.timezone.utc)
        days_rem = max(0, int((not_after - now_utc).total_seconds() // 86400))
        is_self = cert.issuer == cert.subject
        is_staging = "staging" in issuer_cn.lower() or "pretend" in issuer_cn.lower() or "fake" in issuer_cn.lower()

        return {
            "exists": True,
            "subject_cn": subject_cn,
            "issuer_cn": issuer_cn,
            "san_domains": san_domains,
            "not_after": not_after.strftime("%Y-%m-%d %H:%M UTC"),
            "days_remaining": days_rem,
            "is_self_signed": is_self,
            "is_staging": is_staging,
        }
    except Exception as exc:
        logger.warning("Kunne ikke lese midio.crt: %s", exc)
        return {
            "exists": True,
            "subject_cn": "Ukjent",
            "issuer_cn": "Ukjent",
            "san_domains": [],
            "not_after": "",
            "days_remaining": 0,
            "is_self_signed": True,
            "is_staging": False,
        }


def read_acme_progress(tls_dir: Path) -> dict[str, Any]:
    prog_file = tls_dir / "acme_progress.json"
    if not prog_file.is_file():
        return {"running": False, "stage": "idle", "percent": 0, "message": "", "logs": []}
    try:
        data = json.loads(prog_file.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            # Hvis en gammel lås henger (>5 min uten oppdatering), merk som ikke kjørende
            if data.get("running") and (time.time() - float(data.get("ts") or 0)) > 300:
                data["running"] = False
                data["stage"] = "failed"
                data["message"] = "Tidsavbrudd under sertifikatutstedelse."
            return data
    except Exception:
        pass
    return {"running": False, "stage": "idle", "percent": 0, "message": "", "logs": []}


def _write_acme_progress(tls_dir: Path, running: bool, stage: str, percent: int, message: str, logs: list[str]) -> None:
    tls_dir.mkdir(parents=True, exist_ok=True)
    prog_file = tls_dir / "acme_progress.json"
    tmp = prog_file.with_suffix(".tmp")
    payload = {
        "running": running,
        "stage": stage,
        "percent": max(0, min(100, int(percent))),
        "message": message,
        "logs": logs[-30:],
        "ts": time.time(),
    }
    tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, prog_file)


def run_certificate_issuance_sync(
    tls_dir: Path,
    provider_id: str,
    api_token: str,
    api_secret: str,
    domains: list[str],
    email: str,
    staging: bool,
    on_reload_nginx=None,
) -> None:
    """Kjører komplett ACME DNS-01-utstedelse med filbasert lås og sanntidslogg."""
    tls_dir.mkdir(parents=True, exist_ok=True)
    lock_path = tls_dir / "acme.lock"
    logs: list[str] = []

    def step(running: bool, stage: str, pct: int, msg: str) -> None:
        stamp = dt.datetime.now().strftime("%H:%M:%S")
        logs.append(f"[{stamp}] {msg}")
        _write_acme_progress(tls_dir, running, stage, pct, msg, logs)

    with open(lock_path, "w", encoding="utf-8") as lock_fp:
        try:
            fcntl.flock(lock_fp.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return

        created_handles: list[tuple[BaseDnsDriver, dict[str, Any]]] = []
        try:
            env_label = "Let's Encrypt Staging (Test)" if staging else "Let's Encrypt Produksjon"
            step(True, "verifying_dns", 10, f"Kontrollerer DNS-API ({provider_id}) for {', '.join(domains)}...")
            driver = build_dns_driver(provider_id, api_token, api_secret)
            zone_msg = driver.test_zone_access(domains)
            step(True, "registering_account", 20, f"{zone_msg}. Kobler til {env_label}...")

            acme = AcmeV2Session(tls_dir=tls_dir, staging=staging)
            acme.ensure_account(email=email)
            thumb = acme.thumbprint()

            step(True, "creating_order", 30, f"Oppretter sertifikatordre for {', '.join(domains)}...")
            order_url, order = acme.create_order(domains)
            authz_urls = [str(u) for u in order.get("authorizations", [])]

            pending_challenges: list[tuple[str, str, str, str]] = []
            for authz_url in authz_urls:
                authz = acme.fetch_json(authz_url)
                ident_val = str((authz.get("identifier") or {}).get("value") or "")
                is_wildcard = bool(authz.get("wildcard", False))
                disp_dom = f"*.{ident_val}" if is_wildcard else ident_val
                if str(authz.get("status") or "") == "valid":
                    step(True, "dns_records", 40, f"Domene {disp_dom} er allerede autorisert hos Let's Encrypt.")
                    continue

                dns_chal = None
                for ch in authz.get("challenges", []):
                    if isinstance(ch, dict) and ch.get("type") == "dns-01":
                        dns_chal = ch
                        break
                if not dns_chal:
                    raise ValidationError(f"Let's Encrypt tilbød ikke DNS-01-utfordring for {disp_dom}.")

                token = str(dns_chal["token"])
                chal_url = str(dns_chal["url"])
                key_auth = f"{token}.{thumb}".encode("ascii")
                txt_digest = _b64url(hashlib.sha256(key_auth).digest())

                fqdn = _acme_fqdn_for_domain(disp_dom)
                step(True, "dns_records", 45, f"Oppretter TXT-post {fqdn} via {provider_id} DNS-API...")
                handle = driver.create_txt(disp_dom, txt_digest)
                created_handles.append((driver, handle))
                pending_challenges.append((disp_dom, fqdn, txt_digest, chal_url))

            # Vent på at DNS-endringen propagerer ut til offentlige navnetjenere
            if pending_challenges:
                step(True, "propagating", 58, "Venter på at _acme-challenge TXT-post blir synlig i DNS (10–60 sek)...")
                deadline = time.time() + 75.0
                time.sleep(6.0)
                while time.time() < deadline:
                    if all(_check_public_txt_propagated(fqdn, digest) for _, fqdn, digest, _ in pending_challenges):
                        step(True, "propagating", 72, "DNS TXT-post bekreftet synlig på offentlige DNS-servere!")
                        break
                    time.sleep(5.0)
                else:
                    step(True, "propagating", 70, "Fortsetter til Let's Encrypt-validering etter propageringsvindu...")

                # Ekstra sikkerhetsmargin for sekundære autoritative navnetjenere (f.eks. ns2/ns3.hyp.net)
                time.sleep(4.0)

                for disp_dom, _, _, chal_url in pending_challenges:
                    step(True, "validating", 78, f"Ber Let's Encrypt verifisere DNS-01 for {disp_dom}...")
                    acme.trigger_challenge(chal_url)

                for authz_url in authz_urls:
                    for _ in range(30):
                        st_obj = acme.fetch_json(authz_url)
                        st = str(st_obj.get("status") or "")
                        if st == "valid":
                            break
                        if st == "invalid":
                            raise ValidationError(f"DNS-01 validering feilet hos Let's Encrypt: {json.dumps(st_obj)[:240]}")
                        time.sleep(2.5)
                    else:
                        raise ValidationError("Tidsavbrudd under DNS-01-validering hos Let's Encrypt.")

            step(True, "finalizing", 88, "DNS-01 godkjent! Genererer EC P-256 nøkkel og laster ned sertifikatkjede...")
            cert_pem, key_pem = acme.finalize_and_download(order_url, str(order["finalize"]), domains)

            # Verifiser sertifikatet før atomisk bytte
            loaded_cert = x509.load_pem_x509_certificate(cert_pem)
            _ = loaded_cert.not_valid_after_utc

            crt_tmp = tls_dir / "midio.crt.tmp"
            key_tmp = tls_dir / "midio.key.tmp"
            crt_tmp.write_bytes(cert_pem)
            key_tmp.write_bytes(key_pem)
            # 0644 kreves inne i det isolerte midio_tls Docker-volumet så midio-nginx (uid 101) kan lese nøkkelen skrevet av midio-web (uid 10001)
            os.chmod(crt_tmp, 0o644)
            os.chmod(key_tmp, 0o644)
            os.replace(key_tmp, tls_dir / "midio.key")
            os.replace(crt_tmp, tls_dir / "midio.crt")

            step(True, "reloading", 96, "Laster inn nytt TLS-sertifikat i Nginx uten nedetid...")
            if callable(on_reload_nginx):
                try:
                    on_reload_nginx()
                except Exception as exc:
                    logger.warning("Nginx reload-callback advarsel: %s", exc)

            step(False, "completed", 100, f"Gyldig TLS-sertifikat installert og aktivt for {', '.join(domains)}!")
        except Exception as exc:
            logger.warning("ACME sertifikatutstedelse feilet: %s", exc)
            step(False, "failed", 100, str(exc))
        finally:
            for drv, hnd in reversed(created_handles):
                try:
                    drv.delete_txt(hnd)
                except Exception:
                    pass
            try:
                fcntl.flock(lock_fp.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass


def spawn_certificate_issuance(
    tls_dir: Path,
    provider_id: str,
    api_token: str,
    api_secret: str,
    domains: list[str],
    email: str,
    staging: bool,
    on_reload_nginx=None,
) -> None:
    cur = read_acme_progress(tls_dir)
    if cur.get("running"):
        raise ValidationError("En sertifikatutstedelse pågår allerede. Vent til den er ferdig.")

    _write_acme_progress(
        tls_dir,
        running=True,
        stage="starting",
        percent=4,
        message=f"Starter ACME DNS-01 mot {provider_id}...",
        logs=[f"[{dt.datetime.now().strftime('%H:%M:%S')}] Starter sertifikatbestilling..."],
    )
    t = threading.Thread(
        target=run_certificate_issuance_sync,
        kwargs={
            "tls_dir": tls_dir,
            "provider_id": provider_id,
            "api_token": api_token,
            "api_secret": api_secret,
            "domains": domains,
            "email": email,
            "staging": staging,
            "on_reload_nginx": on_reload_nginx,
        },
        daemon=True,
        name="midio-acme-issue",
    )
    t.start()

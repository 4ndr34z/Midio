"""Selvhostede TV-hvileskjermkort: Yr/MET-værvarsel, iCal (.ics) kalenderstatus og Lokal/USB 1080p Fotokarusell."""

from __future__ import annotations

import base64
import datetime as dt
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
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urlparse
from zoneinfo import ZoneInfo

logger = logging.getLogger("midio.tv_widgets")

# Innebygd hurtigliste med norske byer og kommuner (Namsos som standard) + fullt søk via Kartverket / Yr-stedsnavn
NORWEGIAN_LOCATIONS: tuple[dict[str, Any], ...] = (
    {"id": "namsos", "name": "Namsos", "lat": 64.4656, "lon": 11.4978},
    {"id": "steinkjer", "name": "Steinkjer", "lat": 64.0149, "lon": 11.4954},
    {"id": "levanger", "name": "Levanger", "lat": 63.7464, "lon": 11.2999},
    {"id": "stjordal", "name": "Stjørdal", "lat": 63.4689, "lon": 10.9262},
    {"id": "rorvik", "name": "Rørvik", "lat": 64.8621, "lon": 11.2373},
    {"id": "overhalla", "name": "Overhalla", "lat": 64.4936, "lon": 11.9483},
    {"id": "grong", "name": "Grong", "lat": 64.4654, "lon": 12.3149},
    {"id": "bronnoysund", "name": "Brønnøysund", "lat": 65.4749, "lon": 12.2124},
    {"id": "mo_i_rana", "name": "Mo i Rana", "lat": 66.3128, "lon": 14.1428},
    {"id": "trondheim", "name": "Trondheim", "lat": 63.4305, "lon": 10.3951},
    {"id": "oslo", "name": "Oslo", "lat": 59.9139, "lon": 10.7522},
    {"id": "bergen", "name": "Bergen", "lat": 60.3913, "lon": 5.3221},
    {"id": "stavanger", "name": "Stavanger", "lat": 58.9700, "lon": 5.7331},
    {"id": "kristiansand", "name": "Kristiansand", "lat": 58.1599, "lon": 8.0182},
    {"id": "tromso", "name": "Tromsø", "lat": 69.6492, "lon": 18.9553},
    {"id": "drammen", "name": "Drammen", "lat": 59.7440, "lon": 10.2045},
    {"id": "fredrikstad", "name": "Fredrikstad", "lat": 59.2181, "lon": 10.9298},
    {"id": "sandnes", "name": "Sandnes", "lat": 58.8524, "lon": 5.7352},
    {"id": "asker", "name": "Asker", "lat": 59.8333, "lon": 10.4352},
    {"id": "baerum", "name": "Bærum (Sandvika)", "lat": 59.8908, "lon": 10.5277},
    {"id": "lillestrom", "name": "Lillestrøm", "lat": 59.9559, "lon": 11.0492},
    {"id": "sarpsborg", "name": "Sarpsborg", "lat": 59.2839, "lon": 11.1096},
    {"id": "skien", "name": "Skien", "lat": 59.2096, "lon": 9.6090},
    {"id": "porsgrunn", "name": "Porsgrunn", "lat": 59.1405, "lon": 9.6561},
    {"id": "alesund", "name": "Ålesund", "lat": 62.4722, "lon": 6.1495},
    {"id": "sandefjord", "name": "Sandefjord", "lat": 59.1312, "lon": 10.2167},
    {"id": "tonsberg", "name": "Tønsberg", "lat": 59.2675, "lon": 10.4076},
    {"id": "moss", "name": "Moss", "lat": 59.4340, "lon": 10.6577},
    {"id": "haugesund", "name": "Haugesund", "lat": 59.4138, "lon": 5.2680},
    {"id": "arendal", "name": "Arendal", "lat": 58.4615, "lon": 8.7725},
    {"id": "bodo", "name": "Bodø", "lat": 67.2804, "lon": 14.4049},
    {"id": "hamar", "name": "Hamar", "lat": 60.7945, "lon": 11.0680},
    {"id": "lillehammer", "name": "Lillehammer", "lat": 61.1153, "lon": 10.4662},
    {"id": "gjovik", "name": "Gjøvik", "lat": 60.7957, "lon": 10.6916},
    {"id": "halden", "name": "Halden", "lat": 59.1248, "lon": 11.3875},
    {"id": "larvik", "name": "Larvik", "lat": 59.0533, "lon": 10.0352},
    {"id": "kongsberg", "name": "Kongsberg", "lat": 59.6689, "lon": 9.6502},
    {"id": "molde", "name": "Molde", "lat": 62.7375, "lon": 7.1591},
    {"id": "kristiansund", "name": "Kristiansund", "lat": 63.1104, "lon": 7.7279},
    {"id": "harstad", "name": "Harstad", "lat": 68.7983, "lon": 16.5416},
    {"id": "narvik", "name": "Narvik", "lat": 68.4385, "lon": 17.4273},
    {"id": "alta", "name": "Alta", "lat": 69.9689, "lon": 23.2716},
    {"id": "hammerfest", "name": "Hammerfest", "lat": 70.6634, "lon": 23.6821},
    {"id": "kirkenes", "name": "Kirkenes", "lat": 69.7271, "lon": 30.0458},
    {"id": "longyearbyen", "name": "Longyearbyen", "lat": 78.2232, "lon": 15.6267},
)

_LOCATION_BY_ID: dict[str, dict[str, Any]] = {loc["id"]: loc for loc in NORWEGIAN_LOCATIONS}
_LOCATION_BY_NAME: dict[str, dict[str, Any]] = {loc["name"].lower(): loc for loc in NORWEGIAN_LOCATIONS}
_MAX_UPLOADED_PHOTOS = 100
_PHOTO_EXTS = {".jpg", ".jpeg", ".png", ".webp"}
_SAFE_PHOTO_NAME_RE = re.compile(r"^[a-zA-Z0-9_.-]{3,90}\.jpg$")

_YR_SYMBOL_LABELS_NO: dict[str, tuple[str, str]] = {
    "clearsky": ("Klarvær", "sun"),
    "fair": ("Lettskyet", "partly"),
    "partlycloudy": ("Delvis skyet", "partly"),
    "cloudy": ("Skyet", "cloud"),
    "fog": ("Tåke", "cloud"),
    "lightrain": ("Lett regn", "rain"),
    "rain": ("Regn", "rain"),
    "heavyrain": ("Kraftig regn", "rain"),
    "rainshowers": ("Regnbyger", "rain"),
    "lightrainshowers": ("Lette regnbyger", "rain"),
    "heavyrainshowers": ("Kraftige regnbyger", "rain"),
    "sleet": ("Sludd", "snow"),
    "lightsleet": ("Lett sludd", "snow"),
    "heavysleet": ("Kraftig sludd", "snow"),
    "sleetshowers": ("Sluddbyger", "snow"),
    "snow": ("Snø", "snow"),
    "lightsnow": ("Lett snø", "snow"),
    "heavysnow": ("Kraftig snø", "snow"),
    "snowshowers": ("Snøbyger", "snow"),
    "lightsnowshowers": ("Lette snøbyger", "snow"),
    "heavysnowshowers": ("Kraftige snøbyger", "snow"),
    "thunder": ("Torden", "thunder"),
}


def classify_yr_symbol(symbol_code: str) -> tuple[str, str]:
    base = (symbol_code or "").split("_")[0].strip().lower()
    if "thunder" in base:
        return ("Regn og torden", "thunder")
    return _YR_SYMBOL_LABELS_NO.get(base, ("Værvarsel", "partly"))


def render_weather_icon_svg(kind: str, x: int, y: int, size: int = 38) -> str:
    """Tegner rent vektorisert værikon kun med <g>, <circle>, <path>, <line> (100 % kompatibelt med librsvg & MDM)."""
    s = size / 40.0
    if kind == "sun":
        rays = []
        for dx1, dy1, dx2, dy2 in (
            (20, 3, 20, 8), (20, 32, 20, 37), (3, 20, 8, 20), (32, 20, 37, 20),
            (8, 8, 11.5, 11.5), (28.5, 28.5, 32, 32), (32, 8, 28.5, 11.5), (8, 32, 11.5, 28.5),
        ):
            rays.append(f'<line x1="{dx1}" y1="{dy1}" x2="{dx2}" y2="{dy2}" stroke="#fbbf24" stroke-width="2.6" stroke-linecap="round"/>')
        return (
            f'<g transform="translate({x},{y}) scale({s:.3f})">'
            f'<circle cx="20" cy="20" r="8" fill="#fbbf24"/>'
            f'{"".join(rays)}'
            f"</g>"
        )
    if kind == "partly":
        return (
            f'<g transform="translate({x},{y}) scale({s:.3f})">'
            '<circle cx="14" cy="14" r="6.5" fill="#fbbf24"/>'
            '<path d="M13 30 H29 A6.5 6.5 0 0 0 29 17 A8.5 8.5 0 0 0 13.5 15.5 A5.8 5.8 0 0 0 13 30 Z" fill="#cbd5e1"/>'
            "</g>"
        )
    if kind == "rain":
        return (
            f'<g transform="translate({x},{y}) scale({s:.3f})">'
            '<path d="M11 24 H29 A6 6 0 0 0 29 12 A8.5 8.5 0 0 0 13 10.5 A5.5 5.5 0 0 0 11 24 Z" fill="#94a3b8"/>'
            '<line x1="15" y1="28" x2="13" y2="35" stroke="#38bdf8" stroke-width="2.4" stroke-linecap="round"/>'
            '<line x1="21" y1="28" x2="19" y2="35" stroke="#38bdf8" stroke-width="2.4" stroke-linecap="round"/>'
            '<line x1="27" y1="28" x2="25" y2="35" stroke="#38bdf8" stroke-width="2.4" stroke-linecap="round"/>'
            "</g>"
        )
    if kind == "snow":
        return (
            f'<g transform="translate({x},{y}) scale({s:.3f})">'
            '<path d="M11 24 H29 A6 6 0 0 0 29 12 A8.5 8.5 0 0 0 13 10.5 A5.5 5.5 0 0 0 11 24 Z" fill="#cbd5e1"/>'
            '<circle cx="14" cy="31" r="2.2" fill="#e0f2fe"/>'
            '<circle cx="21" cy="33" r="2.2" fill="#e0f2fe"/>'
            '<circle cx="27" cy="30.5" r="2.2" fill="#e0f2fe"/>'
            "</g>"
        )
    if kind == "thunder":
        return (
            f'<g transform="translate({x},{y}) scale({s:.3f})">'
            '<path d="M11 23 H29 A6 6 0 0 0 29 11 A8.5 8.5 0 0 0 13 9.5 A5.5 5.5 0 0 0 11 23 Z" fill="#64748b"/>'
            '<path d="M21 24 L16 31 H21 L18 38 L26 29 H21 Z" fill="#fbbf24"/>'
            "</g>"
        )
    return (
        f'<g transform="translate({x},{y}) scale({s:.3f})">'
        '<path d="M11 27 H29 A6.5 6.5 0 0 0 29 14 A8.8 8.8 0 0 0 13 12.5 A5.8 5.8 0 0 0 11 27 Z" fill="#94a3b8"/>'
        "</g>"
    )


def normalize_ical_url(raw_url: str) -> str:
    """Normaliserer Apple/iCloud/Google webcal:// og webcals:// til https://."""
    u = (raw_url or "").strip()
    if u.lower().startswith("webcal://"):
        u = "https://" + u[9:]
    elif u.lower().startswith("webcals://"):
        u = "https://" + u[10:]
    return u


def _assert_public_https_host(url: str) -> str:
    """Streng SSRF-validering for eksterne kalender- og vær-kall (kun https:// / webcal:// mot offentlige IP-er)."""
    cleaned = normalize_ical_url(url)
    if not cleaned or len(cleaned) > 1024:
        raise ValueError("Tom eller for lang URL.")
    parsed = urlparse(cleaned)
    if parsed.scheme != "https" or not parsed.hostname:
        raise ValueError("Kun https:// eller webcal://-adresser er tillatt.")
    host = parsed.hostname.strip().lower().rstrip(".")
    if host in {"localhost", "ip6-localhost"} or host.endswith((".local", ".lan", ".internal", ".localhost")):
        raise ValueError("Lokale adresser er ikke tillatt.")
    port = parsed.port or 443
    infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    if not infos:
        raise ValueError("Kunne ikke slå opp vertsnavn.")
    for _fam, _st, _pr, _cn, sockaddr in infos:
        ip = ipaddress.ip_address(sockaddr[0])
        if (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_multicast
            or ip.is_reserved
            or ip.is_unspecified
        ):
            raise ValueError("Private eller reserverte IP-adresser er blokkert.")
    return cleaned


class _SafeHttpsRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _assert_public_https_host(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _fetch_https_bytes(url: str, timeout: float = 6.0, max_bytes: int = 524_288) -> bytes:
    safe_url = _assert_public_https_host(url)
    opener = urllib.request.build_opener(_SafeHttpsRedirect())
    req = urllib.request.Request(
        safe_url,
        headers={
            "User-Agent": "MidioHiFiSystem/2.5 (+https://github.com/4ndr34z/Midio)",
            "Accept": "application/json, text/calendar, */*;q=0.8",
        },
    )
    with opener.open(req, timeout=timeout) as resp:
        data = resp.read(max_bytes + 1)
    if len(data) > max_bytes:
        data = data[:max_bytes]
    return data


_ICAL_WDAY_MAP: dict[str, int] = {"MO": 0, "TU": 1, "WE": 2, "TH": 3, "FR": 4, "SA": 5, "SU": 6}
_NO_SHORT_WDAYS: tuple[str, ...] = ("MAN", "TIR", "ONS", "TOR", "FRE", "LØR", "SØN")


def _unescape_ics_text(raw: str) -> str:
    return (
        (raw or "")
        .replace("\\,", ",")
        .replace("\\;", ";")
        .replace("\\n", " ")
        .replace("\\N", " ")
        .replace("\\\\", "\\")
        .strip()
    )


def _parse_ics_datetime(raw_val: str, raw_key: str, local_tz: dt.tzinfo) -> tuple[dt.datetime | None, bool]:
    val = (raw_val or "").strip()
    if not val:
        return None, False
    is_date_only = ("VALUE=DATE" in (raw_key or "").upper() and "DATE-TIME" not in (raw_key or "").upper()) or (
        len(val) == 8 and val.isdigit()
    )
    if is_date_only and len(val) >= 8 and val[:8].isdigit():
        try:
            d = dt.datetime.strptime(val[:8], "%Y%m%d")
            return d.replace(tzinfo=local_tz), True
        except ValueError:
            return None, False

    tz_match = re.search(r"TZID=([^:;]+)", raw_key or "", re.IGNORECASE)
    event_tz: dt.tzinfo = local_tz
    if tz_match:
        tz_name = tz_match.group(1).strip().strip('"')
        try:
            event_tz = ZoneInfo(tz_name)
        except Exception:
            event_tz = local_tz

    try:
        if val.endswith("Z") and len(val) >= 16:
            d = dt.datetime.strptime(val[:15], "%Y%m%dT%H%M%S")
            return d.replace(tzinfo=dt.timezone.utc).astimezone(local_tz), False
        if "T" in val and len(val) >= 15:
            d = dt.datetime.strptime(val[:15], "%Y%m%dT%H%M%S")
            return d.replace(tzinfo=event_tz).astimezone(local_tz), False
    except ValueError:
        return None, False
    return None, False


def _expand_rrule_starts(
    st: dt.datetime,
    rrule_str: str,
    win_start: dt.datetime,
    win_end: dt.datetime,
    local_tz: dt.tzinfo,
) -> list[dt.datetime]:
    """Utvider vanlige RFC-5545 RRULE-hendelser (YEARLY, MONTHLY, WEEKLY, DAILY) innenfor visningsvinduet."""
    parts: dict[str, str] = {}
    for tok in (rrule_str or "").split(";"):
        if "=" in tok:
            rk, rv = tok.split("=", 1)
            parts[rk.strip().upper()] = rv.strip().upper()
    freq = parts.get("FREQ", "")
    if freq not in {"DAILY", "WEEKLY", "MONTHLY", "YEARLY"}:
        return [st]
    try:
        interval = max(1, int(parts.get("INTERVAL", "1")))
    except ValueError:
        interval = 1
    max_count = 0
    if "COUNT" in parts:
        try:
            max_count = max(1, int(parts["COUNT"]))
        except ValueError:
            max_count = 0
    until_dt: dt.datetime | None = None
    if "UNTIL" in parts:
        u_dt, u_all = _parse_ics_datetime(parts["UNTIL"], "", local_tz)
        if u_dt is not None:
            until_dt = (u_dt + dt.timedelta(days=1)) if u_all else u_dt
            if until_dt < win_start:
                return []

    out: list[dt.datetime] = []
    if freq == "YEARLY":
        if max_count > 0:
            y_min, y_max = st.year, min(win_end.year, st.year + (max_count - 1) * interval)
        else:
            y_min = max(st.year, win_start.year - 1)
            y_max = win_end.year + 1
        by_month = int(parts["BYMONTH"].split(",")[0]) if parts.get("BYMONTH", "").split(",")[0].isdigit() else st.month
        by_day = parts.get("BYDAY", "")
        for yr in range(y_min, y_max + 1):
            if (yr - st.year) % interval != 0:
                continue
            cand: dt.datetime | None = None
            m_nth = re.fullmatch(r"([+-]?\d)([A-Z]{2})", by_day)
            if m_nth and m_nth.group(2) in _ICAL_WDAY_MAP:
                nth = int(m_nth.group(1))
                wd = _ICAL_WDAY_MAP[m_nth.group(2)]
                days_in_m = [
                    dt.date(yr, by_month, d_i)
                    for d_i in range(1, 32)
                    if d_i <= 28 or _valid_ymd(yr, by_month, d_i)
                ]
                matching = [d_o for d_o in days_in_m if d_o.weekday() == wd]
                if matching:
                    idx = (nth - 1) if nth > 0 else (len(matching) + nth)
                    if 0 <= idx < len(matching):
                        picked = matching[idx]
                        cand = st.replace(year=picked.year, month=picked.month, day=picked.day)
            else:
                day_num = min(st.day, 28 if (by_month == 2 and not _valid_ymd(yr, 2, st.day)) else st.day)
                if _valid_ymd(yr, by_month, day_num):
                    cand = st.replace(year=yr, month=by_month, day=day_num)
            if cand is not None and cand >= st and (until_dt is None or cand <= until_dt):
                if win_start <= cand <= win_end:
                    out.append(cand)
        return out

    if freq == "DAILY":
        if max_count == 0 and st < win_start:
            skip_days = ((win_start.date() - st.date()).days // interval) * interval
            cur_d = st + dt.timedelta(days=max(0, skip_days - interval))
            cnt = 0
        else:
            cur_d = st
            cnt = 0
        while cur_d <= win_end and len(out) < 64:
            if until_dt is not None and cur_d > until_dt:
                break
            cnt += 1
            if max_count > 0 and cnt > max_count:
                break
            if cur_d >= win_start:
                out.append(cur_d)
            cur_d += dt.timedelta(days=interval)
        return out

    if freq == "WEEKLY":
        bydays_raw = [x[-2:] for x in parts.get("BYDAY", "").split(",") if len(x) >= 2 and x[-2:] in _ICAL_WDAY_MAP]
        target_wdays = [_ICAL_WDAY_MAP[x] for x in bydays_raw] if bydays_raw else [st.weekday()]
        week_anchor = st.date() - dt.timedelta(days=st.weekday())
        if max_count == 0 and st < win_start:
            diff_weeks = max(0, ((win_start.date() - week_anchor).days // (7 * interval)) - 1)
            cur_wk = week_anchor + dt.timedelta(weeks=diff_weeks * interval)
        else:
            cur_wk = week_anchor
        cnt = 0
        steps = 0
        while cur_wk <= win_end.date() + dt.timedelta(days=7) and steps < 400:
            steps += 1
            for wd in sorted(set(target_wdays)):
                d_cand = cur_wk + dt.timedelta(days=wd)
                cand = st.replace(year=d_cand.year, month=d_cand.month, day=d_cand.day)
                if cand < st:
                    continue
                if until_dt is not None and cand > until_dt:
                    return out
                cnt += 1
                if max_count > 0 and cnt > max_count:
                    return out
                if win_start <= cand <= win_end:
                    out.append(cand)
            cur_wk += dt.timedelta(weeks=interval)
        return out

    if freq == "MONTHLY":
        ym_start = st.year * 12 + (st.month - 1)
        ym_min = ym_start if max_count > 0 else max(ym_start, win_start.year * 12 + win_start.month - 2)
        ym_max = win_end.year * 12 + win_end.month
        cnt = 0
        for ym in range(ym_start if max_count > 0 else ym_min, ym_max + 1):
            if (ym - ym_start) % interval != 0:
                continue
            yr, mo = ym // 12, (ym % 12) + 1
            if not _valid_ymd(yr, mo, st.day):
                continue
            cand = st.replace(year=yr, month=mo, day=st.day)
            if cand < st:
                continue
            if until_dt is not None and cand > until_dt:
                break
            cnt += 1
            if max_count > 0 and cnt > max_count:
                break
            if win_start <= cand <= win_end:
                out.append(cand)
        return out

    return [st]


def _valid_ymd(y: int, m: int, d: int) -> bool:
    try:
        dt.date(y, m, d)
        return True
    except ValueError:
        return False


def parse_ical_agenda(ics_text: str, now_local: dt.datetime | None = None) -> dict[str, Any]:
    """Ren stdlib RFC-5545 VEVENT-parser for møterom/familiekalender (støtter iCloud webcal, heldags og RRULE)."""
    local_tz = dt.datetime.now().astimezone().tzinfo or dt.timezone.utc
    now = (now_local or dt.datetime.now(local_tz)).astimezone(local_tz)
    win_start = now - dt.timedelta(days=2)
    end_horizon = now + dt.timedelta(days=14)

    # Unfold RFC-5545 linjer (CRLF + mellomrom/tab)
    unfolded: list[str] = []
    for raw_ln in (ics_text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if raw_ln.startswith((" ", "\t")) and unfolded:
            unfolded[-1] += raw_ln[1:]
        else:
            unfolded.append(raw_ln)

    cal_name = ""
    events: list[dict[str, Any]] = []
    in_ev = False
    sub_comp_depth = 0
    cur: dict[str, Any] = {}
    for ln in unfolded:
        u = ln.strip()
        if not in_ev:
            if u == "BEGIN:VEVENT":
                in_ev = True
                sub_comp_depth = 0
                cur = {"EXDATES": []}
            elif u.upper().startswith("X-WR-CALNAME:") and not cal_name:
                cal_name = _unescape_ics_text(ln.split(":", 1)[1])[:40]
            continue

        if u.startswith("BEGIN:") and u != "BEGIN:VEVENT":
            sub_comp_depth += 1
            continue
        if u.startswith("END:") and u != "END:VEVENT":
            sub_comp_depth = max(0, sub_comp_depth - 1)
            continue
        if sub_comp_depth > 0:
            # Ignorer VALARM-underelementer inne i VEVENT så deres egenskaper ikke overskriver hendelsen
            continue

        if u == "END:VEVENT":
            in_ev = False
            if str(cur.get("STATUS", "")).upper() != "CANCELLED":
                st, is_all_day = _parse_ics_datetime(cur.get("DTSTART_V", ""), cur.get("DTSTART_K", ""), local_tz)
                en, _en_all = _parse_ics_datetime(cur.get("DTEND_V", ""), cur.get("DTEND_K", ""), local_tz)
                if st is not None:
                    default_dur = dt.timedelta(days=1) if is_all_day else dt.timedelta(hours=1)
                    dur = (en - st) if (en is not None and en > st) else default_dur
                    rrule_raw = str(cur.get("RRULE", "")).strip()
                    ex_dates: set[dt.date] = set()
                    for ex_k, ex_v in cur.get("EXDATES", []):
                        for tok in str(ex_v).split(","):
                            ex_dt, _ = _parse_ics_datetime(tok, ex_k, local_tz)
                            if ex_dt is not None:
                                ex_dates.add(ex_dt.date())

                    occ_starts = (
                        _expand_rrule_starts(st, rrule_raw, win_start, end_horizon, local_tz)
                        if rrule_raw
                        else ([st] if (st + dur) > now and st <= end_horizon else [])
                    )
                    summary = _unescape_ics_text(str(cur.get("SUMMARY", "")))[:64] or "Avtale"
                    for occ_st in occ_starts:
                        if occ_st.date() in ex_dates:
                            continue
                        occ_en = occ_st + dur
                        if occ_en > now and occ_st <= end_horizon:
                            events.append(
                                {
                                    "start": occ_st,
                                    "end": occ_en,
                                    "summary": summary,
                                    "all_day": is_all_day,
                                }
                            )
            cur = {}
            continue

        if ":" in ln:
            k_part, v_part = ln.split(":", 1)
            k_base = k_part.split(";", 1)[0].strip().upper()
            if k_base == "DTSTART":
                cur["DTSTART_K"] = k_part
                cur["DTSTART_V"] = v_part
            elif k_base == "DTEND":
                cur["DTEND_K"] = k_part
                cur["DTEND_V"] = v_part
            elif k_base == "RRULE":
                cur["RRULE"] = v_part.strip()
            elif k_base == "EXDATE":
                cur["EXDATES"].append((k_part, v_part.strip()))
            elif k_base in {"SUMMARY", "STATUS"}:
                cur[k_base] = v_part.strip()

    events.sort(key=lambda e: (e["start"], 0 if not e["all_day"] else 1))
    today_d = now.date()
    tomorrow_d = today_d + dt.timedelta(days=1)

    timed_now = next((e for e in events if not e["all_day"] and e["start"] <= now < e["end"]), None)
    allday_now = next((e for e in events if e["all_day"] and e["start"] <= now < e["end"]), None)
    next_ev = next((e for e in events if e["start"] > now), None)

    upcoming_list: list[dict[str, Any]] = []
    for ev in events[:5]:
        d_ev = ev["start"].date()
        is_tod = d_ev == today_d
        is_tom = d_ev == tomorrow_d
        if is_tod:
            d_lbl = "I DAG"
        elif is_tom:
            d_lbl = "I MORGEN"
        else:
            d_lbl = f"{_NO_SHORT_WDAYS[d_ev.weekday()]} {d_ev.day:02d}.{d_ev.month:02d}"
        t_lbl = "Heldag" if ev["all_day"] else f"{ev['start'].strftime('%H:%M')}–{ev['end'].strftime('%H:%M')}"
        upcoming_list.append(
            {
                "day_label": d_lbl,
                "time_label": t_lbl,
                "summary": str(ev["summary"])[:44],
                "is_today": is_tod,
                "is_tomorrow": is_tom,
                "busy": bool(not ev["all_day"] and ev["start"] <= now < ev["end"]),
            }
        )

    def _fmt_ev_when(ev: dict[str, Any]) -> tuple[str, str]:
        d_ev = ev["start"].date()
        if d_ev == today_d:
            day_tag = "I DAG"
        elif d_ev == tomorrow_d:
            day_tag = "I MORGEN"
        else:
            day_tag = f"{_NO_SHORT_WDAYS[d_ev.weekday()]} {d_ev.day}.{d_ev.month:02d}"
        if ev["all_day"]:
            return day_tag, ev["summary"]
        span = f"{ev['start'].strftime('%H:%M')}–{ev['end'].strftime('%H:%M')}"
        badge_t = f"{day_tag} {ev['start'].strftime('%H:%M')}" if d_ev in {today_d, tomorrow_d} else day_tag
        head_t = f"{ev['summary']} ({span})"
        return badge_t, head_t

    if timed_now:
        span = f"{timed_now['start'].strftime('%H:%M')}–{timed_now['end'].strftime('%H:%M')}"
        nxt_txt = f" · Neste {next_ev['start'].strftime('%H:%M')}" if (next_ev and next_ev["start"].date() == today_d and not next_ev["all_day"]) else ""
        badge = "OPPTATT NÅ"
        headline = f"{timed_now['summary']} ({span}){nxt_txt}"
        return {
            "busy": True,
            "badge": badge,
            "status_label": badge,
            "headline": headline,
            "calendar_name": cal_name,
            "events_count": len(events),
            "upcoming": upcoming_list,
        }

    if allday_now:
        nxt_part = ""
        if next_ev and next_ev["start"].date() in {today_d, tomorrow_d}:
            nb, nh = _fmt_ev_when(next_ev)
            nxt_part = f" · {nb.title()}: {next_ev['summary']}"
        badge = "I DAG"
        headline = f"{allday_now['summary']}{nxt_part}"[:76]
        return {
            "busy": False,
            "badge": badge,
            "status_label": f"📅 {cal_name or badge}",
            "headline": headline,
            "calendar_name": cal_name,
            "events_count": len(events),
            "upcoming": upcoming_list,
        }

    if next_ev:
        badge, headline = _fmt_ev_when(next_ev)
        return {
            "busy": False,
            "badge": badge,
            "status_label": f"{cal_name + ' · ' if cal_name else ''}{badge}",
            "headline": headline,
            "calendar_name": cal_name,
            "events_count": len(events),
            "upcoming": upcoming_list,
        }

    idle_badge = cal_name.upper()[:22] if cal_name else "KALENDER"
    return {
        "busy": False,
        "badge": idle_badge,
        "status_label": cal_name or "LEDIG",
        "headline": "Ingen planlagte avtaler de neste 14 dagene",
        "calendar_name": cal_name,
        "events_count": 0,
        "upcoming": [],
    }


class TvWidgetsManager:
    """Styrer konfigurasjon, bakgrunnscache og bildebehandling for Yr-vær, iCal-kalender og Fotokarusell."""

    def __init__(self, state_dir: Path, is_simulator: bool = False) -> None:
        self.state_dir = state_dir
        self.is_simulator = is_simulator
        self.config_path = self.state_dir / "tv_widgets_config.json"
        self.weather_cache_path = self.state_dir / "yr_weather_cache.json"
        self.photos_dir = self.state_dir / "photos"
        self.photos_dir.mkdir(parents=True, exist_ok=True)

        self._lock = threading.RLock()
        self._cfg: dict[str, Any] = {
            "weather_enabled": False,
            "weather_location_id": "namsos",
            "weather_name": "Namsos",
            "weather_lat": 64.4656,
            "weather_lon": 11.4978,
            "calendar_enabled": False,
            "calendar_ical_url": "",
            "photos_enabled": False,
            "photos_interval_sec": 60,
            "photos_usb_enabled": True,
            "now_playing_viz": "cover",
            "tv_lyrics_enabled": True,
            "night_dim_mode": "auto",
            "auto_cec_standby_min": 20,
        }
        self._weather_data: dict[str, Any] | None = None
        self._weather_fetched_ts = 0.0
        self._calendar_data: dict[str, Any] | None = None
        self._calendar_fetched_ts = 0.0
        self._calendar_last_err = ""
        self._photo_uri_cache: tuple[str, float, str] = ("", 0.0, "")

        self._load()

    def _load(self) -> None:
        if self.config_path.is_file():
            try:
                raw = json.loads(self.config_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    with self._lock:
                        self._apply_dict_locked(raw)
                        # Albumcover skal alltid være standard ved oppstart
                        self._cfg["now_playing_viz"] = "cover"
            except (OSError, ValueError):
                pass
        if self.weather_cache_path.is_file():
            try:
                wc = json.loads(self.weather_cache_path.read_text(encoding="utf-8"))
                if isinstance(wc, dict) and wc.get("temp_c") is not None:
                    self._weather_data = wc
            except (OSError, ValueError):
                pass

    def _apply_dict_locked(self, raw: dict[str, Any]) -> None:
        if "weather_enabled" in raw:
            self._cfg["weather_enabled"] = bool(raw["weather_enabled"])
        raw_name_hint = str(raw.get("weather_name") or raw.get("weather_place") or "").strip()
        raw_loc_id = str(raw.get("weather_location_id") or "").strip().lower()
        has_explicit_coords = "weather_lat" in raw and "weather_lon" in raw and raw.get("weather_lat") is not None and raw.get("weather_lon") is not None

        matched_preset: dict[str, Any] | None = None
        if raw_loc_id and raw_loc_id != "custom" and raw_loc_id in _LOCATION_BY_ID and not has_explicit_coords:
            matched_preset = _LOCATION_BY_ID[raw_loc_id]
        elif not has_explicit_coords and raw_name_hint:
            matched_preset = _LOCATION_BY_NAME.get(raw_name_hint.lower()) or _LOCATION_BY_ID.get(raw_name_hint.lower())
        elif not has_explicit_coords and raw_loc_id in _LOCATION_BY_ID and raw_loc_id != "custom":
            matched_preset = _LOCATION_BY_ID[raw_loc_id]

        if matched_preset is not None:
            self._cfg["weather_location_id"] = str(matched_preset["id"])
            self._cfg["weather_name"] = str(matched_preset["name"])
            self._cfg["weather_lat"] = float(matched_preset["lat"])
            self._cfg["weather_lon"] = float(matched_preset["lon"])
        elif raw_loc_id == "custom" or has_explicit_coords:
            try:
                lat = round(max(-89.9, min(89.9, float(raw.get("weather_lat", self._cfg["weather_lat"])))), 4)
                lon = round(max(-180.0, min(180.0, float(raw.get("weather_lon", self._cfg["weather_lon"])))), 4)
                cname = (raw_name_hint or str(self._cfg["weather_name"]) or "Valgt sted").strip()[:48]
                preset_by_coords = next(
                    (
                        p for p in NORWEGIAN_LOCATIONS
                        if abs(float(p["lat"]) - lat) < 0.015 and abs(float(p["lon"]) - lon) < 0.015 and p["name"].lower() == cname.lower()
                    ),
                    None,
                )
                if preset_by_coords:
                    self._cfg["weather_location_id"] = str(preset_by_coords["id"])
                    self._cfg["weather_name"] = str(preset_by_coords["name"])
                else:
                    self._cfg["weather_location_id"] = "custom"
                    self._cfg["weather_name"] = cname or "Valgt sted"
                self._cfg["weather_lat"] = lat
                self._cfg["weather_lon"] = lon
            except (TypeError, ValueError):
                pass

        if "calendar_enabled" in raw:
            self._cfg["calendar_enabled"] = bool(raw["calendar_enabled"])
        if "calendar_ical_url" in raw:
            u = normalize_ical_url(str(raw.get("calendar_ical_url") or ""))[:900]
            if not u:
                self._cfg["calendar_ical_url"] = ""
            else:
                _assert_public_https_host(u)
                self._cfg["calendar_ical_url"] = u

        if "photos_enabled" in raw:
            self._cfg["photos_enabled"] = bool(raw["photos_enabled"])
        if "photos_usb_enabled" in raw:
            self._cfg["photos_usb_enabled"] = bool(raw["photos_usb_enabled"])
        if "photos_interval_sec" in raw:
            try:
                iv = max(15, min(600, int(raw["photos_interval_sec"])))
                self._cfg["photos_interval_sec"] = iv
            except (TypeError, ValueError):
                pass
        if "now_playing_viz" in raw:
            vm = str(raw.get("now_playing_viz") or "cover").strip().lower()
            if vm in {"cover", "vu", "spectrum", "spectrum3d", "lyrics"}:
                self._cfg["now_playing_viz"] = vm
        if "tv_lyrics_enabled" in raw and raw["tv_lyrics_enabled"] is not None:
            self._cfg["tv_lyrics_enabled"] = bool(raw["tv_lyrics_enabled"])
        if "night_dim_mode" in raw:
            ndm = str(raw.get("night_dim_mode") or "auto").strip().lower()
            if ndm in {"off", "auto", "on"}:
                self._cfg["night_dim_mode"] = ndm
        if "auto_cec_standby_min" in raw and raw["auto_cec_standby_min"] is not None:
            try:
                sb_m = max(0, min(240, int(raw["auto_cec_standby_min"])))
                self._cfg["auto_cec_standby_min"] = sb_m
            except (TypeError, ValueError):
                pass

    def _save_locked(self) -> None:
        try:
            self.state_dir.mkdir(parents=True, exist_ok=True)
            tmp = self.config_path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(self._cfg, ensure_ascii=False, indent=2), encoding="utf-8")
            os.chmod(tmp, 0o600)
            tmp.replace(self.config_path)
        except OSError as exc:
            logger.warning("Kunne ikke lagre tv_widgets_config.json: %s", exc)

    def configure(self, updates: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            prev_loc = (self._cfg["weather_lat"], self._cfg["weather_lon"], self._cfg["weather_enabled"])
            prev_cal = (self._cfg["calendar_ical_url"], self._cfg["calendar_enabled"])
            self._apply_dict_locked(updates)
            self._save_locked()
            new_loc = (self._cfg["weather_lat"], self._cfg["weather_lon"], self._cfg["weather_enabled"])
            new_cal = (self._cfg["calendar_ical_url"], self._cfg["calendar_enabled"])

        if (new_loc[0], new_loc[1]) != (prev_loc[0], prev_loc[1]):
            with self._lock:
                self._weather_data = None
                self._weather_fetched_ts = 0.0
        if new_loc != prev_loc and new_loc[2]:
            self._weather_fetched_ts = 0.0
            self.get_weather_snapshot(force=True)
        if new_cal != prev_cal:
            with self._lock:
                if new_cal[0] != prev_cal[0] or not new_cal[1]:
                    self._calendar_data = None
                    self._calendar_last_err = ""
                self._calendar_fetched_ts = 0.0
            if new_cal[1] and new_cal[0]:
                self.get_calendar_snapshot(force=True)
            self.get_calendar_snapshot(force=True)
        return self.status()

    def search_weather_locations(self, query: str, limit: int = 12) -> list[dict[str, Any]]:
        """Søker etter norske steder via Kartverket Stedsnavn (samme kildedata som Yr.no) + internasjonalt fallback."""
        q = (query or "").strip()[:80]
        if len(q) < 2:
            return []
        safe_limit = max(1, min(20, int(limit)))
        q_low = q.lower()
        results: list[dict[str, Any]] = []
        seen_grid: set[tuple[str, int, int]] = set()

        def _clean_bilingual(label: str) -> str:
            txt = (label or "").strip()
            if " - " in txt:
                txt = txt.split(" - ", 1)[0].strip()
            return txt

        def _type_rank(obj_type: str, exact_name: bool) -> int:
            t = (obj_type or "").strip().lower()
            base = 40
            if t in {"by", "administrasjonssenter"}:
                base = 0
            elif t in {"tettsted", "kommune", "bydel"}:
                base = 5
            elif "bygd" in t or t in {"tettbebyggelse", "fiskevær"}:
                base = 10
            elif t in {"øy", "halvøy", "fjell", "flyplass", "turisthytte"}:
                base = 18
            elif t in {"bruk", "gard", "gård", "adressenavn", "veg", "gate"}:
                base = 55
            return base - (8 if exact_name else 0)

        # 1. Kartverket Stedsnavn API (offisielt norsk stedsnavnregister brukt av Yr.no)
        try:
            params = urlencode({
                "sok": f"{q}*",
                "fuzzy": "true",
                "treffPerSide": "22",
                "utkoordsys": "4258",
            })
            raw = _fetch_https_bytes(f"https://ws.geonorge.no/stedsnavn/v1/navn?{params}", timeout=4.5, max_bytes=262_144)
            data = json.loads(raw.decode("utf-8", errors="replace"))
            scored_no: list[tuple[int, dict[str, Any]]] = []
            for item in data.get("navn", []) if isinstance(data.get("navn"), list) else []:
                if not isinstance(item, dict):
                    continue
                name = str(item.get("skrivemåte") or "").strip()
                pt = item.get("representasjonspunkt") or {}
                if not name or pt.get("nord") is None or pt.get("øst") is None:
                    continue
                try:
                    lat = round(float(pt["nord"]), 4)
                    lon = round(float(pt["øst"]), 4)
                except (TypeError, ValueError):
                    continue
                obj_type = str(item.get("navneobjekttype") or "").strip()
                kommuner = [_clean_bilingual(str(k.get("kommunenavn") or "")) for k in (item.get("kommuner") or []) if isinstance(k, dict)]
                fylker = [_clean_bilingual(str(f.get("fylkesnavn") or "")) for f in (item.get("fylker") or []) if isinstance(f, dict)]
                kom = next((x for x in kommuner if x), "")
                fyl = next((x for x in fylker if x), "")
                loc_parts = [p for p in (obj_type, kom if kom.lower() != name.lower() else "", fyl) if p]
                subtitle = " · ".join(loc_parts[:3]) or "Norge"
                display_name = name
                if display_name.lower().endswith(" kommune") and len(display_name) > 9:
                    display_name = display_name[:-8].strip()
                grid_key = (display_name.lower(), int(round(lat * 25)), int(round(lon * 25)))
                if grid_key in seen_grid:
                    continue
                seen_grid.add(grid_key)
                rank = _type_rank(obj_type, display_name.lower() == q_low)
                preset = _LOCATION_BY_NAME.get(display_name.lower())
                scored_no.append((
                    rank,
                    {
                        "id": str(preset["id"]) if preset else "custom",
                        "name": display_name[:48],
                        "subtitle": subtitle[:80],
                        "country": "NO",
                        "lat": lat,
                        "lon": lon,
                    },
                ))
            scored_no.sort(key=lambda pair: pair[0])
            for _r, entry in scored_no[:safe_limit]:
                results.append(entry)
        except Exception as exc:
            logger.debug("Kartverket stedsnavnsøk feilet for '%s': %s", q, exc)

        # 2. Internasjonalt stedsnavnsøk (Open-Meteo Geocoding -> koordinater til MET Locationforecast 2.0)
        if len(results) < safe_limit:
            try:
                intl_params = urlencode({
                    "name": q,
                    "count": "8",
                    "language": "no",
                    "format": "json",
                })
                raw_i = _fetch_https_bytes(
                    f"https://geocoding-api.open-meteo.com/v1/search?{intl_params}",
                    timeout=4.0,
                    max_bytes=131_072,
                )
                data_i = json.loads(raw_i.decode("utf-8", errors="replace"))
                for item in data_i.get("results", []) if isinstance(data_i.get("results"), list) else []:
                    if not isinstance(item, dict) or len(results) >= safe_limit:
                        break
                    cc = str(item.get("country_code") or "").upper()
                    if cc == "NO" and results:
                        continue
                    name = str(item.get("name") or "").strip()
                    if not name or item.get("latitude") is None or item.get("longitude") is None:
                        continue
                    lat = round(float(item["latitude"]), 4)
                    lon = round(float(item["longitude"]), 4)
                    grid_key = (name.lower(), int(round(lat * 25)), int(round(lon * 25)))
                    if grid_key in seen_grid:
                        continue
                    seen_grid.add(grid_key)
                    sub_parts = [str(item.get("admin1") or "").strip(), str(item.get("country") or "").strip()]
                    subtitle = ", ".join(p for p in sub_parts if p) or cc
                    results.append({
                        "id": "custom",
                        "name": name[:48],
                        "subtitle": subtitle[:80],
                        "country": cc,
                        "lat": lat,
                        "lon": lon,
                    })
            except Exception as exc:
                logger.debug("Internasjonalt stedsnavnsøk feilet for '%s': %s", q, exc)

        # 3. Offline fallback mot innebygd hurtigliste
        if not results:
            for loc in NORWEGIAN_LOCATIONS:
                if q_low in str(loc["name"]).lower():
                    results.append({
                        "id": str(loc["id"]),
                        "name": str(loc["name"]),
                        "subtitle": "Norge (innebygd)",
                        "country": "NO",
                        "lat": float(loc["lat"]),
                        "lon": float(loc["lon"]),
                    })
        return results[:safe_limit]

    def get_weather_snapshot(self, force: bool = False) -> dict[str, Any] | None:
        with self._lock:
            if not self._cfg["weather_enabled"]:
                return None
            lat = float(self._cfg["weather_lat"])
            lon = float(self._cfg["weather_lon"])
            place_name = str(self._cfg["weather_name"])
            cached = dict(self._weather_data) if isinstance(self._weather_data, dict) else None
            age = time.monotonic() - self._weather_fetched_ts

        # Mellomlagre Yr/MET i 45 minutter (2700 sek) i tråd med MET API-vilkår
        if not force and cached is not None and isinstance(cached.get("hourly"), list) and self._weather_fetched_ts > 0 and age < 2700.0:
            cached["place"] = place_name
            return cached

        try:
            url = f"https://api.met.no/weatherapi/locationforecast/2.0/compact?lat={lat:.4f}&lon={lon:.4f}"
            raw = _fetch_https_bytes(url, timeout=5.0, max_bytes=393_216)
            parsed = json.loads(raw.decode("utf-8", errors="replace"))
            series = parsed.get("properties", {}).get("timeseries", [])
            if isinstance(series, list) and series:
                cur_entry = series[0].get("data", {})
                inst = cur_entry.get("instant", {}).get("details", {})
                temp_c = float(inst.get("air_temperature", 0.0))
                wind_ms = float(inst.get("wind_speed", 0.0))
                sym = (
                    cur_entry.get("next_1_hours", {}).get("summary", {}).get("symbol_code")
                    or cur_entry.get("next_6_hours", {}).get("summary", {}).get("symbol_code")
                    or "partlycloudy_day"
                )
                desc_no, icon_kind = classify_yr_symbol(str(sym))

                next6_temp = None
                if len(series) >= 6:
                    n6_inst = series[6].get("data", {}).get("instant", {}).get("details", {})
                    if "air_temperature" in n6_inst:
                        next6_temp = round(float(n6_inst["air_temperature"]))

                local_tz = dt.datetime.now().astimezone().tzinfo or dt.timezone.utc
                hourly_pts: list[dict[str, Any]] = []
                for h_item in series[:12]:
                    if not isinstance(h_item, dict):
                        continue
                    t_iso = str(h_item.get("time") or "").strip()
                    h_lbl = ""
                    if t_iso:
                        try:
                            dt_u = dt.datetime.fromisoformat(t_iso.replace("Z", "+00:00")).astimezone(local_tz)
                            h_lbl = dt_u.strftime("%H")
                        except ValueError:
                            h_lbl = t_iso[11:13] if len(t_iso) >= 13 else ""
                    h_data = h_item.get("data") or {}
                    h_inst = (h_data.get("instant") or {}).get("details") or {}
                    h_n1 = h_data.get("next_1_hours") or {}
                    h_temp = float(h_inst.get("air_temperature", temp_c))
                    h_prec = float(((h_n1.get("details") or {}).get("precipitation_amount")) or 0.0)
                    h_sym = str(((h_n1.get("summary") or {}).get("symbol_code")) or sym)
                    _, h_ik = classify_yr_symbol(h_sym)
                    hourly_pts.append(
                        {
                            "hour": h_lbl,
                            "temp_c": round(h_temp, 1),
                            "precip_mm": round(max(0.0, h_prec), 2),
                            "icon_kind": h_ik,
                        }
                    )

                snap = {
                    "place": place_name,
                    "temp_c": round(temp_c, 1),
                    "wind_ms": round(wind_ms, 1),
                    "symbol": str(sym),
                    "summary": desc_no,
                    "icon_kind": icon_kind,
                    "next6_temp_c": next6_temp,
                    "hourly": hourly_pts,
                    "updated_at": dt.datetime.now().strftime("%H:%M"),
                }
                with self._lock:
                    self._weather_data = snap
                    self._weather_fetched_ts = time.monotonic()
                try:
                    self.weather_cache_path.write_text(json.dumps(snap, ensure_ascii=False), encoding="utf-8")
                except OSError:
                    pass
                return snap
        except Exception as exc:
            logger.debug("Yr/MET væroppslag feilet (bruker ev. cache): %s", exc)
            with self._lock:
                # Vent minst 5 min før nytt forsøk ved nettfeil
                self._weather_fetched_ts = time.monotonic() - 2400.0
                return dict(self._weather_data) if isinstance(self._weather_data, dict) else None
        return cached

    def get_calendar_snapshot(self, force: bool = False) -> dict[str, Any] | None:
        with self._lock:
            if not self._cfg["calendar_enabled"] or not self._cfg["calendar_ical_url"]:
                return None
            ical_url = str(self._cfg["calendar_ical_url"])
            cached = dict(self._calendar_data) if isinstance(self._calendar_data, dict) else None
            age = time.monotonic() - self._calendar_fetched_ts

        if not force and cached is not None and self._calendar_fetched_ts > 0 and age < 300.0:
            return cached

        try:
            raw = _fetch_https_bytes(ical_url, timeout=12.0, max_bytes=8_388_608)
            txt = raw.decode("utf-8", errors="replace")
            if "BEGIN:VCALENDAR" not in txt.upper():
                raise ValueError("Lenken returnerte ikke en gyldig iCal (.ics)-kalender.")
            agenda = parse_ical_agenda(txt)
            with self._lock:
                self._calendar_data = agenda
                self._calendar_fetched_ts = time.monotonic()
                self._calendar_last_err = ""
            return agenda
        except Exception as exc:
            with self._lock:
                self._calendar_last_err = str(exc)[:120]
                self._calendar_fetched_ts = time.monotonic() - 240.0
                return cached

    def _discover_usb_photos(self) -> list[Path]:
        """Oppdager bilder fra innplugget USB-minnepinne med mappen 'MidioPhotos' (skrivebeskyttet)."""
        with self._lock:
            if not self._cfg.get("photos_usb_enabled", True):
                return []
        found: list[Path] = []
        for root_base in (Path("/media"), Path("/run/media"), Path("/mnt")):
            if not root_base.is_dir():
                continue
            try:
                for cand_dir in root_base.glob("**/MidioPhotos"):
                    if not cand_dir.is_dir():
                        continue
                    for p in sorted(cand_dir.iterdir()):
                        if p.is_file() and not p.is_symlink() and p.suffix.lower() in _PHOTO_EXTS:
                            found.append(p)
                            if len(found) >= 150:
                                return found
            except OSError:
                continue
        return found

    def list_uploaded_photos(self) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        if not self.photos_dir.is_dir():
            return items
        for p in sorted(self.photos_dir.iterdir()):
            if p.is_file() and _SAFE_PHOTO_NAME_RE.match(p.name):
                try:
                    st = p.stat()
                    items.append({
                        "filename": p.name,
                        "size_kb": max(1, st.st_size // 1024),
                    })
                except OSError:
                    continue
        return items

    def add_uploaded_photo(self, raw_bytes: bytes, original_name: str = "photo") -> dict[str, Any]:
        """Validerer og nedskalerer opplastet bilde lokalt til 1920x1080 JPEG (~300 KB) for å spare SD-kortet."""
        if not raw_bytes or len(raw_bytes) > 16 * 1024 * 1024:
            raise ValueError("Bildefilen må være mellom 1 KB og 16 MB.")
        is_img = (
            raw_bytes.startswith(b"\xff\xd8\xff")
            or raw_bytes.startswith(b"\x89PNG\r\n\x1a\n")
            or (len(raw_bytes) >= 12 and raw_bytes[:4] == b"RIFF" and raw_bytes[8:12] == b"WEBP")
        )
        if not is_img:
            raise ValueError("Kun JPEG, PNG og WebP støttes.")

        existing = self.list_uploaded_photos()
        if len(existing) >= _MAX_UPLOADED_PHOTOS:
            raise ValueError(f"Maks {_MAX_UPLOADED_PHOTOS} lagrede bilder nådd. Slett et gammelt bilde først.")

        stem = re.sub(r"[^a-zA-Z0-9_-]", "_", Path(original_name).stem)[:36].strip("_") or "bilde"
        ts_ms = int(time.time() * 1000) % 100_000_000
        out_name = f"{ts_ms}_{stem}.jpg"
        out_path = self.photos_dir / out_name

        if shutil.which("ffmpeg"):
            res = subprocess.run(
                [
                    "ffmpeg",
                    "-y",
                    "-nostdin",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-i",
                    "pipe:0",
                    "-vf",
                    "scale=1920:1080:force_original_aspect_ratio=increase,crop=1920:1080",
                    "-frames:v",
                    "1",
                    "-q:v",
                    "4",
                    str(out_path),
                ],
                input=raw_bytes,
                capture_output=True,
                timeout=12.0,
                check=False,
            )
            if res.returncode != 0 or not out_path.is_file():
                raise ValueError("Kunne ikke behandle bildefilen.")
        else:
            if not raw_bytes.startswith(b"\xff\xd8\xff"):
                raise ValueError("ffmpeg mangler for PNG/WebP-konvertering; last opp JPEG.")
            out_path.write_bytes(raw_bytes)

        os.chmod(out_path, 0o644)
        return {"filename": out_name, "size_kb": max(1, out_path.stat().st_size // 1024)}

    def delete_uploaded_photo(self, filename: str) -> bool:
        clean = (filename or "").strip()
        if not _SAFE_PHOTO_NAME_RE.match(clean):
            return False
        target = (self.photos_dir / clean).resolve()
        if target.parent != self.photos_dir.resolve() or not target.is_file():
            return False
        try:
            target.unlink()
            with self._lock:
                self._photo_uri_cache = ("", 0.0, "")
            return True
        except OSError:
            return False

    def get_uploaded_photo_thumb_b64(self, filename: str) -> str:
        clean = (filename or "").strip()
        if not _SAFE_PHOTO_NAME_RE.match(clean):
            return ""
        target = (self.photos_dir / clean).resolve()
        if target.parent != self.photos_dir.resolve() or not target.is_file():
            return ""
        try:
            if shutil.which("ffmpeg"):
                res = subprocess.run(
                    [
                        "ffmpeg",
                        "-nostdin",
                        "-hide_banner",
                        "-loglevel",
                        "error",
                        "-threads",
                        "1",
                        "-i",
                        str(target),
                        "-vf",
                        "scale=320:180:force_original_aspect_ratio=increase,crop=320:180",
                        "-frames:v",
                        "1",
                        "-f",
                        "image2pipe",
                        "-vcodec",
                        "mjpeg",
                        "-q:v",
                        "6",
                        "-",
                    ],
                    capture_output=True,
                    timeout=3.0,
                    check=False,
                )
                if res.returncode == 0 and res.stdout.startswith(b"\xff\xd8\xff"):
                    return base64.b64encode(res.stdout).decode("ascii")
            raw = target.read_bytes()
            if len(raw) <= 300_000:
                return base64.b64encode(raw).decode("ascii")
        except (OSError, subprocess.SubprocessError):
            pass
        return ""

    def get_active_photo_data_uri(self) -> str:
        """Returnerer base64 JPEG data-URI for aktivt bilde i karusellen (roterer med valgt intervall)."""
        with self._lock:
            if not self._cfg["photos_enabled"]:
                return ""
            interval = max(15, int(self._cfg.get("photos_interval_sec", 60)))

        candidates: list[Path] = []
        if self.photos_dir.is_dir():
            candidates.extend(
                p for p in sorted(self.photos_dir.iterdir()) if p.is_file() and _SAFE_PHOTO_NAME_RE.match(p.name)
            )
        candidates.extend(self._discover_usb_photos())
        if not candidates:
            return ""

        slot = int(time.time() // interval) % len(candidates)
        chosen = candidates[slot]
        try:
            mtime = chosen.stat().st_mtime
        except OSError:
            return ""

        with self._lock:
            c_path, c_mt, c_uri = self._photo_uri_cache
            if c_path == str(chosen) and c_mt == mtime and c_uri:
                return c_uri

        # Dersom bildet kommer rått fra USB-pinne (> 900 KB eller PNG), komprimer raskt til 1080p JPEG i RAM
        try:
            raw = chosen.read_bytes()
            if (not raw.startswith(b"\xff\xd8\xff") or len(raw) > 900_000) and shutil.which("ffmpeg"):
                res = subprocess.run(
                    [
                        "ffmpeg",
                        "-nostdin",
                        "-hide_banner",
                        "-loglevel",
                        "error",
                        "-i",
                        str(chosen),
                        "-vf",
                        "scale=1920:1080:force_original_aspect_ratio=increase,crop=1920:1080",
                        "-frames:v",
                        "1",
                        "-f",
                        "image2pipe",
                        "-vcodec",
                        "mjpeg",
                        "-q:v",
                        "5",
                        "-",
                    ],
                    capture_output=True,
                    timeout=4.0,
                    check=False,
                )
                if res.returncode == 0 and res.stdout.startswith(b"\xff\xd8\xff"):
                    raw = res.stdout
            if not raw or len(raw) > 3_500_000:
                return ""
            mime = "image/png" if raw.startswith(b"\x89PNG") else "image/jpeg"
            uri = f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}"
            with self._lock:
                self._photo_uri_cache = (str(chosen), mtime, uri)
            return uri
        except (OSError, subprocess.SubprocessError):
            return ""

    def get_now_playing_viz(self) -> str:
        """O(1) minneoppslag av aktiv TV-visningsmodus uten disk-, bilde- eller nettverks-I/O."""
        with self._lock:
            return str(self._cfg.get("now_playing_viz") or "cover")

    def get_effective_night_dim_opacity(self) -> float:
        """Beregner aktiv kveldsdimming (0.0 på dagtid, ~0.46 kl. 22:00–06:30 i auto-modus eller 0.50 i på-modus)."""
        with self._lock:
            mode = str(self._cfg.get("night_dim_mode") or "auto").strip().lower()
        if mode == "on":
            return 0.50
        if mode == "off":
            return 0.0
        now_t = dt.datetime.now().time()
        if now_t >= dt.time(22, 0) or now_t < dt.time(6, 30):
            return 0.46
        return 0.0

    def get_auto_cec_standby_min(self) -> int:
        with self._lock:
            return max(0, int(self._cfg.get("auto_cec_standby_min", 20)))

    def get_hud_overlay_bundle(self) -> dict[str, Any]:
        """Samlet, ikke-blokkerende pakke som sendes rett inn i hdmi_hud.build_conference_hud_svg."""
        with self._lock:
            np_viz = str(self._cfg.get("now_playing_viz") or "cover")
            tv_lyr = bool(self._cfg.get("tv_lyrics_enabled", True))
            nd_mode = str(self._cfg.get("night_dim_mode") or "auto")
        return {
            "weather": self.get_weather_snapshot(force=False),
            "calendar": self.get_calendar_snapshot(force=False),
            "photo_data_uri": self.get_active_photo_data_uri(),
            "now_playing_viz": np_viz,
            "tv_lyrics_enabled": tv_lyr,
            "night_dim_mode": nd_mode,
            "night_dim_opacity": self.get_effective_night_dim_opacity(),
        }

    def status(self, include_locations: bool = False, refresh_network: bool = False) -> dict[str, Any]:
        uploaded = self.list_uploaded_photos()
        usb_count = len(self._discover_usb_photos())
        with self._lock:
            cfg_copy = dict(self._cfg)
            cal_err = self._calendar_last_err
            cached_w = dict(self._weather_data) if (cfg_copy.get("weather_enabled") and isinstance(self._weather_data, dict)) else None
            cached_c = dict(self._calendar_data) if (cfg_copy.get("calendar_enabled") and isinstance(self._calendar_data, dict)) else None

        weather_snap = self.get_weather_snapshot(force=False) if refresh_network else cached_w
        calendar_snap = self.get_calendar_snapshot(force=False) if refresh_network else cached_c

        out: dict[str, Any] = {
            "config": cfg_copy,
            "weather": weather_snap,
            "calendar": calendar_snap,
            "calendar_error": cal_err,
            "photos": {
                "uploaded": uploaded,
                "uploaded_count": len(uploaded),
                "max_uploaded": _MAX_UPLOADED_PHOTOS,
                "usb_count": usb_count,
            },
        }
        if include_locations:
            out["locations"] = list(NORWEGIAN_LOCATIONS)
        return out

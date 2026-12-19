"""Møteroms-velkomstskjerm (Standby HUD) og 100 % selvhostet QR-kodegenerator (ISO/IEC 18004) uten eksterne pakker."""

from __future__ import annotations

import base64
import datetime as dt
import html
import math
import os
import re
import shutil
import subprocess
import textwrap
from pathlib import Path
from typing import Any

from hostd.tv_widgets import render_weather_icon_svg

_HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")

_SOURCE_META: dict[str, tuple[str, str]] = {
    "radio": ("NETTRADIO • DIREKTE", "#f59e0b"),
    "podcast": ("PODKAST", "#a855f7"),
    "library": ("LOKALT HI-FI BIBLIOTEK", "#10b981"),
    "airplay": ("AIRPLAY 2", "#38bdf8"),
    "spotify": ("SPOTIFY CONNECT", "#22c55e"),
    "bluetooth": ("BLUETOOTH AUDIO", "#3b82f6"),
    "line_in": ("PLATESPILLER • LINE-IN", "#f59e0b"),
    "cd": ("CD-SPILLER • 16-BIT", "#38bdf8"),
    "dab_fm": ("DAB+ / FM • OFFLINE", "#10b981"),
    "nas": ("NAS HI-FI • FLAC", "#a78bfa"),
    "alarm": ("VEKKERKLOKKE", "#f97316"),
}

DEFAULT_CONFERENCE_TEXTS: dict[str, str] = {
    "hud_eyebrow": "",
    "hud_heading": "Del skjerm til TV",
    "hud_airplay_title": "Mac, iPhone & iPad",
    "hud_airplay_line": "AirPlay / Skjermdublering → «{room}»",
    "hud_miracast_title": "Windows & Linux",
    "hud_miracast_line": "Win + K / Trådløse skjermer → «{room}»",
    "hud_browser_title": "Nettleser",
    "hud_browser_line": "{url}",
    "hud_wifi_label": "1. Wi-Fi + Internett",
    "hud_cast_label": "2. Del i nettleser",
    "hud_pin_label": "ROM-KODE",
    "hud_footer": "",
    "cast_heading": "Del skjerm og lyd",
    "cast_sub": "",
    "cast_pin_label": "Rom-kode (4 siffer)",
    "cast_name_label": "Navn (valgfritt)",
    "cast_name_ph": "F.eks. Ola",
    "cast_start_btn": "Del skjerm nå",
}

CONFERENCE_TEXT_MAX_LEN: dict[str, int] = {
    "hud_eyebrow": 64,
    "hud_heading": 56,
    "hud_airplay_title": 48,
    "hud_airplay_line": 76,
    "hud_miracast_title": 48,
    "hud_miracast_line": 76,
    "hud_browser_title": 48,
    "hud_browser_line": 76,
    "hud_wifi_label": 32,
    "hud_cast_label": 32,
    "hud_pin_label": 28,
    "hud_footer": 280,
    "cast_heading": 56,
    "cast_sub": 120,
    "cast_pin_label": 40,
    "cast_name_label": 40,
    "cast_name_ph": 40,
    "cast_start_btn": 40,
}


def sanitize_conference_texts(raw: dict[str, Any] | None) -> dict[str, str]:
    """Returnerer fullstendig tekst-ordbok der tom streng ("") er tillatt for å skjule valgfrie felter."""
    merged = dict(DEFAULT_CONFERENCE_TEXTS)
    if not isinstance(raw, dict):
        return merged
    for key, max_len in CONFERENCE_TEXT_MAX_LEN.items():
        if key in raw and raw[key] is not None:
            if key == "hud_footer":
                lines = [
                    " ".join(ln.split())
                    for ln in str(raw[key]).replace("\r\n", "\n").replace("\r", "\n").split("\n")
                ]
                val = "\n".join(ln for ln in lines if ln)[:max_len]
            else:
                val = " ".join(str(raw[key]).replace("\r", " ").replace("\n", " ").split())[:max_len]
            merged[key] = val
    return merged


_NO_WDAYS = ("Mandag", "Tirsdag", "Onsdag", "Torsdag", "Fredag", "Lørdag", "Søndag")
_NO_MONTHS = ("", "jan", "feb", "mar", "apr", "mai", "jun", "jul", "aug", "sep", "okt", "nov", "des")


def _midio_logo_defs_svg() -> str:
    return (
        '<linearGradient id="midioLogoBg" x1="0%" y1="0%" x2="100%" y2="100%">'
        '<stop offset="0%" stop-color="#1a1d28"/>'
        '<stop offset="100%" stop-color="#06070b"/>'
        "</linearGradient>"
        '<linearGradient id="midioLogoAcc" x1="0%" y1="0%" x2="100%" y2="100%">'
        '<stop offset="0%" stop-color="#fcd34d"/>'
        '<stop offset="50%" stop-color="#f59e0b"/>'
        '<stop offset="100%" stop-color="#ea580c"/>'
        "</linearGradient>"
    )


def _render_midio_logo_svg_group(x: int, y: int, size: int = 64) -> str:
    """Tegner den offisielle vektoriserte Midio-logoen (fra midio-icon.svg) i ønsket pikselstørrelse."""
    scale = float(size) / 512.0
    return (
        f'<g transform="translate({x},{y}) scale({scale:.6f})">'
        '<rect width="512" height="512" rx="116" fill="url(#midioLogoBg)"/>'
        '<rect x="8" y="8" width="496" height="496" rx="108" fill="none" stroke="#f59e0b" stroke-opacity="0.38" stroke-width="6"/>'
        '<path d="M 88 264 H 142 L 194 136 L 274 376 L 342 192 L 386 264 H 424" '
        'fill="none" stroke="url(#midioLogoAcc)" stroke-width="38" stroke-linecap="round" stroke-linejoin="round"/>'
        "</g>"
    )


def _fmt_hud_text(template: str, room_raw: str, url_raw: str, max_len: int = 84) -> str:
    if not template:
        return ""
    expanded = template.replace("{room}", room_raw).replace("{url}", url_raw).strip()
    return html.escape(expanded[:max_len])

# ISO/IEC 18004 ECC Level L: (version: (total_codewords, ec_codewords_per_block, num_blocks, alignment_centers))
_QR_VERSION_SPECS_L: dict[int, tuple[int, int, int, tuple[int, ...]]] = {
    1: (26, 7, 1, ()),
    2: (44, 10, 1, (6, 18)),
    3: (70, 15, 1, (6, 22)),
    4: (100, 20, 1, (6, 26)),
    5: (134, 26, 1, (6, 30)),
    6: (172, 18, 2, (6, 34)),
}

# Prekalkulerte versjons-BCH-biter (kun nødvendig fra versjon >= 7, så v1-v6 trenger kun 15-bits formatinfo)
# Formatinfo for ECC Level L (01) + Mask 0 ((r + c) % 2 == 0 -> 000), XOR-masket med 101010000010010 = 0x77C4
_FORMAT_BITS_L_MASK0 = 0x77C4


def _gf_init() -> tuple[list[int], list[int]]:
    exp = [0] * 512
    log = [0] * 256
    x = 1
    for i in range(255):
        exp[i] = x
        log[x] = i
        x <<= 1
        if x & 0x100:
            x ^= 0x11D
    for i in range(255, 512):
        exp[i] = exp[i - 255]
    return exp, log


_GF_EXP, _GF_LOG = _gf_init()


def _gf_mul(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    return _GF_EXP[_GF_LOG[a] + _GF_LOG[b]]


def _rs_generator_poly(degree: int) -> list[int]:
    poly = [1]
    for i in range(degree):
        nxt = [0] * (len(poly) + 1)
        root = _GF_EXP[i]
        for j, coeff in enumerate(poly):
            nxt[j] ^= coeff
            nxt[j + 1] ^= _gf_mul(coeff, root)
        poly = nxt
    return poly


def _rs_encode(data: list[int], ec_len: int) -> list[int]:
    gen = _rs_generator_poly(ec_len)
    rem = [0] * ec_len
    for byte in data:
        factor = byte ^ rem[0]
        rem = rem[1:] + [0]
        if factor != 0:
            for j in range(ec_len):
                rem[j] ^= _gf_mul(gen[j + 1], factor)
    return rem


def generate_qr_matrix(text: str) -> list[list[bool]]:
    """Genererer en standard ISO/IEC 18004 QR-matrise (Byte-modus, ECC L, versjon 1–6 opptil 134 bytes)."""
    payload = (text or "https://midio.local/cast").encode("utf-8")[:134]
    ver = 1
    for candidate_v, (tot_cw, ec_cw, blocks, _align) in _QR_VERSION_SPECS_L.items():
        data_cap = tot_cw - (ec_cw * blocks)
        # 4 bit modus + 8 bit lengde + 8*N data <= data_cap * 8
        if 4 + 8 + len(payload) * 8 <= data_cap * 8:
            ver = candidate_v
            break
    else:
        ver = 6
        payload = payload[:134]

    tot_cw, ec_cw, num_blocks, align_centers = _QR_VERSION_SPECS_L[ver]
    data_cw_total = tot_cw - (ec_cw * num_blocks)

    bits: list[int] = [0, 1, 0, 0]  # Byte mode (0100)
    for shift in range(7, -1, -1):
        bits.append((len(payload) >> shift) & 1)
    for b in payload:
        for shift in range(7, -1, -1):
            bits.append((b >> shift) & 1)

    max_bits = data_cw_total * 8
    term = min(4, max_bits - len(bits))
    bits.extend([0] * term)
    while len(bits) % 8 != 0:
        bits.append(0)

    data_bytes: list[int] = []
    for idx in range(0, len(bits), 8):
        val = 0
        for bit in bits[idx : idx + 8]:
            val = (val << 1) | bit
        data_bytes.append(val)

    pad_seq = (0xEC, 0x11)
    p_idx = 0
    while len(data_bytes) < data_cw_total:
        data_bytes.append(pad_seq[p_idx % 2])
        p_idx += 1

    # Del opp i blokker og beregn Reed-Solomon feilretting
    block_size = data_cw_total // num_blocks
    data_blocks: list[list[int]] = []
    ec_blocks: list[list[int]] = []
    offset = 0
    for _ in range(num_blocks):
        blk = data_bytes[offset : offset + block_size]
        offset += block_size
        data_blocks.append(blk)
        ec_blocks.append(_rs_encode(blk, ec_cw))

    interleaved: list[int] = []
    for col in range(block_size):
        for blk in data_blocks:
            interleaved.append(blk[col])
    for col in range(ec_cw):
        for eblk in ec_blocks:
            interleaved.append(eblk[col])

    size = 17 + 4 * ver
    matrix: list[list[bool | None]] = [[None] * size for _ in range(size)]
    reserved: list[list[bool]] = [[False] * size for _ in range(size)]

    def _set_func(r: int, c: int, dark: bool) -> None:
        if 0 <= r < size and 0 <= c < size:
            matrix[r][c] = dark
            reserved[r][c] = True

    def _place_finder(top: int, left: int) -> None:
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                rr, cc = top + dr, left + dc
                if 0 <= rr < size and 0 <= cc < size:
                    in_outer = 0 <= dr <= 6 and 0 <= dc <= 6
                    on_border = dr in (0, 6) or dc in (0, 6)
                    in_core = 2 <= dr <= 4 and 2 <= dc <= 4
                    _set_func(rr, cc, bool(in_outer and (on_border or in_core)))

    _place_finder(0, 0)
    _place_finder(0, size - 7)
    _place_finder(size - 7, 0)

    # Alignment patterns
    if align_centers:
        for ar in align_centers:
            for ac in align_centers:
                if reserved[ar][ac]:
                    continue
                for dr in range(-2, 3):
                    for dc in range(-2, 3):
                        dark = max(abs(dr), abs(dc)) in (0, 2)
                        _set_func(ar + dr, ac + dc, dark)

    # Timing patterns
    for i in range(8, size - 8):
        if not reserved[6][i]:
            _set_func(6, i, i % 2 == 0)
        if not reserved[i][6]:
            _set_func(i, 6, i % 2 == 0)

    # Dark module + reserver formatinfo-celler
    _set_func(4 * ver + 9, 8, True)
    for i in range(9):
        if not reserved[8][i]:
            reserved[8][i] = True
        if not reserved[i][8]:
            reserved[i][8] = True
    for i in range(8):
        reserved[8][size - 1 - i] = True
        reserved[size - 1 - i][8] = True

    # Fyll inn databit i sikksakk fra nederst til høyre
    stream_bits: list[int] = []
    for cw in interleaved:
        for shift in range(7, -1, -1):
            stream_bits.append((cw >> shift) & 1)
    # Remainder-bits (v2..v6 = 7 nullbiter)
    if 2 <= ver <= 6:
        stream_bits.extend([0] * 7)

    bit_idx = 0
    upward = True
    col = size - 1
    while col > 0:
        if col == 6:
            col -= 1
        row_iter = range(size - 1, -1, -1) if upward else range(size)
        for r in row_iter:
            for dc in (0, -1):
                c = col + dc
                if not reserved[r][c]:
                    bit = stream_bits[bit_idx] if bit_idx < len(stream_bits) else 0
                    bit_idx += 1
                    # Mask 0: inverter hvis (r + c) % 2 == 0
                    if (r + c) % 2 == 0:
                        bit ^= 1
                    matrix[r][c] = bool(bit)
        upward = not upward
        col -= 2

    # Skriv 15-bits formatinformasjon (ECC L + Mask 0 = 0x77C4)
    # Bit 14 er MSB, bit 0 er LSB
    fmt_bits = [(_FORMAT_BITS_L_MASK0 >> i) & 1 for i in range(15)]
    # Rundt øvre venstre finder
    tl_coords = [
        (8, 0), (8, 1), (8, 2), (8, 3), (8, 4), (8, 5), (8, 7), (8, 8),
        (7, 8), (5, 8), (4, 8), (3, 8), (2, 8), (1, 8), (0, 8),
    ]
    for bit_pos, (rr, cc) in enumerate(tl_coords):
        # I ISO 18004 ligger bit 14 på (8,0) og bit 0 på (0,8)
        matrix[rr][cc] = bool(fmt_bits[14 - bit_pos])

    # Delt mellom nedre venstre og øvre høyre
    for i in range(7):
        matrix[size - 1 - i][8] = bool(fmt_bits[14 - i])
    for i in range(8):
        matrix[8][size - 8 + i] = bool(fmt_bits[7 - i])

    return [[bool(cell) for cell in row] for row in matrix]


def render_qr_svg(text: str, size_px: int = 240, quiet_zone: int = 3) -> str:
    """Returnerer et frittstående, skarpt SVG-dokument med QR-kode (null eksterne ressurser)."""
    mat = generate_qr_matrix(text)
    n = len(mat)
    total = n + quiet_zone * 2
    rects: list[str] = []
    for r, row in enumerate(mat):
        for c, dark in enumerate(row):
            if dark:
                rects.append(f"M{c + quiet_zone},{r + quiet_zone}h1v1h-1z")
    path_d = "".join(rects)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {total} {total}" '
        f'width="{int(size_px)}" height="{int(size_px)}" shape-rendering="crispEdges">'
        f'<rect width="{total}" height="{total}" rx="2.2" fill="#ffffff"/>'
        f'<path d="{path_d}" fill="#090a10"/>'
        f"</svg>"
    )


def render_qr_svg_group(text: str, x: int, y: int, box_px: int = 248, quiet_zone: int = 3) -> str:
    """Returnerer en innebygd <g>-gruppe for direkte bruk inne i 1080p HDMI-velkomstskjermen."""
    mat = generate_qr_matrix(text)
    n = len(mat)
    total = n + quiet_zone * 2
    scale = box_px / float(total)
    rects: list[str] = []
    for r, row in enumerate(mat):
        for c, dark in enumerate(row):
            if dark:
                rects.append(f"M{c + quiet_zone},{r + quiet_zone}h1v1h-1z")
    path_d = "".join(rects)
    return (
        f'<g transform="translate({x},{y}) scale({scale:.4f})" shape-rendering="crispEdges">'
        f'<rect width="{total}" height="{total}" rx="1.6" fill="#ffffff"/>'
        f'<path d="{path_d}" fill="#090a10"/>'
        f"</g>"
    )


def _wrap_announcement_lines(raw_footer: str, room_raw: str, disp_url_raw: str, max_lines: int = 4) -> list[str]:
    text = (raw_footer or "").replace("{room}", room_raw).replace("{url}", disp_url_raw).strip()
    if not text:
        return []
    out: list[str] = []
    for para in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        cleaned = " ".join(para.split())
        if not cleaned:
            continue
        wrapped = textwrap.wrap(cleaned, width=58) or [cleaned[:58]]
        for w in wrapped:
            out.append(w)
            if len(out) >= max_lines:
                return out
    return out


def _embed_qr_card_svg(payload: str, x: int, y: int, outer_px: int, radius: int = 24) -> str:
    safe_p = html.escape(str(payload or ""))
    pad = max(8, int(round(outer_px * 0.045)))
    inner_px = max(40, outer_px - pad * 2)
    qr_inner = render_qr_svg_group(str(payload or ""), x=x + pad, y=y + pad, box_px=inner_px, quiet_zone=2)
    return (
        f'<g data-qr="{safe_p}">'
        f'<rect x="{x}" y="{y}" width="{outer_px}" height="{outer_px}" rx="{radius}" fill="#ffffff"/>'
        f"{qr_inner}"
        f"</g>"
    )


def _render_weather_pill_svg(weather_info: dict[str, Any] | None, x: int = 620, y: int = 78) -> str:
    if not isinstance(weather_info, dict) or weather_info.get("temp_c") is None:
        return ""
    temp_str = f"{weather_info['temp_c']}°"
    place = str(weather_info.get("place") or "Yr").strip()[:20]
    summary = str(weather_info.get("summary") or "").strip()[:22]
    kind = str(weather_info.get("icon_kind") or "partly")
    label = f"{place} · {summary}" if summary else place
    pill_w = min(312, max(210, 108 + len(label) * 9))
    return (
        f"<g>"
        f'<rect x="{x}" y="{y}" width="{pill_w}" height="52" rx="26" fill="#101829" fill-opacity="0.88" stroke="#38bdf8" stroke-opacity="0.35" stroke-width="1.4"/>'
        f"{render_weather_icon_svg(kind, x + 12, y + 7, 36)}"
        f'<text x="{x + 54}" y="{y + 24}" fill="#f8fafc" font-family="DejaVu Sans, Liberation Sans, sans-serif" font-size="18" font-weight="800">{html.escape(temp_str)}</text>'
        f'<text x="{x + 54}" y="{y + 42}" fill="#94a3b8" font-family="DejaVu Sans, Liberation Sans, sans-serif" font-size="13" font-weight="600">{html.escape(label)}</text>'
        f"</g>"
    )


def _render_np_calendar_pill_svg(calendar_info: dict[str, Any] | None, x: int = 604, y: int = 79) -> str:
    """Kompakt kalenderpille i topplinjen på «Spiller nå»-skjermen når en iCal-kalender har avtaler."""
    if not isinstance(calendar_info, dict) or not calendar_info.get("badge"):
        return ""
    if int(calendar_info.get("events_count") or 0) <= 0 and not calendar_info.get("busy"):
        return ""
    busy = bool(calendar_info.get("busy"))
    badge = str(calendar_info.get("badge") or "KALENDER").strip()[:20]
    headline = str(calendar_info.get("headline") or "").strip()[:36]
    bg_col = "#2a1018" if busy else "#0c1b22"
    stroke_col = "#fb7185" if busy else "#34d399"
    dot_col = "#f43f5e" if busy else "#34d399"
    txt_col = "#fda4af" if busy else "#6ee7b7"
    pill_w = min(532, max(250, 74 + max(len(badge) * 9, len(headline) * 8)))
    return (
        "<g>"
        f'<rect x="{x}" y="{y}" width="{pill_w}" height="52" rx="26" fill="{bg_col}" fill-opacity="0.88" stroke="{stroke_col}" stroke-opacity="0.42" stroke-width="1.4"/>'
        f'<circle cx="{x + 22}" cy="{y + 26}" r="5.5" fill="{dot_col}"/>'
        f'<text x="{x + 38}" y="{y + 22}" fill="{txt_col}" font-family="DejaVu Sans Mono, monospace" font-size="13" font-weight="800">{html.escape(badge)}</text>'
        f'<text x="{x + 38}" y="{y + 41}" fill="#e2e8f0" font-family="DejaVu Sans, sans-serif" font-size="14" font-weight="600">{html.escape(headline)}</text>'
        "</g>"
    )


def _render_calendar_pill_svg(calendar_info: dict[str, Any] | None, y_pos: int = 282) -> str:
    if not isinstance(calendar_info, dict) or not calendar_info.get("badge"):
        return ""
    busy = bool(calendar_info.get("busy"))
    badge = str(calendar_info.get("badge") or "KALENDER").strip()[:24]
    headline = str(calendar_info.get("headline") or "").strip()[:64]
    bg_col = "#3b1219" if busy else "#063b2d"
    stroke_col = "#fb7185" if busy else "#34d399"
    dot_col = "#f43f5e" if busy else "#34d399"
    txt_col = "#fecdd3" if busy else "#a7f3d0"
    return (
        f"<g>"
        f'<rect x="96" y="{y_pos}" width="760" height="44" rx="16" fill="{bg_col}" fill-opacity="0.78" stroke="{stroke_col}" stroke-opacity="0.48" stroke-width="1.3"/>'
        f'<circle cx="120" cy="{y_pos + 22}" r="5.5" fill="{dot_col}"/>'
        f'<text x="136" y="{y_pos + 28}" fill="{txt_col}" font-family="DejaVu Sans, Liberation Sans, sans-serif" font-size="16" font-weight="800">{html.escape(badge)}</text>'
        f'<text x="{154 + len(badge) * 10}" y="{y_pos + 28}" fill="#e2e8f0" font-family="DejaVu Sans, Liberation Sans, sans-serif" font-size="16" font-weight="600">{html.escape(headline)}</text>'
        f"</g>"
    )


def _render_agenda_card_svg(calendar_info: dict[str, Any], x: int, y: int, w: int, h: int) -> str:
    upcoming = calendar_info.get("upcoming") if isinstance(calendar_info.get("upcoming"), list) else []
    if not upcoming:
        return ""
    cal_title = str(calendar_info.get("calendar_name") or "KALENDER").strip().upper()[:22]
    max_title_chars = 24 if w < 450 else 52
    rows_svg: list[str] = []
    for idx, ev in enumerate(upcoming[:5]):
        if not isinstance(ev, dict):
            continue
        ry = y + 58 + idx * 41
        day_lbl = str(ev.get("day_label") or "")[:10]
        time_lbl = str(ev.get("time_label") or "")[:13]
        summ = str(ev.get("summary") or "")[:max_title_chars]
        if ev.get("busy"):
            b_bg, b_fg = "#4c0519", "#fda4af"
        elif ev.get("is_today"):
            b_bg, b_fg = "#064e3b", "#6ee7b7"
        elif ev.get("is_tomorrow"):
            b_bg, b_fg = "#451a03", "#fcd34d"
        else:
            b_bg, b_fg = "#172554", "#93c5fd"
        rows_svg.append(
            f'<rect x="{x + 14}" y="{ry - 15}" width="84" height="24" rx="8" fill="{b_bg}"/>'
            f'<text x="{x + 56}" y="{ry + 1}" text-anchor="middle" fill="{b_fg}" font-family="DejaVu Sans Mono, monospace" font-size="11" font-weight="800">{html.escape(day_lbl)}</text>'
            f'<text x="{x + 106}" y="{ry + 1}" fill="#94a3b8" font-family="DejaVu Sans Mono, monospace" font-size="12" font-weight="700">{html.escape(time_lbl)}</text>'
            f'<text x="{x + (200 if w >= 450 else 106)}" y="{ry + (1 if w >= 450 else 17)}" fill="#f1f5f9" font-family="DejaVu Sans, sans-serif" font-size="{14 if w >= 450 else 13}" font-weight="600">{html.escape(summ)}</text>'
        )
        if w < 450:
            # Kompakt 2-linjers rad ved delt bredde (vis inntil 4 rader rent)
            if idx >= 3:
                break
    if w < 450:
        # Juster radhøyde litt romsligere for 4 rader ved delt visning
        rows_svg = []
        for idx, ev in enumerate(upcoming[:4]):
            if not isinstance(ev, dict):
                continue
            ry = y + 58 + idx * 51
            day_lbl = str(ev.get("day_label") or "")[:10]
            time_lbl = str(ev.get("time_label") or "")[:13]
            summ = str(ev.get("summary") or "")[:28]
            if ev.get("busy"):
                b_bg, b_fg = "#4c0519", "#fda4af"
            elif ev.get("is_today"):
                b_bg, b_fg = "#064e3b", "#6ee7b7"
            elif ev.get("is_tomorrow"):
                b_bg, b_fg = "#451a03", "#fcd34d"
            else:
                b_bg, b_fg = "#172554", "#93c5fd"
            rows_svg.append(
                f'<rect x="{x + 14}" y="{ry - 14}" width="82" height="22" rx="7" fill="{b_bg}"/>'
                f'<text x="{x + 55}" y="{ry + 1}" text-anchor="middle" fill="{b_fg}" font-family="DejaVu Sans Mono, monospace" font-size="10.5" font-weight="800">{html.escape(day_lbl)}</text>'
                f'<text x="{x + 104}" y="{ry + 1}" fill="#94a3b8" font-family="DejaVu Sans Mono, monospace" font-size="11.5" font-weight="700">{html.escape(time_lbl)}</text>'
                f'<text x="{x + 16}" y="{ry + 21}" fill="#f1f5f9" font-family="DejaVu Sans, sans-serif" font-size="14" font-weight="700">{html.escape(summ)}</text>'
            )

    return (
        "<g>"
        f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="24" fill="#101625" fill-opacity="0.90" stroke="#34d399" stroke-opacity="0.32" stroke-width="1.4"/>'
        f'<text x="{x + 18}" y="{y + 28}" fill="#6ee7b7" font-family="DejaVu Sans Mono, monospace" font-size="13" font-weight="800" letter-spacing="1.4">📅 {html.escape(cal_title)} · NESTE AVTALER</text>'
        f'{"".join(rows_svg)}'
        "</g>"
    )


def _render_yr_12h_graph_card_svg(weather_info: dict[str, Any], x: int, y: int, w: int, h: int) -> str:
    hourly = weather_info.get("hourly") if isinstance(weather_info.get("hourly"), list) else []
    if len(hourly) < 4:
        return ""
    pts_data = [p for p in hourly[:12] if isinstance(p, dict)]
    if len(pts_data) < 4:
        return ""
    place = str(weather_info.get("place") or "Yr").strip().upper()[:18]
    temps = [float(p.get("temp_c", 0.0)) for p in pts_data]
    precs = [max(0.0, float(p.get("precip_mm", 0.0))) for p in pts_data]
    t_min = min(temps)
    t_max = max(temps)
    span_t = max(3.0, (t_max - t_min) + 1.6)
    base_t = t_min - 0.8
    max_p = max(2.5, max(precs) * 1.25)

    gx = x + 22
    gy = y + 54
    gw = w - 44
    gh = h - 92
    n_p = len(pts_data)
    step_x = gw / float(max(1, n_p - 1))

    bars_and_lbls: list[str] = []
    line_coords: list[tuple[float, float]] = []
    bar_w = max(8, int(gw / n_p) - 6)
    for i, pt in enumerate(pts_data):
        px = gx + i * step_x
        py = gy + gh - ((temps[i] - base_t) / span_t) * gh
        line_coords.append((px, py))
        if precs[i] > 0.04:
            bh = max(4, int((precs[i] / max_p) * (gh * 0.62)))
            bx = int(px - bar_w / 2)
            bars_and_lbls.append(
                f'<rect x="{bx}" y="{gy + gh - bh}" width="{bar_w}" height="{bh}" rx="3" fill="#38bdf8" fill-opacity="0.45"/>'
            )
        if i % 2 == 0 or i == n_p - 1:
            hr_s = str(pt.get("hour") or "")[:2]
            bars_and_lbls.append(
                f'<text x="{px:.1f}" y="{gy + gh + 22}" text-anchor="middle" fill="#94a3b8" font-family="DejaVu Sans Mono, monospace" font-size="11.5" font-weight="700">{html.escape(hr_s)}</text>'
            )
        if i in {0, n_p // 2, n_p - 1}:
            bars_and_lbls.append(
                f'<circle cx="{px:.1f}" cy="{py:.1f}" r="3.5" fill="#fbbf24"/>'
                f'<text x="{px:.1f}" y="{max(y + 44, py - 9):.1f}" text-anchor="middle" fill="#fef3c7" font-family="DejaVu Sans Mono, monospace" font-size="12" font-weight="800">{temps[i]:.0f}°</text>'
            )

    poly_str = " ".join(f"{cx:.1f},{cy:.1f}" for cx, cy in line_coords)
    area_str = f"{line_coords[0][0]:.1f},{gy + gh:.1f} {poly_str} {line_coords[-1][0]:.1f},{gy + gh:.1f}"
    tot_mm = sum(precs)
    mm_badge = f"{tot_mm:.1f} mm" if tot_mm >= 0.1 else "Opphold"

    return (
        "<g>"
        "<defs>"
        '<linearGradient id="yr12Area" x1="0" y1="0" x2="0" y2="1">'
        '<stop offset="0%" stop-color="#f59e0b" stop-opacity="0.28"/>'
        '<stop offset="100%" stop-color="#f59e0b" stop-opacity="0.01"/>'
        "</linearGradient>"
        "</defs>"
        f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="24" fill="#101625" fill-opacity="0.90" stroke="#38bdf8" stroke-opacity="0.32" stroke-width="1.4"/>'
        f'<text x="{x + 18}" y="{y + 28}" fill="#7dd3fc" font-family="DejaVu Sans Mono, monospace" font-size="13" font-weight="800" letter-spacing="1.3">YR 12T · {html.escape(place)}</text>'
        f'<text x="{x + w - 18}" y="{y + 28}" text-anchor="end" fill="#cbd5e1" font-family="DejaVu Sans Mono, monospace" font-size="12" font-weight="700">{t_min:.0f}°..{t_max:.0f}° · {mm_badge}</text>'
        f'<line x1="{gx}" y1="{gy + gh}" x2="{gx + gw}" y2="{gy + gh}" stroke="rgba(148,163,184,0.18)" stroke-width="1"/>'
        f'<polygon points="{area_str}" fill="url(#yr12Area)"/>'
        f'{"".join(bars_and_lbls)}'
        f'<polyline points="{poly_str}" fill="none" stroke="#fbbf24" stroke-width="3.0" stroke-linecap="round" stroke-linejoin="round"/>'
        "</g>"
    )


def _render_dashboard_agenda_and_yr_svg(
    calendar_info: dict[str, Any] | None,
    weather_info: dict[str, Any] | None,
    x: int = 96,
    y: int = 606,
    total_w: int = 760,
    h: int = 264,
) -> str:
    has_cal = bool(isinstance(calendar_info, dict) and calendar_info.get("upcoming"))
    has_yr = bool(isinstance(weather_info, dict) and isinstance(weather_info.get("hourly"), list) and len(weather_info["hourly"]) >= 4)
    if has_cal and has_yr:
        half_w = (total_w - 16) // 2
        return _render_agenda_card_svg(calendar_info or {}, x, y, half_w, h) + _render_yr_12h_graph_card_svg(
            weather_info or {}, x + half_w + 16, y, half_w, h
        )
    if has_cal:
        return _render_agenda_card_svg(calendar_info or {}, x, y, total_w, h)
    if has_yr:
        return _render_yr_12h_graph_card_svg(weather_info or {}, x, y, total_w, h)
    return ""


def _render_announcement_banner_svg(announcement: dict[str, Any] | None) -> str:
    if not isinstance(announcement, dict) or not str(announcement.get("message") or "").strip():
        return ""
    title = str(announcement.get("title") or "KUNNGJØRING").strip().upper()[:36]
    msg = str(announcement.get("message") or "").strip()[:84]
    lines = _wrap_svg_lines(msg, max_chars=38, max_lines=2)
    box_w = 1040
    box_h = 168 if len(lines) == 1 else 212
    bx = (1920 - box_w) // 2
    by = 128
    txt_svg = "".join(
        f'<text x="960" y="{by + 114 + i * 48}" text-anchor="middle" fill="#ffffff" font-family="DejaVu Sans, sans-serif" font-size="38" font-weight="800">{html.escape(ln)}</text>'
        for i, ln in enumerate(lines)
    )
    return (
        "<g>"
        f'<rect x="{bx}" y="{by}" width="{box_w}" height="{box_h}" rx="32" fill="#090d18" fill-opacity="0.96" stroke="#f59e0b" stroke-width="3.2"/>'
        f'<rect x="{bx + 360}" y="{by + 20}" width="320" height="34" rx="17" fill="#f59e0b" fill-opacity="0.20"/>'
        f'<text x="960" y="{by + 43}" text-anchor="middle" fill="#fbbf24" font-family="DejaVu Sans Mono, monospace" font-size="16" font-weight="800" letter-spacing="2.2">🔔 {html.escape(title)}</text>'
        f"{txt_svg}"
        "</g>"
    )


def _render_channel_strip_svg(channel_strip: dict[str, Any] | None) -> str:
    """Tegner visuell HDMI-CEC favorittkanal-velger nederst på TV-en når brukeren trykker på TV-fjernkontrollen."""
    if not isinstance(channel_strip, dict):
        return ""
    items = channel_strip.get("items")
    if not isinstance(items, list) or not items:
        return ""
    sel_idx = max(0, min(len(items) - 1, int(channel_strip.get("selected_index") or 0)))
    # Vis inntil 5 kort sentrert rundt valgt kanal
    total = len(items)
    win = min(5, total)
    start = max(0, min(total - win, sel_idx - (win // 2)))
    visible = items[start : start + win]

    card_w = 324
    gap = 18
    row_w = win * card_w + (win - 1) * gap
    x0 = (1920 - row_w) // 2
    cards_svg: list[str] = []
    for i, st in enumerate(visible):
        abs_i = start + i
        is_sel = abs_i == sel_idx
        cx = x0 + i * (card_w + gap)
        name = html.escape(str(st.get("name") or "Kanal")[:24])
        sub = html.escape(str(st.get("region") or st.get("category") or "Favoritt").upper()[:22])
        fill = "#1e160a" if is_sel else "#0d1322"
        stroke = "#fbbf24" if is_sel else "#334155"
        sw = "2.8" if is_sel else "1.4"
        num_fill = "#f59e0b" if is_sel else "#1e293b"
        num_txt = "#090a10" if is_sel else "#cbd5e1"
        badge_txt = html.escape(str(st.get("badge") or (abs_i + 1))[:3])
        cards_svg.append(
            f"<g>"
            f'<rect x="{cx}" y="904" width="{card_w}" height="104" rx="22" fill="{fill}" stroke="{stroke}" stroke-width="{sw}"/>'
            f'<rect x="{cx + 16}" y="924" width="44" height="44" rx="13" fill="{num_fill}"/>'
            f'<text x="{cx + 38}" y="953" text-anchor="middle" fill="{num_txt}" font-family="DejaVu Sans Mono, monospace" font-size="19" font-weight="900">{badge_txt}</text>'
            f'<text x="{cx + 74}" y="948" fill="#ffffff" font-family="DejaVu Sans, Liberation Sans, sans-serif" font-size="21" font-weight="800">{name}</text>'
            f'<text x="{cx + 74}" y="974" fill="#94a3b8" font-family="DejaVu Sans, Liberation Sans, sans-serif" font-size="13" font-weight="700" letter-spacing="1.1">{sub}</text>'
            f"</g>"
        )

    hint = html.escape(str(channel_strip.get("hint") or "TV-FJERNKONTROLL · VELG MED PILTASTER + OK ELLER CH±"))
    return (
        '<g data-hud-overlay="cec-channel-strip">'
        '<rect x="72" y="852" width="1776" height="176" rx="30" fill="#060810" fill-opacity="0.94" stroke="#f59e0b" stroke-opacity="0.52" stroke-width="2"/>'
        f'<text x="960" y="885" text-anchor="middle" fill="#fcd34d" font-family="DejaVu Sans, Liberation Sans, sans-serif" font-size="15" font-weight="800" letter-spacing="2.0">{hint}</text>'
        f'{"".join(cards_svg)}'
        "</g>"
    )


def build_channel_strip_band_svg(channel_strip: dict[str, Any] | None) -> str:
    """Bygger frittstående SVG kun for stripe-båndet (y=844..1040) for <30 ms in-process fb0-opptegning."""
    inner = _render_channel_strip_svg(channel_strip)
    if not inner:
        return ""
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" width="1920" height="196" viewBox="0 844 1920 196">'
        '<rect x="0" y="844" width="1920" height="196" fill="#060810"/>'
        f"{inner}"
        "</svg>"
    )


def build_conference_hud_svg(
    room_name: str,
    cast_url: str,
    pin_code: str,
    require_pin: bool,
    lan_ip: str = "",
    hostname_local: str = "midio.local",
    ble_active: bool = True,
    mice_active: bool = True,
    uxplay_active: bool = True,
    now_playing_text: str = "",
    low_res: bool = False,
    target_w: int = 0,
    target_h: int = 0,
    custom_texts: dict[str, Any] | None = None,
    hotspot_active: bool = False,
    hotspot_ssid: str = "",
    hotspot_password: str = "",
    hotspot_qr_payload: str = "",
    hotspot_band_label: str = "",
    cast_display_url: str = "",
    hotspot_open: bool = False,
    weather_info: dict[str, Any] | None = None,
    calendar_info: dict[str, Any] | None = None,
    photo_data_uri: str = "",
    channel_strip: dict[str, Any] | None = None,
    jukebox_info: dict[str, Any] | None = None,
    night_dim_opacity: float = 0.0,
    announcement_banner: dict[str, Any] | None = None,
) -> str:
    """Bygger «Nordisk Fokus» OLED-sikret 1080p/720p Møteroms-velkomstskjerm med Midio-logo på HDMI."""
    now = dt.datetime.now()
    clock_date_str = f"{now.strftime('%H:%M')}  ·  {_NO_WDAYS[now.weekday()]} {now.day}. {_NO_MONTHS[now.month]}"

    # Subtil pikselforskyvning hvert minutt for å beskytte TV/OLED-paneler mot innbrenning
    shift_x, shift_y = compute_oled_pixel_shift(now)

    host_clean = (hostname_local or "midio.local").strip()[:64] or "midio.local"
    room_raw = (room_name or "Midio TV").strip()[:48] or "Midio TV"
    url_raw = (cast_url or f"https://{host_clean}/cast").strip()[:96]
    disp_url_raw = (cast_display_url or url_raw.replace("https://", "").replace("http://", "")).strip()[:44]

    safe_room = html.escape(room_raw)
    safe_disp_url = html.escape(disp_url_raw)
    safe_full_url = html.escape(url_raw)
    clean_pin = "".join(ch for ch in (pin_code or "") if ch.isdigit())[:4]
    safe_playing = html.escape((now_playing_text or "").strip()[:88])

    if target_w > 0 and target_h > 0:
        out_w, out_h = (1920, 1080) if (target_w > 1920 or target_h > 1080) else (int(target_w), int(target_h))
    else:
        out_w, out_h = (1280, 720) if low_res else (1920, 1080)

    txt = sanitize_conference_texts(custom_texts)

    # Dynamisk fontstørrelse på romnavn og visnings-URL slik at lange navn aldri klippes
    if len(room_raw) <= 14:
        room_fs = 76
    elif len(room_raw) <= 20:
        room_fs = 62
    elif len(room_raw) <= 28:
        room_fs = 50
    else:
        room_fs = 40

    if len(disp_url_raw) <= 16:
        url_fs = 72
    elif len(disp_url_raw) <= 24:
        url_fs = 54
    elif len(disp_url_raw) <= 32:
        url_fs = 43
    else:
        url_fs = 34

    sub_raw = txt["hud_eyebrow"].strip()
    if not sub_raw:
        cand_h = txt["hud_heading"].strip()
        if cand_h and cand_h != "Del skjerm til TV":
            sub_raw = cand_h
        else:
            sub_raw = "Del skjerm og lyd trådløst uten kabler eller app"
    safe_sub = html.escape(sub_raw.replace("{room}", room_raw).replace("{url}", disp_url_raw)[:72])

    # Venstre kolonne: Vis kun aktive innebygde mottakere (AirPlay & Windows/Linux Miracast)
    has_calendar_pill = bool(isinstance(calendar_info, dict) and calendar_info.get("badge"))
    calendar_svg = _render_calendar_pill_svg(calendar_info, y_pos=284) if has_calendar_pill else ""
    weather_svg = _render_weather_pill_svg(weather_info, x=612, y=79)
    strip_svg = _render_channel_strip_svg(channel_strip)
    quick_parts: list[str] = []
    cur_y = 358 if has_calendar_pill else 336
    if uxplay_active or mice_active:
        quick_parts.append(
            f'<text x="96" y="{cur_y}" fill="#94a3b8" font-family="DejaVu Sans, Liberation Sans, sans-serif" '
            f'font-size="16" font-weight="800" letter-spacing="1.8">HURTIGDELING INNEBYGD I ENHETEN</text>'
        )
        cur_y += 22

    if uxplay_active:
        ap_title_raw = txt["hud_airplay_title"].strip() or "Mac, iPhone & iPad"
        ap_line_raw = txt["hud_airplay_line"].strip()
        if ap_line_raw and ap_line_raw != "AirPlay / Skjermdublering → «{room}»":
            ap_line_svg = html.escape(ap_line_raw.replace("{room}", room_raw).replace("{url}", disp_url_raw)[:76])
        else:
            ap_line_svg = (
                f'Åpne <tspan fill="#e2e8f0" font-weight="700">Skjermdublering</tspan> '
                f'og velg <tspan fill="#fbbf24" font-weight="700">«{safe_room}»</tspan>'
            )
        ap_dot = "#34d399" if ble_active else "#fbbf24"
        quick_parts.append(
            f"<g>"
            f'<rect x="96" y="{cur_y}" width="760" height="106" rx="24" fill="#121827" fill-opacity="0.92" stroke="#334155" stroke-opacity="0.6" stroke-width="1.4"/>'
            f'<rect x="122" y="{cur_y + 21}" width="64" height="64" rx="18" fill="#1c2438"/>'
            f'<rect x="137" y="{cur_y + 33}" width="34" height="22" rx="4" fill="none" stroke="#fbbf24" stroke-width="2.6"/>'
            f'<path d="M142 {cur_y + 62} L154 {cur_y + 46} L166 {cur_y + 62} Z" fill="#fbbf24"/>'
            f'<circle cx="177" cy="{cur_y + 30}" r="4.5" fill="{ap_dot}"/>'
            f'<text x="208" y="{cur_y + 46}" fill="#f8fafc" font-family="DejaVu Sans, Liberation Sans, sans-serif" font-size="25" font-weight="700">{html.escape(ap_title_raw[:44])}</text>'
            f'<text x="208" y="{cur_y + 80}" fill="#94a3b8" font-family="DejaVu Sans, Liberation Sans, sans-serif" font-size="21" font-weight="500">{ap_line_svg}</text>'
            f"</g>"
        )
        cur_y += 122

    if mice_active:
        mc_title_raw = txt["hud_miracast_title"].strip() or "Windows & Linux"
        mc_line_raw = txt["hud_miracast_line"].strip()
        if mc_line_raw and mc_line_raw != "Win + K / Trådløse skjermer → «{room}»":
            mc_line_svg = html.escape(mc_line_raw.replace("{room}", room_raw).replace("{url}", disp_url_raw)[:76])
        else:
            mc_line_svg = (
                f'Trykk <tspan fill="#e2e8f0" font-weight="700">Win + K</tspan> '
                f'og velg <tspan fill="#38bdf8" font-weight="700">«{safe_room}»</tspan>'
            )
        quick_parts.append(
            f"<g>"
            f'<rect x="96" y="{cur_y}" width="760" height="106" rx="24" fill="#121827" fill-opacity="0.92" stroke="#334155" stroke-opacity="0.6" stroke-width="1.4"/>'
            f'<rect x="122" y="{cur_y + 21}" width="64" height="64" rx="18" fill="#1c2438"/>'
            f'<rect x="138" y="{cur_y + 37}" width="14" height="14" rx="2" fill="#38bdf8"/>'
            f'<rect x="155" y="{cur_y + 37}" width="14" height="14" rx="2" fill="#38bdf8"/>'
            f'<rect x="138" y="{cur_y + 54}" width="14" height="14" rx="2" fill="#38bdf8"/>'
            f'<rect x="155" y="{cur_y + 54}" width="14" height="14" rx="2" fill="#38bdf8"/>'
            f'<text x="208" y="{cur_y + 46}" fill="#f8fafc" font-family="DejaVu Sans, Liberation Sans, sans-serif" font-size="25" font-weight="700">{html.escape(mc_title_raw[:44])}</text>'
            f'<text x="208" y="{cur_y + 80}" fill="#94a3b8" font-family="DejaVu Sans, Liberation Sans, sans-serif" font-size="21" font-weight="500">{mc_line_svg}</text>'
            f"</g>"
        )
        cur_y += 122

    # Valgfri flerlinjers kunngjøring på venstre side
    ann_lines = _wrap_announcement_lines(txt["hud_footer"], room_raw, disp_url_raw, max_lines=4)
    ann_svg = ""
    if ann_lines:
        ann_y = max(cur_y + 6, 598)
        line_h = 25
        ann_h = max(72, 28 + len(ann_lines) * line_h)
        if ann_y + ann_h > 760:
            ann_y = max(cur_y + 4, 760 - ann_h)
        ann_tspans: list[str] = []
        for idx, ln in enumerate(ann_lines):
            fill_c = "#fef3c7" if idx == 0 else "#d6d3d1"
            fw_c = "700" if idx == 0 else "500"
            fs_c = "19" if idx == 0 else "17"
            ann_tspans.append(
                f'<text x="160" y="{ann_y + 31 + idx * line_h}" fill="{fill_c}" '
                f'font-family="DejaVu Sans, Liberation Sans, sans-serif" font-size="{fs_c}" font-weight="{fw_c}">{html.escape(ln)}</text>'
            )
        ann_svg = (
            f"<g>"
            f'<rect x="96" y="{ann_y}" width="760" height="{ann_h}" rx="20" fill="#1e1b18" stroke="#f59e0b" stroke-opacity="0.55" stroke-width="1.5"/>'
            f'<circle cx="132" cy="{ann_y + 30}" r="13" fill="#f59e0b" fill-opacity="0.22"/>'
            f'<text x="132" y="{ann_y + 36}" text-anchor="middle" fill="#fbbf24" font-family="DejaVu Sans, Liberation Sans, sans-serif" font-size="18" font-weight="800">!</text>'
            f'{"".join(ann_tspans)}'
            f"</g>"
        )

    # Nederst til venstre: Adskilt Gjeste-Wi-Fi (unngår at brukere på vanlig Wi-Fi bytter nett unødvendig)
    ssid_val = hotspot_ssid.strip()
    pw_val = hotspot_password.strip()
    wifi_qr_val = hotspot_qr_payload.strip()
    is_open_hs = bool(hotspot_open or (hotspot_active and ssid_val and not pw_val and "T:nopass" in wifi_qr_val))
    if is_open_hs and ssid_val and not wifi_qr_val:
        escaped_s = "".join("\\" + ch if ch in ("\\", ";", ",", '"', ":") else ch for ch in ssid_val)
        wifi_qr_val = f"WIFI:T:nopass;S:{escaped_s};;"

    show_wifi_qr = bool(hotspot_active and ssid_val and wifi_qr_val)
    if show_wifi_qr:
        raw_w_lbl = txt["hud_wifi_label"].strip()
        if raw_w_lbl in ("", "1. Wi-Fi + Internett", "GJESTE-WI-FI"):
            wifi_eyebrow = "MANGLER DU NETT? GJESTE-WI-FI"
        else:
            wifi_eyebrow = raw_w_lbl[:36].upper()
        if hotspot_band_label:
            wifi_eyebrow = f"{wifi_eyebrow} • {hotspot_band_label[:16].upper()}"
        if is_open_hs:
            pw_badge = (
                '<rect x="276" y="886" width="228" height="36" rx="18" fill="#064e3b"/>'
                '<text x="390" y="910" text-anchor="middle" fill="#6ee7b7" font-family="DejaVu Sans, Liberation Sans, sans-serif" font-size="17" font-weight="700">Åpent – uten passord</text>'
            )
        else:
            pw_txt = html.escape(f"Passord: {pw_val}"[:30])
            pw_w = max(210, min(460, 32 + len(pw_val) * 13 + 96))
            pw_badge = (
                f'<rect x="276" y="886" width="{pw_w}" height="36" rx="18" fill="#451a03"/>'
                f'<text x="{276 + pw_w // 2}" y="910" text-anchor="middle" fill="#fcd34d" font-family="DejaVu Sans Mono, Liberation Mono, monospace" font-size="17" font-weight="700">{pw_txt}</text>'
            )
        wifi_svg = (
            f'<g data-wifi-mode="{"open" if is_open_hs else "wpa"}">'
            '<rect x="96" y="776" width="760" height="172" rx="26" fill="#111828" fill-opacity="0.88" stroke="#334155" stroke-opacity="0.55" stroke-width="1.5"/>'
            f"{_embed_qr_card_svg(wifi_qr_val, 118, 794, 136, radius=14)}"
            f'<text x="276" y="824" fill="#94a3b8" font-family="DejaVu Sans, Liberation Sans, sans-serif" font-size="15" font-weight="800" letter-spacing="1.2">{html.escape(wifi_eyebrow[:48])}</text>'
            f'<text x="276" y="866" fill="#f1f5f9" font-family="DejaVu Sans, Liberation Sans, sans-serif" font-size="29" font-weight="800">{html.escape(ssid_val[:28])}</text>'
            f"{pw_badge}"
            "</g>"
        )
    else:
        lan_hint = f"Lokalnett ({html.escape(lan_ip[:24])})" if lan_ip else "Koble til fra samme Wi-Fi / lokalnett"
        wifi_svg = (
            '<g data-wifi-mode="off">'
            '<rect x="96" y="884" width="520" height="64" rx="20" fill="#111828" fill-opacity="0.7" stroke="#334155" stroke-opacity="0.45" stroke-width="1.2"/>'
            '<circle cx="130" cy="916" r="7" fill="#34d399"/>'
            f'<text x="150" y="923" fill="#94a3b8" font-family="DejaVu Sans, Liberation Sans, sans-serif" font-size="20" font-weight="600">{lan_hint}</text>'
            "</g>"
        )

    playing_svg = ""
    if safe_playing:
        playing_svg = (
            "<g>"
            '<rect x="96" y="966" width="760" height="46" rx="14" fill="#121829" stroke="#334155" stroke-opacity="0.5" stroke-width="1.2"/>'
            '<circle cx="124" cy="989" r="5.5" fill="#f59e0b"/>'
            f'<text x="144" y="996" fill="#cbd5e1" font-family="DejaVu Sans, Liberation Sans, sans-serif" font-size="18" font-weight="600">{safe_playing}</text>'
            "</g>"
        )

    # Høyre hovedkort: Nettleserdeling (visnings-URL + stor hoved-QR + 4 opplyste PIN-bokser)
    raw_c_lbl = txt["hud_cast_label"].strip()
    if raw_c_lbl in ("", "2. Del i nettleser", "DEL I NETTLESER"):
        cast_eyebrow = "DEL SKJERM I NETTLESER"
    else:
        cast_eyebrow = raw_c_lbl[:32].upper()

    raw_b_line = txt["hud_browser_line"].strip()
    is_auto_b_line = (
        not raw_b_line
        or raw_b_line in ("{url}", url_raw, disp_url_raw)
        or raw_b_line.startswith(("https://", "http://"))
        or "/cast" in raw_b_line.lower()
    )
    if not is_auto_b_line:
        cast_helper = html.escape(raw_b_line.replace("{url}", disp_url_raw).replace("{room}", room_raw)[:64])
    else:
        cast_helper = "Åpne adressen på PC/Mac eller skann QR-koden:"

    qr_sep = "&" if "?" in url_raw else "?"
    qr_cast_target = f"{url_raw}{qr_sep}pin={clean_pin}" if (require_pin and len(clean_pin) == 4) else url_raw
    qr_outer = 304 if require_pin else 348
    qr_x = 1384 - (qr_outer // 2)
    qr_y = 326 if require_pin else 346

    pin_section_svg = ""
    if require_pin:
        raw_p_lbl = txt["hud_pin_label"].strip()
        pin_eyebrow = "TAST ROM-KODE" if raw_p_lbl in ("", "ROM-KODE") else raw_p_lbl[:28].upper()
        digits = list(clean_pin) if len(clean_pin) == 4 else ["-", "-", "-", "-"]
        boxes: list[str] = []
        for idx, d_ch in enumerate(digits):
            bx = 1157 + idx * 118
            boxes.append(
                f'<rect x="{bx}" y="756" width="100" height="118" rx="20" fill="#090c14" stroke="#f59e0b" stroke-opacity="0.58" stroke-width="2.2"/>'
                f'<text x="{bx + 50}" y="838" text-anchor="middle" fill="#f8fafc" font-family="DejaVu Sans Mono, Liberation Mono, monospace" font-size="64" font-weight="800">{html.escape(d_ch)}</text>'
            )
        pin_section_svg = (
            '<line x1="1044" y1="674" x2="1724" y2="674" stroke="#334155" stroke-opacity="0.55" stroke-width="1.5"/>'
            f'<text x="1384" y="726" text-anchor="middle" fill="#fbbf24" font-family="DejaVu Sans, Liberation Sans, sans-serif" font-size="18" font-weight="800" letter-spacing="2.4">{html.escape(pin_eyebrow)}</text>'
            f'{"".join(boxes)}'
        )

    jb_on = bool(isinstance(jukebox_info, dict) and jukebox_info.get("enabled"))
    dashboard_svg = (
        _render_dashboard_agenda_and_yr_svg(calendar_info, weather_info, x=96, y=606, total_w=760, h=264)
        if (not show_wifi_qr and not ann_lines and not jb_on)
        else ""
    )
    dim_clamped = max(0.0, min(0.75, float(night_dim_opacity or 0.0)))
    dim_veil_svg = (
        f'<rect x="-320" y="-180" width="2560" height="1440" fill="#000000" fill-opacity="{dim_clamped:.2f}"/>'
        if dim_clamped > 0.02
        else ""
    )
    ann_banner_svg = _render_announcement_banner_svg(announcement_banner)

    xlink_ns = ' xmlns:xlink="http://www.w3.org/1999/xlink"' if photo_data_uri else ""
    photo_bg_svg = ""
    if photo_data_uri:
        photo_bg_svg = (
            f'<image href="{photo_data_uri}" xlink:href="{photo_data_uri}" x="0" y="0" width="1920" height="1080" preserveAspectRatio="xMidYMid slice" opacity="0.46"/>'
            '<rect x="-80" y="-80" width="2080" height="1240" fill="#06070b" fill-opacity="0.54"/>'
        )

    return (
        f'<svg xmlns="http://www.w3.org/2000/svg"{xlink_ns} viewBox="0 0 1920 1080" width="{out_w}" height="{out_h}" '
        f'preserveAspectRatio="xMidYMid meet" data-hud-theme="midio-nordisk-fokus" data-cast-full="{safe_full_url}">'
        "<defs>"
        f"{_midio_logo_defs_svg()}"
        '<linearGradient id="nfBg" x1="0" y1="0" x2="1" y2="1">'
        '<stop offset="0%" stop-color="#06070b"/>'
        '<stop offset="55%" stop-color="#0b101d"/>'
        '<stop offset="100%" stop-color="#070a12"/>'
        "</linearGradient>"
        '<radialGradient id="nfAmberGlow" cx="18%" cy="18%" r="52%">'
        '<stop offset="0%" stop-color="#f59e0b" stop-opacity="0.14"/>'
        '<stop offset="100%" stop-color="#f59e0b" stop-opacity="0"/>'
        "</radialGradient>"
        '<radialGradient id="nfGlow" cx="76%" cy="44%" r="55%">'
        '<stop offset="0%" stop-color="#10b981" stop-opacity="0.12"/>'
        '<stop offset="100%" stop-color="#10b981" stop-opacity="0"/>'
        "</radialGradient>"
        '<linearGradient id="nfCard" x1="0" y1="0" x2="0" y2="1">'
        '<stop offset="0%" stop-color="#131b2e"/>'
        '<stop offset="100%" stop-color="#0d1322"/>'
        "</linearGradient>"
        "</defs>"
        '<rect x="-320" y="-180" width="2560" height="1440" fill="url(#nfBg)"/>'
        f"{photo_bg_svg}"
        '<rect x="-320" y="-180" width="2560" height="1440" fill="url(#nfAmberGlow)"/>'
        '<rect x="-320" y="-180" width="2560" height="1440" fill="url(#nfGlow)"/>'
        f'<g transform="translate({shift_x}, {shift_y})">'
        f"{_render_midio_logo_svg_group(96, 76, 58)}"
        '<rect x="172" y="84" width="188" height="42" rx="21" fill="#064e3b" fill-opacity="0.65" stroke="#10b981" stroke-opacity="0.45" stroke-width="1.4"/>'
        '<circle cx="198" cy="105" r="6.5" fill="#34d399"/>'
        '<text x="216" y="111" fill="#a7f3d0" font-family="DejaVu Sans, Liberation Sans, sans-serif" font-size="17" font-weight="700">Klar til visning</text>'
        f'<text x="380" y="112" fill="#94a3b8" font-family="DejaVu Sans, Liberation Sans, sans-serif" font-size="22" font-weight="600">{html.escape(clock_date_str)}</text>'
        f"{weather_svg}"
        f'<text x="96" y="218" fill="#f8fafc" font-family="DejaVu Sans, Liberation Sans, sans-serif" font-size="{room_fs}" font-weight="800">{safe_room}</text>'
        f'<text x="96" y="262" fill="#94a3b8" font-family="DejaVu Sans, Liberation Sans, sans-serif" font-size="25" font-weight="500">{safe_sub}</text>'
        f"{calendar_svg}"
        f'{"".join(quick_parts)}'
        f"{ann_svg}"
        f"{dashboard_svg}"
        f"{wifi_svg}"
        f"{playing_svg}"
        '<rect x="944" y="84" width="880" height="864" rx="38" fill="url(#nfCard)" fill-opacity="0.92" stroke="#f59e0b" stroke-opacity="0.36" stroke-width="2.2"/>'
        '<rect x="1214" y="124" width="340" height="40" rx="20" fill="#f59e0b" fill-opacity="0.16"/>'
        f'<text x="1384" y="151" text-anchor="middle" fill="#fcd34d" font-family="DejaVu Sans, Liberation Sans, sans-serif" font-size="17" font-weight="800" letter-spacing="1.6">{html.escape(cast_eyebrow)}</text>'
        f'<text x="1384" y="208" text-anchor="middle" fill="#94a3b8" font-family="DejaVu Sans, Liberation Sans, sans-serif" font-size="22" font-weight="500">{cast_helper}</text>'
        f'<text x="1384" y="288" text-anchor="middle" fill="#ffffff" font-family="DejaVu Sans, Liberation Sans, sans-serif" font-size="{url_fs}" font-weight="900">{safe_disp_url}</text>'
        f"{_embed_qr_card_svg(qr_cast_target, qr_x, qr_y, qr_outer, radius=26)}"
        f"{pin_section_svg}"
        f"{_render_jukebox_qr_card_svg(jukebox_info, x=96, y=756) if (isinstance(jukebox_info, dict) and jukebox_info.get('enabled') and not hotspot_active) else ''}"
        f"{strip_svg}"
        f"{ann_banner_svg}"
        "</g>"
        f"{dim_veil_svg}"
        "</svg>"
    )


def _low_prio_preexec() -> None:
    """Setter laveste CPU-prioritet på HUD-rendering så den aldri forstyrrer sanntids AirPlay-/PipeWire-lyd."""
    try:
        os.nice(19)
    except OSError:
        pass


def _make_ambient_bg_data_uri(image_path: str | Path | None) -> str:
    """Lager en ørliten (24x14, ~500 bytes) myk JPEG-bakgrunn så librsvg får Apple TV-glød uten treg feGaussianBlur."""
    if not image_path or not shutil.which("ffmpeg"):
        return ""
    p = Path(image_path)
    if not p.is_file():
        return ""
    try:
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
                str(p),
                "-vf",
                "scale=24:14:flags=area,gblur=sigma=2.2",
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
            timeout=2.5,
            check=False,
            preexec_fn=_low_prio_preexec,
        )
        if res.returncode == 0 and res.stdout.startswith(b"\xff\xd8\xff") and len(res.stdout) < 16384:
            return f"data:image/jpeg;base64,{base64.b64encode(res.stdout).decode('ascii')}"
    except (OSError, subprocess.SubprocessError):
        pass
    return ""


def _encode_image_as_data_uri(image_path: str | Path | None) -> tuple[str, bool]:
    """Leser en lokal bildefil (JPEG/PNG/WebP/SVG) til base64 data-URI for librsvg. Returnerer (data_uri, is_raster)."""
    if not image_path:
        return "", False
    p = Path(image_path)
    if not p.is_file():
        return "", False
    try:
        raw = p.read_bytes()
    except OSError:
        return "", False
    if not raw or len(raw) > 2_097_152:
        return "", False

    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return f"data:image/png;base64,{base64.b64encode(raw).decode('ascii')}", True
    if raw.startswith(b"\xff\xd8\xff"):
        return f"data:image/jpeg;base64,{base64.b64encode(raw).decode('ascii')}", True
    if len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        # Konverter WebP til PNG via ffmpeg dersom tilgjengelig (100 % gdk-pixbuf/librsvg-kompatibelt på Raspberry Pi)
        if shutil.which("ffmpeg"):
            try:
                res = subprocess.run(
                    [
                        "ffmpeg",
                        "-nostdin",
                        "-hide_banner",
                        "-loglevel",
                        "error",
                        "-i",
                        str(p),
                        "-frames:v",
                        "1",
                        "-f",
                        "image2pipe",
                        "-vcodec",
                        "png",
                        "-",
                    ],
                    capture_output=True,
                    timeout=4.0,
                    check=False,
                )
                if res.returncode == 0 and res.stdout.startswith(b"\x89PNG\r\n\x1a\n"):
                    return f"data:image/png;base64,{base64.b64encode(res.stdout).decode('ascii')}", True
            except (OSError, subprocess.SubprocessError):
                pass
        return f"data:image/webp;base64,{base64.b64encode(raw).decode('ascii')}", True

    head = raw[:512].lstrip()
    if p.suffix.lower() == ".svg" or head.startswith((b"<svg", b"<?xml")):
        return f"data:image/svg+xml;base64,{base64.b64encode(raw).decode('ascii')}", False
    return "", False


def _wrap_svg_lines(text: str, max_chars: int, max_lines: int = 2) -> list[str]:
    cleaned = " ".join((text or "").split())
    if not cleaned:
        return []
    words = cleaned.split(" ")
    lines: list[str] = []
    cur = ""
    for w in words:
        if not cur:
            cur = w
        elif len(cur) + 1 + len(w) <= max_chars:
            cur = f"{cur} {w}"
        else:
            lines.append(cur)
            cur = w
            if len(lines) >= max_lines:
                break
    if cur and len(lines) < max_lines:
        lines.append(cur)

    # Hvis tekst ble kuttet, legg på ellipse på siste linje
    rebuilt = " ".join(lines)
    if len(rebuilt) < len(cleaned) and lines:
        last = lines[-1]
        if len(last) > max_chars - 1:
            last = last[: max(1, max_chars - 1)].rstrip()
        lines[-1] = last.rstrip(".,;:- ") + "…"
    elif lines and len(lines[-1]) > max_chars:
        lines[-1] = lines[-1][: max(1, max_chars - 1)].rstrip() + "…"
    return lines[:max_lines]


def _vu_db_to_angle_deg(vu_db: float) -> float:
    """Ikke-lineær klassisk analog VU-skala (-42..+3 dB -> -46°..+44°) med realistisk utslag rundt -10..+2 VU."""
    v = max(-42.0, min(3.2, float(vu_db)))
    if v <= -20.0:
        return -46.0 + ((v + 42.0) / 22.0) * 14.0
    if v <= -3.0:
        return -32.0 + ((v + 20.0) / 17.0) * 40.0
    if v <= 0.0:
        return 8.0 + ((v + 3.0) / 3.0) * 16.0
    return 24.0 + (v / 3.2) * 20.0


def _render_single_vu_dial_svg(dx: int, dy: int, dw: int, dh: int, ch_label: str, vu_db: float, peak_db: float) -> str:
    cx = dx + dw // 2
    cy = dy + dh + 26
    r_scale = int(dh * 0.96)
    r_needle = int(dh * 0.92)

    def _pt(deg: float, rad: float) -> tuple[float, float]:
        rad_a = math.radians(deg - 90.0)
        return (cx + rad * math.cos(rad_a), cy + rad * math.sin(rad_a))

    # Bue fra -46° til +24° (sort skala) og +24° til +44° (rød +3 dB overstyringsbue)
    sx0, sy0 = _pt(-46.0, r_scale)
    sx1, sy1 = _pt(24.0, r_scale)
    sx2, sy2 = _pt(44.0, r_scale)

    ticks_svg: list[str] = []
    for db_mark, label in ((-35, ""), (-20, "-20"), (-10, "-10"), (-7, "-7"), (-5, "-5"), (-3, "-3"), (0, "0"), (1.5, ""), (3, "+3")):
        ang = _vu_db_to_angle_deg(db_mark)
        is_red = db_mark > 0.0
        col = "#dc2626" if is_red else "#292524"
        t_len = 15 if label else 9
        x_in, y_in = _pt(ang, r_scale - t_len)
        x_out, y_out = _pt(ang, r_scale + 2)
        ticks_svg.append(
            f'<line x1="{x_in:.1f}" y1="{y_in:.1f}" x2="{x_out:.1f}" y2="{y_out:.1f}" '
            f'stroke="{col}" stroke-width="{"2.8" if label in {"0", "+3"} else "2.0"}" stroke-linecap="round"/>'
        )
        if label:
            lx, ly = _pt(ang, r_scale - 31)
            ticks_svg.append(
                f'<text x="{lx:.1f}" y="{ly:.1f}" text-anchor="middle" fill="{col}" '
                f'font-family="DejaVu Sans Mono, monospace" font-size="14" font-weight="800">{label}</text>'
            )

    n_ang = _vu_db_to_angle_deg(vu_db)
    nx, ny = _pt(n_ang, r_needle)
    peak_hot = peak_db >= -0.4
    led_fill = "#ef4444" if peak_hot else "#451a1a"
    led_glow = 'stroke="#fca5a5" stroke-width="2"' if peak_hot else 'stroke="#292524" stroke-width="1"'

    clip_id = f"vuDialClip_{dx}_{dy}"
    return (
        f'<defs><clipPath id="{clip_id}"><rect x="{dx}" y="{dy}" width="{dw}" height="{dh}" rx="20"/></clipPath></defs>'
        f'<rect x="{dx}" y="{dy}" width="{dw}" height="{dh}" rx="20" fill="url(#vuLampGrad)" stroke="#78350f" stroke-width="2.5"/>'
        f'<g clip-path="url(#{clip_id})">'
        f'<path d="M {sx0:.1f} {sy0:.1f} A {r_scale} {r_scale} 0 0 1 {sx1:.1f} {sy1:.1f}" fill="none" stroke="#292524" stroke-width="2.5"/>'
        f'<path d="M {sx1:.1f} {sy1:.1f} A {r_scale} {r_scale} 0 0 1 {sx2:.1f} {sy2:.1f}" fill="none" stroke="#dc2626" stroke-width="5.5"/>'
        f'{"".join(ticks_svg)}'
        f'<text x="{cx}" y="{dy + 132}" text-anchor="middle" fill="#44403c" font-family="DejaVu Sans, serif" font-size="28" font-weight="900" letter-spacing="5">VU</text>'
        f'<text x="{dx + 22}" y="{dy + 30}" fill="#57534e" font-family="DejaVu Sans Mono, monospace" font-size="14" font-weight="800">{html.escape(ch_label)}</text>'
        f'<circle cx="{dx + dw - 48}" cy="{dy + 25}" r="7" fill="{led_fill}" {led_glow}/>'
        f'<text x="{dx + dw - 24}" y="{dy + 30}" text-anchor="end" fill="#57534e" font-family="DejaVu Sans Mono, monospace" font-size="11" font-weight="800">PK</text>'
        f'<line x1="{cx + 3}" y1="{cy + 3}" x2="{nx + 3:.1f}" y2="{ny + 3:.1f}" stroke="rgba(0,0,0,0.22)" stroke-width="3.6" stroke-linecap="round"/>'
        f'<line x1="{cx}" y1="{cy}" x2="{nx:.1f}" y2="{ny:.1f}" stroke="#1c1917" stroke-width="3.2" stroke-linecap="round"/>'
        f'<circle cx="{cx}" cy="{dy + dh + 6}" r="28" fill="#18181b" stroke="#3f3f46" stroke-width="2.5"/>'
        f"</g>"
        f'<rect x="{dx}" y="{dy}" width="{dw}" height="{dh}" rx="20" fill="none" stroke="rgba(255,255,255,0.22)" stroke-width="1.5"/>'
    )


def _render_tv_analog_vu_card_svg(x: int, y: int, sz: int, viz_data: dict[str, Any] | None) -> str:
    vd = viz_data or {}
    vu_l = float(vd.get("vu_l_db", -42.0))
    vu_r = float(vd.get("vu_r_db", -42.0))
    pk_l = float(vd.get("peak_l_db", -42.0))
    pk_r = float(vd.get("peak_r_db", -42.0))
    pad = 24
    dw = sz - pad * 2
    dh = 232
    return (
        '<defs>'
        '<radialGradient id="vuLampGrad" cx="0.5" cy="0.38" r="0.72">'
        '<stop offset="0%" stop-color="#fef3c7"/>'
        '<stop offset="62%" stop-color="#fde68a"/>'
        '<stop offset="100%" stop-color="#d97706"/>'
        "</radialGradient>"
        "</defs>"
        f'<rect x="{x}" y="{y}" width="{sz}" height="{sz}" rx="38" fill="#0c0e15" stroke="rgba(245,158,11,0.38)" stroke-width="2.5"/>'
        + _render_single_vu_dial_svg(x + pad, y + 24, dw, dh, "LEFT", vu_l, pk_l)
        + _render_single_vu_dial_svg(x + pad, y + 278, dw, dh, "RIGHT", vu_r, pk_r)
        + f'<text x="{x + sz // 2}" y="{y + sz - 18}" text-anchor="middle" fill="#a1a1aa" font-family="DejaVu Sans Mono, monospace" font-size="14" font-weight="700" letter-spacing="3">MIDIO STEREO REFERENCE</text>'
    )


def _render_tv_spectrum_card_svg(x: int, y: int, sz: int, viz_data: dict[str, Any] | None, accent: str) -> str:
    vd = viz_data or {}
    raw_spec = vd.get("spectrum") if isinstance(vd.get("spectrum"), list) else []
    raw_peaks = vd.get("peak_spectrum") if isinstance(vd.get("peak_spectrum"), list) else []
    bands = [max(0.03, min(1.0, float(raw_spec[i]) if i < len(raw_spec) else 0.04)) for i in range(24)]
    peaks = [
        max(bands[i], min(1.0, float(raw_peaks[i]) if i < len(raw_peaks) else bands[i]))
        for i in range(24)
    ]
    vu_l = float(vd.get("vu_l_db", -42.0))
    vu_r = float(vd.get("vu_r_db", -42.0))

    gx = x + 28
    gy = y + 74
    gw = sz - 78
    gh = 406
    bars_svg: list[str] = []
    db_marks = ((0.0, "0dB"), (0.25, "-12"), (0.50, "-24"), (0.75, "-36"))
    for frac, db_lbl in db_marks:
        ly = gy + int(gh * frac)
        bars_svg.append(
            f'<line x1="{gx}" y1="{ly}" x2="{gx + gw}" y2="{ly}" stroke="rgba(255,255,255,0.08)" stroke-width="1"/>'
            f'<text x="{gx + gw + 8}" y="{ly + 4}" fill="#52525b" font-family="DejaVu Sans Mono, monospace" font-size="11" font-weight="700">{db_lbl}</text>'
        )

    step = gw / 24.0
    bw = max(8, int(step - 5))
    for i, val in enumerate(bands):
        bh = max(8, int(round(val * gh)))
        pk_h = max(bh, int(round(peaks[i] * gh)))
        bx = int(round(gx + i * step + 2))
        by = gy + gh - bh
        cap_y = max(gy, gy + gh - pk_h - 6)
        bars_svg.append(
            f'<rect x="{bx}" y="{by}" width="{bw}" height="{bh}" rx="4" fill="url(#specBarGrad)"/>'
            f'<rect x="{bx}" y="{cap_y}" width="{bw}" height="4" rx="2" fill="#fef08a"/>'
        )

    freq_labels = ((0, "32"), (5, "125"), (11, "500"), (16, "2k"), (20, "8k"), (23, "16k"))
    lbl_svg = "".join(
        f'<text x="{int(gx + idx * step + bw / 2)}" y="{gy + gh + 28}" text-anchor="middle" fill="#a1a1aa" '
        f'font-family="DejaVu Sans Mono, monospace" font-size="13" font-weight="700">{txt}</text>'
        for idx, txt in freq_labels
    )

    return (
        "<defs>"
        f'<linearGradient id="specBarGrad" x1="0" y1="1" x2="0" y2="0">'
        f'<stop offset="0%" stop-color="#10b981"/>'
        f'<stop offset="62%" stop-color="{accent}"/>'
        f'<stop offset="100%" stop-color="#fb7185"/>'
        "</linearGradient>"
        "</defs>"
        f'<rect x="{x}" y="{y}" width="{sz}" height="{sz}" rx="38" fill="#0c0f19" stroke="rgba(255,255,255,0.16)" stroke-width="2.5"/>'
        f'<text x="{x + 30}" y="{y + 44}" fill="#e4e4e7" font-family="DejaVu Sans Mono, monospace" font-size="16" font-weight="800" letter-spacing="1.8">24-BAND REALTIME RTA</text>'
        f'<text x="{x + sz - 30}" y="{y + 44}" text-anchor="end" fill="{accent}" font-family="DejaVu Sans Mono, monospace" font-size="15" font-weight="700">L {vu_l:+.1f} / R {vu_r:+.1f} VU</text>'
        f'{"".join(bars_svg)}'
        f"{lbl_svg}"
        f'<text x="{x + sz // 2}" y="{y + sz - 18}" text-anchor="middle" fill="#52525b" font-family="DejaVu Sans Mono, monospace" font-size="12" font-weight="700" letter-spacing="2.2">1/3-OCTAVE LOGARITHMIC ANALYZER</text>'
    )


_SPEC3D_DEPTH_COLORS: tuple[str, ...] = (
    "#38bdf8",  # d=0 (overstyres av spec3dFrontGrad)
    "#fb923c",  # d=1
    "#f59e0b",  # d=2
    "#eab308",  # d=3
    "#84cc16",  # d=4
    "#34d399",  # d=5
    "#10b981",  # d=6
    "#14b8a6",  # d=7
    "#06b6d4",  # d=8
    "#0ea5e9",  # d=9
    "#3b82f6",  # d=10
    "#6366f1",  # d=11
    "#7c3aed",  # d=12
    "#8b5cf6",  # d=13
    "#9333ea",  # d=14
    "#7e22ce",  # d=15
    "#6b21a8",  # d=16
    "#4c1d95",  # d=17
)


def _render_tv_spectrum_3d_card_svg(x: int, y: int, sz: int, viz_data: dict[str, Any] | None, accent: str) -> str:
    """Isometrisk 3D-spektrumgraf (Waterfall / Acoustic Terrain) med ekte skjult-flate-okklusjon og neonglød."""
    vd = viz_data or {}
    raw_spec = vd.get("spectrum") if isinstance(vd.get("spectrum"), list) else []
    front_bands = [max(0.02, min(1.0, float(raw_spec[i]) if i < len(raw_spec) else 0.02)) for i in range(24)]
    raw_hist = vd.get("history") if isinstance(vd.get("history"), list) else []
    vu_l = float(vd.get("vu_l_db", -42.0))
    vu_r = float(vd.get("vu_r_db", -42.0))

    n_slices = 18
    slices: list[list[float]] = []
    for d in range(n_slices):
        if d == 0:
            slices.append(front_bands)
        elif d < len(raw_hist) and isinstance(raw_hist[d], list):
            row = raw_hist[d]
            slices.append([max(0.015, min(1.0, float(row[i]) if i < len(row) else 0.015)) for i in range(24)])
        else:
            decay = math.pow(0.84, d)
            slices.append([max(0.015, v * decay) for v in front_bands])

    # 3D isometrisk kamera med perspektivforkortning innover i tidsdybden
    ox = x + 36.0
    oy = y + 488.0
    front_w = 398.0
    depth_dx = 96.0
    depth_dy = -178.0
    tilt_dy = -16.0

    def _proj(band_idx: float, depth_idx: float, amp: float) -> tuple[float, float]:
        t = depth_idx / float(n_slices - 1)
        u = band_idx / 23.0
        persp = 1.0 - 0.16 * t
        bx = ox + t * depth_dx + u * (front_w * persp)
        by = oy + t * depth_dy + u * (tilt_dy * persp)
        max_h = 198.0 * persp
        return (bx, by - amp * max_h)

    grid_parts: list[str] = []
    # Bakvegg dB-høydelinjer (25 %, 50 %, 75 %, 100 %)
    for frac, db_txt in ((0.25, "-36"), (0.50, "-24"), (0.75, "-12"), (1.0, "0dB")):
        gx0, gy0 = _proj(0, n_slices - 1, frac)
        gx1, gy1 = _proj(23, n_slices - 1, frac)
        grid_parts.append(
            f'<line x1="{gx0:.1f}" y1="{gy0:.1f}" x2="{gx1:.1f}" y2="{gy1:.1f}" stroke="rgba(148,163,184,0.14)" stroke-width="1" stroke-dasharray="3 4"/>'
            f'<text x="{gx1 + 7:.1f}" y="{gy1 + 4:.1f}" fill="#64748b" font-family="DejaVu Sans Mono, monospace" font-size="10" font-weight="700">{db_txt}</text>'
        )

    # 3D gulvramme + frekvensstråler innover i dybden
    fl_x, fl_y = _proj(0, 0, 0.0)
    fr_x, fr_y = _proj(23, 0, 0.0)
    bl_x, bl_y = _proj(0, n_slices - 1, 0.0)
    br_x, br_y = _proj(23, n_slices - 1, 0.0)
    grid_parts.append(
        f'<polygon points="{fl_x:.1f},{fl_y:.1f} {fr_x:.1f},{fr_y:.1f} {br_x:.1f},{br_y:.1f} {bl_x:.1f},{bl_y:.1f}" '
        f'fill="rgba(15,23,42,0.48)" stroke="rgba(56,189,248,0.22)" stroke-width="1.2"/>'
    )
    freq_axes = ((0, "32Hz"), (5, "125"), (11, "500"), (16, "2k"), (20, "8k"), (23, "16k"))
    for b_i, _lbl in freq_axes:
        fx0, fy0 = _proj(b_i, 0, 0.0)
        fx1, fy1 = _proj(b_i, n_slices - 1, 0.0)
        grid_parts.append(
            f'<line x1="{fx0:.1f}" y1="{fy0:.1f}" x2="{fx1:.1f}" y2="{fy1:.1f}" stroke="rgba(56,189,248,0.14)" stroke-width="1"/>'
        )

    # Malers algoritme (bakfra d=17 frem til live front d=0) for ekte 3D-fjellokklusjon
    ridges_svg: list[str] = []
    for d in range(n_slices - 1, -1, -1):
        vals = slices[d]
        b0x, b0y = _proj(0, d, 0.0)
        b23x, b23y = _proj(23, d, 0.0)
        pts = [_proj(b, d, vals[b]) for b in range(24)]
        ridge_pts_str = " ".join(f"{px:.1f},{py:.1f}" for px, py in pts)
        poly_pts_str = f"{b0x:.1f},{b0y:.1f} {ridge_pts_str} {b23x:.1f},{b23y:.1f}"

        if d > 0:
            col = _SPEC3D_DEPTH_COLORS[min(d, len(_SPEC3D_DEPTH_COLORS) - 1)]
            op = max(0.28, 0.94 - (d / float(n_slices)) * 0.62)
            sw = max(1.3, 2.7 - d * 0.08)
            ridges_svg.append(
                f'<polygon points="{poly_pts_str}" fill="#070b15" fill-opacity="0.88"/>'
                f'<polyline points="{ridge_pts_str}" fill="none" stroke="{col}" stroke-width="{sw:.1f}" '
                f'stroke-opacity="{op:.2f}" stroke-linejoin="round" stroke-linecap="round"/>'
            )
        else:
            # Front-raden (LIVE): glødende gardin, 24 vertikale 3D-lasersøyler, neon-halo og toppnoder
            pillars: list[str] = []
            for b in range(24):
                bx_i, by_i = _proj(b, 0, 0.0)
                px_i, py_i = pts[b]
                pillars.append(
                    f'<line x1="{bx_i:.1f}" y1="{by_i:.1f}" x2="{px_i:.1f}" y2="{py_i:.1f}" '
                    f'stroke="url(#spec3dFrontGrad)" stroke-width="2.2" stroke-opacity="0.46"/>'
                )
                if vals[b] > 0.12:
                    pillars.append(f'<circle cx="{px_i:.1f}" cy="{py_i:.1f}" r="3.1" fill="#fef08a"/>')
            ridges_svg.append(
                f'<polygon points="{poly_pts_str}" fill="#070b15" fill-opacity="0.92"/>'
                f'<polygon points="{poly_pts_str}" fill="url(#spec3dCurtainGrad)"/>'
                f'{"".join(pillars)}'
                f'<polyline points="{ridge_pts_str}" fill="none" stroke="url(#spec3dFrontGrad)" stroke-width="8.0" '
                f'stroke-opacity="0.26" stroke-linejoin="round" stroke-linecap="round"/>'
                f'<polyline points="{ridge_pts_str}" fill="none" stroke="url(#spec3dFrontGrad)" stroke-width="3.4" '
                f'stroke-linejoin="round" stroke-linecap="round"/>'
            )

    axis_lbl_svg: list[str] = []
    for b_i, lbl in freq_axes:
        lx, ly = _proj(b_i, 0, 0.0)
        axis_lbl_svg.append(
            f'<text x="{lx:.1f}" y="{ly + 21:.1f}" text-anchor="middle" fill="#cbd5e1" '
            f'font-family="DejaVu Sans Mono, monospace" font-size="12" font-weight="700">{lbl}</text>'
        )
    axis_lbl_svg.append(
        f'<text x="{fr_x + 12:.1f}" y="{fr_y + 4:.1f}" fill="#38bdf8" font-family="DejaVu Sans Mono, monospace" font-size="11" font-weight="800">LIVE</text>'
        f'<text x="{br_x + 8:.1f}" y="{br_y + 18:.1f}" fill="#8b5cf6" font-family="DejaVu Sans Mono, monospace" font-size="10" font-weight="700">-1.0s</text>'
    )

    clip_id = f"spec3dClip_{x}_{y}"
    return (
        "<defs>"
        f'<clipPath id="{clip_id}"><rect x="{x}" y="{y}" width="{sz}" height="{sz}" rx="38"/></clipPath>'
        '<radialGradient id="spec3dStageGlow" cx="0.52" cy="0.46" r="0.62">'
        '<stop offset="0%" stop-color="#38bdf8" stop-opacity="0.20"/>'
        '<stop offset="55%" stop-color="#7c3aed" stop-opacity="0.11"/>'
        '<stop offset="100%" stop-color="#060913" stop-opacity="0"/>'
        "</radialGradient>"
        '<linearGradient id="spec3dFrontGrad" x1="0" y1="0" x2="1" y2="0">'
        '<stop offset="0%" stop-color="#22d3ee"/>'
        '<stop offset="36%" stop-color="#34d399"/>'
        '<stop offset="72%" stop-color="#fbbf24"/>'
        '<stop offset="100%" stop-color="#fb7185"/>'
        "</linearGradient>"
        '<linearGradient id="spec3dCurtainGrad" x1="0" y1="0" x2="0" y2="1">'
        '<stop offset="0%" stop-color="#38bdf8" stop-opacity="0.38"/>'
        '<stop offset="100%" stop-color="#0ea5e9" stop-opacity="0.04"/>'
        "</linearGradient>"
        "</defs>"
        f'<rect x="{x}" y="{y}" width="{sz}" height="{sz}" rx="38" fill="#060913" stroke="rgba(56,189,248,0.38)" stroke-width="2.5"/>'
        f'<g clip-path="url(#{clip_id})">'
        f'<rect x="{x}" y="{y}" width="{sz}" height="{sz}" fill="url(#spec3dStageGlow)"/>'
        f'<text x="{x + 30}" y="{y + 44}" fill="#f8fafc" font-family="DejaVu Sans Mono, monospace" font-size="16" font-weight="800" letter-spacing="1.6">3D SPECTRUM • WATERFALL</text>'
        f'<text x="{x + sz - 30}" y="{y + 44}" text-anchor="end" fill="#38bdf8" font-family="DejaVu Sans Mono, monospace" font-size="15" font-weight="700">L {vu_l:+.1f} / R {vu_r:+.1f} VU</text>'
        f'{"".join(grid_parts)}'
        f'{"".join(ridges_svg)}'
        f'{"".join(axis_lbl_svg)}'
        f'<text x="{x + sz // 2}" y="{y + sz - 16}" text-anchor="middle" fill="#64748b" font-family="DejaVu Sans Mono, monospace" font-size="11" font-weight="700" letter-spacing="2.2">MIDIO 3D ACOUSTIC TERRAIN</text>'
        "</g>"
        f'<rect x="{x}" y="{y}" width="{sz}" height="{sz}" rx="38" fill="none" stroke="rgba(56,189,248,0.34)" stroke-width="2.2"/>'
    )


def _render_tv_lyrics_card_svg(x: int, y: int, sz: int, lyrics_info: dict[str, Any] | None, accent: str) -> str:
    li = lyrics_info or {}
    prev_ln = str(li.get("prev") or "").strip()
    cur_ln = str(li.get("current") or "").strip()
    next1_ln = str(li.get("next1") or "").strip()
    next2_ln = str(li.get("next2") or "").strip()

    parts: list[str] = [
        f'<rect x="{x}" y="{y}" width="{sz}" height="{sz}" rx="38" fill="#0d111d" stroke="rgba(255,255,255,0.16)" stroke-width="2.5"/>',
        f'<rect x="{x + 14}" y="{y + 14}" width="{sz - 28}" height="{sz - 28}" rx="28" fill="url(#cardAccentWash)"/>',
        f'<text x="{x + 36}" y="{y + 52}" fill="{accent}" font-family="DejaVu Sans Mono, monospace" font-size="16" font-weight="800" letter-spacing="2.2">LIVE LYRICS • SYNKRONISERT</text>',
    ]
    if not cur_ln:
        parts.append(
            f'<text x="{x + sz // 2}" y="{y + sz // 2 + 10}" text-anchor="middle" fill="#71717a" '
            f'font-family="DejaVu Sans, sans-serif" font-size="24" font-weight="600">Søker etter sangtekst…</text>'
        )
        return "".join(parts)

    cy = y + 140
    if prev_ln:
        for ln in _wrap_svg_lines(prev_ln, max_chars=34, max_lines=1):
            parts.append(
                f'<text x="{x + 38}" y="{cy}" fill="#64748b" font-family="DejaVu Sans, sans-serif" font-size="23" font-weight="500">{html.escape(ln)}</text>'
            )
            cy += 44
    cy += 18
    cur_wrapped = _wrap_svg_lines(cur_ln, max_chars=26, max_lines=3)
    for ln in cur_wrapped:
        parts.append(
            f'<text x="{x + 38}" y="{cy}" fill="#fef3c7" font-family="DejaVu Sans, sans-serif" font-size="32" font-weight="800">{html.escape(ln)}</text>'
        )
        cy += 46
    cy += 22
    for nxt, col in ((next1_ln, "#cbd5e1"), (next2_ln, "#64748b")):
        if not nxt:
            continue
        for ln in _wrap_svg_lines(nxt, max_chars=32, max_lines=2):
            if cy > y + sz - 38:
                break
            parts.append(
                f'<text x="{x + 38}" y="{cy}" fill="{col}" font-family="DejaVu Sans, sans-serif" font-size="24" font-weight="600">{html.escape(ln)}</text>'
            )
            cy += 38
    return "".join(parts)


def _render_jukebox_qr_card_svg(jukebox_info: dict[str, Any] | None, x: int = 1364, y: int = 758) -> str:
    if not isinstance(jukebox_info, dict) or not jukebox_info.get("enabled"):
        return ""
    jb_url = str(jukebox_info.get("url") or "").strip()
    if not jb_url:
        return ""
    pin = str(jukebox_info.get("pin") or "").strip()[:8]
    q_cnt = int(jukebox_info.get("queue_count") or 0)
    nxt = str(jukebox_info.get("next_label") or "").strip()[:36]
    sub_line = f"Neste ({q_cnt}): {nxt}" if (q_cnt > 0 and nxt) else ("Skann QR og legg ønskelåt i kø" if not pin else f"PIN {pin} · Legg låter i fest-kø")
    return (
        "<g>"
        f'<rect x="{x}" y="{y}" width="436" height="142" rx="24" fill="#101524" fill-opacity="0.95" stroke="#f59e0b" stroke-opacity="0.48" stroke-width="1.8"/>'
        f"{_embed_qr_card_svg(jb_url, x + 14, y + 14, 114, radius=12)}"
        f'<text x="{x + 144}" y="{y + 44}" fill="#fbbf24" font-family="DejaVu Sans Mono, monospace" font-size="14" font-weight="800" letter-spacing="1.5">FEST-JUKEBOX AKTIV</text>'
        f'<text x="{x + 144}" y="{y + 78}" fill="#ffffff" font-family="DejaVu Sans, sans-serif" font-size="21" font-weight="800">Ønsk neste låt på mobilen</text>'
        f'<text x="{x + 144}" y="{y + 110}" fill="#cbd5e1" font-family="DejaVu Sans, sans-serif" font-size="16" font-weight="600">{html.escape(sub_line[:38])}</text>'
        "</g>"
    )


def _format_mmss(seconds: int) -> str:
    sec = max(0, int(seconds))
    hrs, rem = divmod(sec, 3600)
    mins, secs = divmod(rem, 60)
    if hrs > 0:
        return f"{hrs}:{mins:02d}:{secs:02d}"
    return f"{mins:02d}:{secs:02d}"


def compute_oled_pixel_shift(now: dt.datetime | None = None) -> tuple[int, int]:
    """Fast 0,0-posisjon: moderne LCD/LED/QLED trenger ikke pikselhopping, og OLED har innebygd sub-piksel-vern i panelet."""
    return 0, 0


def build_now_playing_viz_card_svg(
    viz_mode: str,
    viz_data: dict[str, Any] | None,
    accent_color: str = "",
    source: str = "radio",
) -> str:
    """Frittstående 568x568 SVG av venstre visualiseringskort (VU, 24-bånds RTA, 3D Spektrum) for <25 ms direkte /dev/fb0-blit."""
    src_key = (source or "radio").strip().lower()
    _src_badge, src_default_accent = _SOURCE_META.get(src_key, ("AVSPILLING", "#f59e0b"))
    accent = accent_color.strip() if _HEX_COLOR_RE.match((accent_color or "").strip()) else src_default_accent
    art_x, art_y, art_sz = 120, 240, 560
    mode = (viz_mode or "vu").strip().lower()
    if mode == "vu":
        inner = _render_tv_analog_vu_card_svg(art_x, art_y, art_sz, viz_data)
    elif mode == "spectrum":
        inner = _render_tv_spectrum_card_svg(art_x, art_y, art_sz, viz_data, accent)
    elif mode == "spectrum3d":
        inner = _render_tv_spectrum_3d_card_svg(art_x, art_y, art_sz, viz_data, accent)
    else:
        return ""
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{art_x - 4} {art_y - 4} {art_sz + 8} {art_sz + 8}" '
        f'width="{art_sz + 8}" height="{art_sz + 8}">{inner}</svg>'
    )


def build_now_playing_hud_svg(
    room_name: str,
    source: str,
    title: str,
    artist: str = "",
    album: str = "",
    program_title: str = "",
    station_name: str = "",
    codec: str = "",
    bitrate: int = 0,
    accent_color: str = "",
    artwork_path: str | Path | None = None,
    station_logo_path: str | Path | None = None,
    position_sec: int = 0,
    duration_sec: int = 0,
    volume: int = 55,
    muted: bool = False,
    multiroom_label: str = "",
    cast_url: str = "",
    pin_code: str = "",
    require_pin: bool = False,
    hostname_local: str = "midio.local",
    low_res: bool = False,
    target_w: int = 0,
    target_h: int = 0,
    weather_info: dict[str, Any] | None = None,
    calendar_info: dict[str, Any] | None = None,
    channel_strip: dict[str, Any] | None = None,
    viz_mode: str = "cover",
    viz_data: dict[str, Any] | None = None,
    lyrics_info: dict[str, Any] | None = None,
    jukebox_info: dict[str, Any] | None = None,
    night_dim_opacity: float = 0.0,
    announcement_banner: dict[str, Any] | None = None,
) -> str:
    """Bygger fullskjerms OLED-sikret «Spiller nå»-visning med albumbilde og metadata for HDMI TV."""
    now = dt.datetime.now()
    clock_str = now.strftime("%H:%M")
    date_str = now.strftime("%d.%m.%Y")

    # Subtil pikselforskyvning hvert minutt for å beskytte TV/OLED-paneler mot innbrenning
    shift_x, shift_y = compute_oled_pixel_shift(now)

    src_key = (source or "radio").strip().lower()
    src_badge, src_default_accent = _SOURCE_META.get(src_key, ("AVSPILLING", "#f59e0b"))
    accent = accent_color.strip() if _HEX_COLOR_RE.match((accent_color or "").strip()) else src_default_accent

    safe_room = html.escape((room_name or "Midio TV").strip()[:48])
    raw_cast_target = (cast_url or f"https://{hostname_local}/cast").strip()
    short_cast_url = html.escape(raw_cast_target.replace("https://", "").replace("http://", "")[:42])
    clean_pin = "".join(ch for ch in (pin_code or "") if ch.isdigit())[:4]

    art_uri, art_is_raster = _encode_image_as_data_uri(artwork_path)
    logo_uri, _logo_is_raster = _encode_image_as_data_uri(station_logo_path)

    # Velg hovedbilde: høyoppløselig albumbilde først, deretter kanallogo
    hero_uri = art_uri or logo_uri
    hero_is_raster = art_is_raster if art_uri else False
    show_mini_station_logo = bool(art_uri and logo_uri and str(artwork_path or "") != str(station_logo_path or ""))

    display_title = (title or station_name or "Spiller nå").strip()
    display_artist = (artist or "").strip()
    if display_artist.lower() == display_title.lower():
        display_artist = ""

    # Overlinje (kanal / program)
    eyebrow_parts: list[str] = []
    if station_name and station_name.strip().lower() != display_artist.lower():
        eyebrow_parts.append(station_name.strip())
    if program_title and program_title.strip().lower() not in {
        display_title.lower(),
        display_artist.lower(),
        (station_name or "").strip().lower(),
    }:
        eyebrow_parts.append(program_title.strip())
    eyebrow_text = "  •  ".join(eyebrow_parts) if eyebrow_parts else src_badge

    # Unngå duplisering mellom album-linje og overlinje/artist
    display_album = (album or "").strip()
    if display_album.lower() in {display_title.lower(), display_artist.lower(), eyebrow_text.lower()}:
        display_album = ""

    # Tilpass fontstørrelse og 2-linjers bryting til lengden på låttittelen
    if len(display_title) <= 24:
        title_font = 66
        title_lines = _wrap_svg_lines(display_title, max_chars=24, max_lines=2)
    elif len(display_title) <= 44:
        title_font = 56
        title_lines = _wrap_svg_lines(display_title, max_chars=28, max_lines=2)
    else:
        title_font = 48
        title_lines = _wrap_svg_lines(display_title, max_chars=34, max_lines=2)

    artist_lines = _wrap_svg_lines(display_artist, max_chars=36, max_lines=1) if display_artist else []
    album_lines = _wrap_svg_lines(display_album, max_chars=52, max_lines=2) if display_album else []

    if target_w > 0 and target_h > 0:
        # Hold SVG-rasterisering maks 1920x1080 (ffmpeg -vf scale skalerer skarpt til 4K fb0 på ~30 ms!)
        if target_w > 1920 or target_h > 1080:
            out_w = 1920
            out_h = 1080
        else:
            out_w = int(target_w)
            out_h = int(target_h)
    else:
        out_w = 1280 if low_res else 1920
        out_h = 720 if low_res else 1080

    # Lynrask fargeglød-bakgrunn fra 24x14 pre-blurret albumbilde (0 ms feGaussianBlur i librsvg!)
    bg_art_layer = ""
    if hero_uri and hero_is_raster:
        ambient_uri = _make_ambient_bg_data_uri(artwork_path)
        if ambient_uri:
            bg_art_layer = (
                f'<image href="{ambient_uri}" xlink:href="{ambient_uri}" x="-180" y="-120" width="2280" height="1320" '
                f'preserveAspectRatio="xMidYMid slice" opacity="0.34"/>'
                f'<rect x="-320" y="-180" width="2560" height="1440" fill="url(#ambientScrim)"/>'
            )

    # Venstre 560x560 albumbildekort, Analoge Stereo VU-metere eller 24-bånds Spektrumanalysator
    art_x, art_y, art_sz = 120, 240, 560
    clean_viz_mode = (viz_mode or "cover").strip().lower()
    if clean_viz_mode == "vu":
        artwork_card = _render_tv_analog_vu_card_svg(art_x, art_y, art_sz, viz_data)
    elif clean_viz_mode == "spectrum":
        artwork_card = _render_tv_spectrum_card_svg(art_x, art_y, art_sz, viz_data, accent)
    elif clean_viz_mode == "spectrum3d":
        artwork_card = _render_tv_spectrum_3d_card_svg(art_x, art_y, art_sz, viz_data, accent)
    elif clean_viz_mode == "lyrics":
        artwork_card = _render_tv_lyrics_card_svg(art_x, art_y, art_sz, lyrics_info, accent)
    elif hero_uri:
        if hero_is_raster:
            artwork_card = (
                f'<rect x="{art_x}" y="{art_y}" width="{art_sz}" height="{art_sz}" rx="38" fill="#10131e"/>'
                f'<image href="{hero_uri}" xlink:href="{hero_uri}" x="{art_x}" y="{art_y}" width="{art_sz}" height="{art_sz}" '
                f'preserveAspectRatio="xMidYMid slice" clip-path="url(#coverClip)"/>'
                f'<rect x="{art_x}" y="{art_y}" width="{art_sz}" height="{art_sz}" rx="38" '
                f'fill="none" stroke="rgba(255,255,255,0.16)" stroke-width="2.5"/>'
            )
        else:
            # SVG-kanallogo eller vektorbilde med generøs padding
            pad = 54
            artwork_card = (
                f'<rect x="{art_x}" y="{art_y}" width="{art_sz}" height="{art_sz}" rx="38" '
                f'fill="#111522" stroke="rgba(255,255,255,0.14)" stroke-width="2.5"/>'
                f'<rect x="{art_x + 14}" y="{art_y + 14}" width="{art_sz - 28}" height="{art_sz - 28}" rx="28" '
                f'fill="url(#cardAccentWash)"/>'
                f'<image href="{hero_uri}" xlink:href="{hero_uri}" x="{art_x + pad}" y="{art_y + pad}" '
                f'width="{art_sz - pad * 2}" height="{art_sz - pad * 2}" preserveAspectRatio="xMidYMid meet"/>'
            )
    else:
        monogram_src = (station_name or display_artist or display_title or "M").strip()
        monogram = html.escape(monogram_src[:2].upper())
        artwork_card = (
            f'<rect x="{art_x}" y="{art_y}" width="{art_sz}" height="{art_sz}" rx="38" '
            f'fill="#111522" stroke="{accent}" stroke-opacity="0.45" stroke-width="2.5"/>'
            f'<rect x="{art_x + 16}" y="{art_y + 16}" width="{art_sz - 32}" height="{art_sz - 32}" rx="28" '
            f'fill="url(#cardAccentWash)"/>'
            f'<text x="{art_x + art_sz // 2}" y="{art_y + 286}" text-anchor="middle" fill="#ffffff" '
            f'font-family="DejaVu Sans, sans-serif" font-size="148" font-weight="900">{monogram}</text>'
            f'<g transform="translate({art_x + 190}, {art_y + 362})">'
            f'<rect x="0" y="32" width="22" height="58" rx="11" fill="{accent}" opacity="0.75"/>'
            f'<rect x="38" y="8" width="22" height="82" rx="11" fill="{accent}"/>'
            f'<rect x="76" y="22" width="22" height="68" rx="11" fill="{accent}" opacity="0.88"/>'
            f'<rect x="114" y="0" width="22" height="90" rx="11" fill="{accent}"/>'
            f'<rect x="152" y="26" width="22" height="64" rx="11" fill="{accent}" opacity="0.78"/>'
            f"</g>"
        )

    # Høyre tekstkolonne
    text_x = 758
    y_cursor = 276

    eyebrow_block = ""
    if show_mini_station_logo:
        eyebrow_block = (
            f'<rect x="{text_x}" y="{y_cursor - 34}" width="44" height="44" rx="10" fill="#161b2a" '
            f'stroke="rgba(255,255,255,0.12)" stroke-width="1.2"/>'
            f'<image href="{logo_uri}" xlink:href="{logo_uri}" x="{text_x + 5}" y="{y_cursor - 29}" width="34" height="34" '
            f'preserveAspectRatio="xMidYMid meet"/>'
            f'<text x="{text_x + 60}" y="{y_cursor - 4}" fill="{accent}" font-family="DejaVu Sans, sans-serif" '
            f'font-size="24" font-weight="800" letter-spacing="1.6">{html.escape(eyebrow_text[:58].upper())}</text>'
        )
    else:
        eyebrow_block = (
            f'<circle cx="{text_x + 9}" cy="{y_cursor - 12}" r="8" fill="{accent}"/>'
            f'<text x="{text_x + 30}" y="{y_cursor - 4}" fill="{accent}" font-family="DejaVu Sans, sans-serif" '
            f'font-size="24" font-weight="800" letter-spacing="1.6">{html.escape(eyebrow_text[:60].upper())}</text>'
        )

    y_cursor += 78
    title_svg_parts: list[str] = []
    line_step = title_font + 14
    for idx, ln in enumerate(title_lines):
        title_svg_parts.append(
            f'<text x="{text_x}" y="{y_cursor + idx * line_step}" fill="#ffffff" '
            f'font-family="DejaVu Sans, Liberation Sans, sans-serif" font-size="{title_font}" font-weight="800">'
            f"{html.escape(ln)}</text>"
        )
    y_cursor += max(1, len(title_lines)) * line_step + 16

    artist_svg = ""
    if artist_lines:
        artist_svg = (
            f'<text x="{text_x}" y="{y_cursor}" fill="#e4e4e7" '
            f'font-family="DejaVu Sans, Liberation Sans, sans-serif" font-size="38" font-weight="600">'
            f"{html.escape(artist_lines[0])}</text>"
        )
        y_cursor += 54

    album_svg_parts: list[str] = []
    for idx, ln in enumerate(album_lines):
        album_svg_parts.append(
            f'<text x="{text_x}" y="{y_cursor + idx * 36}" fill="#a1a1aa" '
            f'font-family="DejaVu Sans, Liberation Sans, sans-serif" font-size="26" font-weight="500">'
            f"{html.escape(ln)}</text>"
        )
    if album_lines:
        y_cursor += len(album_lines) * 36 + 26
    else:
        y_cursor += 20

    # Rullende synkronisert sangtekst i høyre kolonne (når aktiv og venstre kort viser Cover / VU / Spekter)
    inline_lyrics_svg = ""
    if clean_viz_mode != "lyrics" and isinstance(lyrics_info, dict) and str(lyrics_info.get("current") or "").strip():
        cur_lyr = str(lyrics_info.get("current") or "").strip()[:64]
        nxt_lyr = str(lyrics_info.get("next1") or "").strip()[:64]
        ly_y = min(y_cursor + 12, 608)
        inline_lyrics_svg = (
            f'<text x="{text_x}" y="{ly_y}" fill="#fef3c7" font-family="DejaVu Sans, sans-serif" font-size="27" font-weight="700">♪ {html.escape(cur_lyr)}</text>'
            + (
                f'<text x="{text_x + 28}" y="{ly_y + 34}" fill="#64748b" font-family="DejaVu Sans, sans-serif" font-size="21" font-weight="500">{html.escape(nxt_lyr)}</text>'
                if nxt_lyr
                else ""
            )
        )
        y_cursor = ly_y + (52 if nxt_lyr else 26)

    # Fremdriftslinje (Podkast / Bibliotek / NAS / CD) eller Direkte-indikator + Hi-Fi-merker
    status_y = max(y_cursor + 12, 668)
    progress_or_live_svg = ""
    if src_key in {"podcast", "library", "nas", "cd"} and duration_sec > 0:
        ratio = max(0.0, min(1.0, float(position_sec) / float(duration_sec)))
        bar_w = 1020
        fill_w = max(14, int(round(bar_w * ratio)))
        pos_str = _format_mmss(position_sec)
        dur_str = _format_mmss(duration_sec)
        progress_or_live_svg = (
            f'<rect x="{text_x}" y="{status_y}" width="{bar_w}" height="12" rx="6" fill="rgba(255,255,255,0.14)"/>'
            f'<rect x="{text_x}" y="{status_y}" width="{fill_w}" height="12" rx="6" fill="{accent}"/>'
            f'<text x="{text_x}" y="{status_y + 44}" fill="#d4d4d8" font-family="DejaVu Sans Mono, monospace" '
            f'font-size="22" font-weight="700">{pos_str}</text>'
            f'<text x="{text_x + bar_w}" y="{status_y + 44}" text-anchor="end" fill="#71717a" '
            f'font-family="DejaVu Sans Mono, monospace" font-size="22" font-weight="600">{dur_str}</text>'
        )
    else:
        pills: list[str] = []
        if src_key in {"radio", "alarm"}:
            pills.append("DIREKTE")
        if codec:
            c_txt = codec.strip().upper()[:16]
            if bitrate and int(bitrate) > 0:
                c_txt = f"{c_txt} • {int(bitrate)} kbps"
            pills.append(c_txt)
        if multiroom_label:
            pills.append(multiroom_label.strip()[:42])
        pill_x = text_x
        pill_parts: list[str] = []
        for idx, p_text in enumerate(pills[:3]):
            est_w = max(130, len(p_text) * 13 + 48)
            is_first = idx == 0 and p_text == "DIREKTE"
            p_fill = accent if is_first else "rgba(255,255,255,0.08)"
            p_stroke = accent if is_first else "rgba(255,255,255,0.16)"
            p_txt_col = "#090a10" if is_first else "#e4e4e7"
            pill_parts.append(
                f'<rect x="{pill_x}" y="{status_y}" width="{est_w}" height="46" rx="23" '
                f'fill="{p_fill}" stroke="{p_stroke}" stroke-width="1.5"/>'
                f'<text x="{pill_x + est_w // 2}" y="{status_y + 30}" text-anchor="middle" fill="{p_txt_col}" '
                f'font-family="DejaVu Sans, sans-serif" font-size="19" font-weight="800" letter-spacing="1">'
                f"{html.escape(p_text)}</text>"
            )
            pill_x += est_w + 16
        progress_or_live_svg = "".join(pill_parts)

    # Bunnlinje: Volum til venstre + diskret skjermdelingshint til høyre
    vol_clamped = max(0, min(100, int(volume)))
    vol_label = "DEMPET" if muted else f"VOLUM {vol_clamped}%"
    vol_bar_w = 0 if muted else max(6, int(round(180 * (vol_clamped / 100.0))))
    vol_col = "#ef4444" if muted else accent

    cast_prefix = "Del skjerm når som helst: AirPlay • Miracast"
    if require_pin and len(clean_pin) == 4:
        cast_prefix = f"{cast_prefix}  •  PIN {clean_pin}"
    cast_hint_svg = f"<tspan>{html.escape(cast_prefix)}  •  </tspan>{short_cast_url}"

    return f"""<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" viewBox="0 0 1920 1080" width="{out_w}" height="{out_h}" preserveAspectRatio="xMidYMid meet">
  <defs>
    {_midio_logo_defs_svg()}
    <linearGradient id="bgGrad" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="#05060b"/>
      <stop offset="55%" stop-color="#0b0e18"/>
      <stop offset="100%" stop-color="#06080f"/>
    </linearGradient>
    <linearGradient id="ambientScrim" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="#05060b" stop-opacity="0.72"/>
      <stop offset="50%" stop-color="#080b14" stop-opacity="0.78"/>
      <stop offset="100%" stop-color="#05060b" stop-opacity="0.88"/>
    </linearGradient>
    <radialGradient id="accentGlow" cx="0.22" cy="0.48" r="0.58">
      <stop offset="0%" stop-color="{accent}" stop-opacity="0.24"/>
      <stop offset="100%" stop-color="{accent}" stop-opacity="0"/>
    </radialGradient>
    <linearGradient id="cardAccentWash" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="{accent}" stop-opacity="0.20"/>
      <stop offset="100%" stop-color="#0b0e17" stop-opacity="0.05"/>
    </linearGradient>
    <clipPath id="coverClip">
      <rect x="{art_x}" y="{art_y}" width="{art_sz}" height="{art_sz}" rx="38"/>
    </clipPath>
  </defs>

  <rect x="-320" y="-180" width="2560" height="1440" fill="url(#bgGrad)"/>
  {bg_art_layer}
  <rect x="-320" y="-180" width="2560" height="1440" fill="url(#accentGlow)"/>

  <g transform="translate({shift_x}, {shift_y})">
    <!-- Topplinje med offisiell Midio-logo -->
    <g transform="translate(120, 74)">
      {_render_midio_logo_svg_group(0, 0, 58)}
      <text x="78" y="34" fill="#ffffff" font-family="DejaVu Sans, sans-serif" font-size="32" font-weight="800">{safe_room}</text>
      <text x="78" y="58" fill="#a1a1aa" font-family="DejaVu Sans, sans-serif" font-size="18" font-weight="700" letter-spacing="1.4">{html.escape(src_badge)}</text>

      <text x="1680" y="38" text-anchor="end" fill="#ffffff" font-family="DejaVu Sans Mono, monospace" font-size="50" font-weight="800">{clock_str}</text>
      <text x="1680" y="64" text-anchor="end" fill="#71717a" font-family="DejaVu Sans, sans-serif" font-size="18" font-weight="600">{date_str}</text>
    </g>

    <!-- Venstre: Stort albumbilde / kanallogo -->
    {artwork_card}

    <!-- Høyre: Låttittel, artist, album/program og fremdrift -->
    {eyebrow_block}
    {"".join(title_svg_parts)}
    {artist_svg}
    {"".join(album_svg_parts)}
    {inline_lyrics_svg}
    {progress_or_live_svg}

    <!-- Bunnlinje: Volum og diskret delingshint -->
    <g transform="translate(120, 956)">
      <line x1="0" y1="-26" x2="1680" y2="-26" stroke="rgba(255,255,255,0.08)" stroke-width="1.5"/>
      <text x="0" y="14" fill="#a1a1aa" font-family="DejaVu Sans Mono, monospace" font-size="19" font-weight="700">{vol_label}</text>
      <rect x="152" y="1" width="180" height="10" rx="5" fill="rgba(255,255,255,0.14)"/>
      <rect x="152" y="1" width="{vol_bar_w}" height="10" rx="5" fill="{vol_col}"/>
      <text x="1680" y="14" text-anchor="end" fill="#71717a" font-family="DejaVu Sans, sans-serif" font-size="18" font-weight="600">{cast_hint_svg}</text>
    </g>
    {_render_jukebox_qr_card_svg(jukebox_info, x=1364, y=754)}
    {_render_np_calendar_pill_svg(calendar_info, x=604, y=79)}
    {_render_weather_pill_svg(weather_info, x=1160, y=79)}
    {_render_channel_strip_svg(channel_strip)}
    {_render_announcement_banner_svg(announcement_banner)}
  </g>
  {f'<rect x="-320" y="-180" width="2560" height="1440" fill="#000000" fill-opacity="{max(0.0, min(0.75, float(night_dim_opacity or 0.0))):.2f}"/>' if float(night_dim_opacity or 0.0) > 0.02 else ""}
</svg>
"""


def write_conference_hud_atomic(target_svg: Path, **kwargs: Any) -> bool:
    """Skriver velkomstskjermen atomisk til RAM (/run/midio/conference_hud.svg) uten SD-kortslitasje."""
    try:
        target_svg.parent.mkdir(parents=True, exist_ok=True)
        svg_text = build_conference_hud_svg(**kwargs)
        tmp = target_svg.with_suffix(".svg.tmp")
        tmp.write_text(svg_text, encoding="utf-8")
        tmp.replace(target_svg)
        return True
    except OSError:
        return False


def write_now_playing_hud_atomic(target_svg: Path, **kwargs: Any) -> bool:
    """Skriver «Spiller nå»-skjermen med albumbilde atomisk til RAM (/run/midio/conference_hud.svg)."""
    try:
        target_svg.parent.mkdir(parents=True, exist_ok=True)
        svg_text = build_now_playing_hud_svg(**kwargs)
        tmp = target_svg.with_suffix(".svg.tmp")
        tmp.write_text(svg_text, encoding="utf-8")
        tmp.replace(target_svg)
        return True
    except OSError:
        return False

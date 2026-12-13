"""Møteroms-velkomstskjerm (Standby HUD) og 100 % selvhostet QR-kodegenerator (ISO/IEC 18004) uten eksterne pakker."""

from __future__ import annotations

import base64
import datetime as dt
import html
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

_HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")

_SOURCE_META: dict[str, tuple[str, str]] = {
    "radio": ("NETTRADIO • DIREKTE", "#f59e0b"),
    "podcast": ("PODKAST", "#a855f7"),
    "library": ("LOKALT HI-FI BIBLIOTEK", "#10b981"),
    "airplay": ("AIRPLAY 2", "#38bdf8"),
    "spotify": ("SPOTIFY CONNECT", "#22c55e"),
    "bluetooth": ("BLUETOOTH AUDIO", "#3b82f6"),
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
    "hud_footer": 88,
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
            val = " ".join(str(raw[key]).replace("\r", " ").replace("\n", " ").split())
            merged[key] = val[:max_len]
    return merged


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
) -> str:
    """Bygger minimalistisk, OLED-sikret 1080p/720p Møteroms-velkomstskjerm for direkte visning på HDMI."""
    now = dt.datetime.now()
    clock_str = now.strftime("%H:%M")
    date_str = now.strftime("%d.%m.%Y")

    # Subtil pikselforskyvning hvert minutt for å beskytte TV/OLED-paneler mot innbrenning
    minute_idx = now.hour * 60 + now.minute
    shift_x = ((minute_idx % 7) - 3) * 3
    shift_y = (((minute_idx // 7) % 5) - 2) * 3

    room_raw = (room_name or "Midio TV").strip()[:48] or "Midio TV"
    url_raw = (cast_url or f"https://{hostname_local}/cast").strip()[:96]
    short_url_raw = url_raw.replace("https://", "").replace("http://", "")
    safe_room = html.escape(room_raw)
    safe_short_url = html.escape(short_url_raw[:42])
    safe_host = html.escape((hostname_local or "midio.local").strip()[:64])
    safe_ip = html.escape((lan_ip or "").strip()[:45])
    clean_pin = "".join(ch for ch in (pin_code or "") if ch.isdigit())[:4]
    spaced_pin = " ".join(clean_pin) if len(clean_pin) == 4 else "----"
    safe_playing = html.escape((now_playing_text or "").strip()[:88])

    txt = sanitize_conference_texts(custom_texts)
    eyebrow_svg_txt = _fmt_hud_text(txt["hud_eyebrow"], room_raw, url_raw, 64)
    heading_svg_txt = _fmt_hud_text(txt["hud_heading"], room_raw, url_raw, 56)
    footer_svg_txt = _fmt_hud_text(txt["hud_footer"], room_raw, url_raw, 88)
    wifi_lbl = _fmt_hud_text(txt["hud_wifi_label"], room_raw, url_raw, 32)
    cast_lbl = _fmt_hud_text(txt["hud_cast_label"], room_raw, url_raw, 32)
    pin_lbl = _fmt_hud_text(txt["hud_pin_label"], room_raw, url_raw, 28)

    ble_dot = "#10b981" if (uxplay_active and ble_active) else ("#f59e0b" if uxplay_active else "#52525b")
    mice_dot = "#10b981" if mice_active else "#52525b"

    if hotspot_active and hotspot_ssid:
        ip_hint = f"Wi-Fi: {html.escape(hotspot_ssid[:28])}  •  {safe_host}"
    else:
        ip_hint = safe_host

    if target_w > 0 and target_h > 0:
        out_w = int(target_w)
        out_h = int(target_h)
    else:
        out_w = 1280 if low_res else 1920
        out_h = 720 if low_res else 1080

    # Venstre kolonne: Kun ikke-tomme metodekort (stables automatisk med ren luft)
    cards_spec = [
        (
            _fmt_hud_text(txt["hud_airplay_title"], room_raw, url_raw, 48),
            _fmt_hud_text(txt["hud_airplay_line"], room_raw, url_raw, 76),
            ble_dot,
            "#23293a",
            False,
        ),
        (
            _fmt_hud_text(txt["hud_miracast_title"], room_raw, url_raw, 48),
            _fmt_hud_text(txt["hud_miracast_line"], room_raw, url_raw, 76),
            mice_dot,
            "#23293a",
            False,
        ),
        (
            _fmt_hud_text(txt["hud_browser_title"], room_raw, url_raw, 48),
            _fmt_hud_text(txt["hud_browser_line"], room_raw, url_raw, 76),
            "#10b981",
            "#25453a",
            True,
        ),
    ]

    left_parts: list[str] = []
    ly = 0
    if eyebrow_svg_txt:
        left_parts.append(
            f'<text x="0" y="{ly + 22}" fill="#f59e0b" font-family="DejaVu Sans, sans-serif" '
            f'font-size="19" font-weight="800" letter-spacing="2">{eyebrow_svg_txt}</text>'
        )
        ly += 44
    if heading_svg_txt:
        left_parts.append(
            f'<text x="0" y="{ly + 44}" fill="#ffffff" font-family="DejaVu Sans, sans-serif" '
            f'font-size="44" font-weight="800">{heading_svg_txt}</text>'
        )
        ly += 86
    else:
        ly += 16

    for c_title, c_line, dot_col, stroke_col, is_mono in cards_spec:
        if not c_title and not c_line:
            continue
        line_font = "DejaVu Sans Mono, monospace" if is_mono else "DejaVu Sans, sans-serif"
        line_col = "#34d399" if is_mono else "#d4d4d8"
        if c_title and c_line:
            card_h = 128
            inner = (
                f'<circle cx="42" cy="46" r="8" fill="{dot_col}"/>'
                f'<text x="66" y="54" fill="#ffffff" font-family="DejaVu Sans, sans-serif" font-size="27" font-weight="800">{c_title}</text>'
                f'<text x="66" y="96" fill="{line_col}" font-family="{line_font}" font-size="23" font-weight="600">{c_line}</text>'
            )
        else:
            only_txt = c_title or c_line
            card_h = 92
            inner = (
                f'<circle cx="42" cy="46" r="8" fill="{dot_col}"/>'
                f'<text x="66" y="55" fill="#ffffff" font-family="{line_font}" font-size="26" font-weight="700">{only_txt}</text>'
            )
        left_parts.append(
            f'<g transform="translate(0, {ly})">'
            f'<rect width="950" height="{card_h}" rx="26" fill="#10131d" stroke="{stroke_col}" stroke-width="1.8"/>'
            f"{inner}"
            f"</g>"
        )
        ly += card_h + 24

    if footer_svg_txt:
        left_parts.append(
            f'<text x="6" y="{ly + 24}" fill="#a1a1aa" font-family="DejaVu Sans, sans-serif" '
            f'font-size="20" font-weight="600">{footer_svg_txt}</text>'
        )

    # Høyre kolonne: QR-kode(r) + eventuell 4-sifret Rom-PIN
    qr_cast_target = f"{url_raw}?pin={clean_pin}" if (require_pin and len(clean_pin) == 4) else url_raw
    show_wifi_qr = bool(hotspot_active and hotspot_ssid and hotspot_qr_payload)

    right_box_h = 660 if require_pin else 528
    right_parts: list[str] = [
        '<g transform="translate(1115, 214)">'
        f'<rect width="695" height="{right_box_h}" rx="36" fill="#111521" stroke="#283044" stroke-width="2"/>'
        "</g>"
    ]

    if show_wifi_qr:
        safe_ssid = html.escape(hotspot_ssid[:24])
        safe_pw = html.escape(hotspot_password[:24])
        qr_y = 286 if require_pin else 320
        lbl_y = qr_y - 22
        if wifi_lbl:
            right_parts.append(
                f'<text x="1296" y="{lbl_y}" text-anchor="middle" fill="#38bdf8" font-family="DejaVu Sans, sans-serif" '
                f'font-size="19" font-weight="800" letter-spacing="1.2">{wifi_lbl}</text>'
            )
        if cast_lbl:
            right_parts.append(
                f'<text x="1628" y="{lbl_y}" text-anchor="middle" fill="#34d399" font-family="DejaVu Sans, sans-serif" '
                f'font-size="19" font-weight="800" letter-spacing="1.2">{cast_lbl}</text>'
            )
        right_parts.append(render_qr_svg_group(hotspot_qr_payload, x=1192, y=qr_y, box_px=208))
        right_parts.append(render_qr_svg_group(qr_cast_target, x=1524, y=qr_y, box_px=208))

        meta_y = qr_y + 244
        right_parts.append(
            f'<text x="1296" y="{meta_y}" text-anchor="middle" fill="#ffffff" font-family="DejaVu Sans, sans-serif" '
            f'font-size="22" font-weight="800">{safe_ssid}</text>'
            f'<text x="1296" y="{meta_y + 32}" text-anchor="middle" fill="#fbbf24" font-family="DejaVu Sans Mono, monospace" '
            f'font-size="22" font-weight="800">{safe_pw}</text>'
            f'<text x="1628" y="{meta_y + 16}" text-anchor="middle" fill="#d4d4d8" font-family="DejaVu Sans Mono, monospace" '
            f'font-size="19" font-weight="700">{safe_short_url}</text>'
        )
    else:
        qr_sz = 252 if require_pin else 284
        qr_x = 1462 - (qr_sz // 2)
        qr_y = 286 if require_pin else 320
        if cast_lbl:
            right_parts.append(
                f'<text x="1462" y="{qr_y - 22}" text-anchor="middle" fill="#34d399" font-family="DejaVu Sans, sans-serif" '
                f'font-size="20" font-weight="800" letter-spacing="1.4">{cast_lbl}</text>'
            )
        right_parts.append(render_qr_svg_group(qr_cast_target, x=qr_x, y=qr_y, box_px=qr_sz))
        right_parts.append(
            f'<text x="1462" y="{qr_y + qr_sz + 38}" text-anchor="middle" fill="#d4d4d8" '
            f'font-family="DejaVu Sans Mono, monospace" font-size="22" font-weight="700">{safe_short_url}</text>'
        )

    if require_pin:
        pin_box_y = 696 if show_wifi_qr else 670
        if pin_lbl:
            right_parts.append(
                f'<text x="1462" y="{pin_box_y}" text-anchor="middle" fill="#f59e0b" font-family="DejaVu Sans, sans-serif" '
                f'font-size="19" font-weight="800" letter-spacing="2.2">{pin_lbl}</text>'
            )
        right_parts.append(
            f'<rect x="1252" y="{pin_box_y + 18}" width="420" height="106" rx="24" fill="#090b11" stroke="#f59e0b" stroke-width="2.2"/>'
            f'<text x="1462" y="{pin_box_y + 94}" text-anchor="middle" fill="#ffffff" font-family="DejaVu Sans Mono, monospace" '
            f'font-size="68" font-weight="900" letter-spacing="8">{spaced_pin}</text>'
        )

    playing_block = ""
    if safe_playing:
        playing_block = (
            f'<g transform="translate(110, 938)">'
            f'<rect width="950" height="54" rx="16" fill="#12151f" stroke="#252b3d" stroke-width="1.4"/>'
            f'<circle cx="28" cy="27" r="5.5" fill="#f59e0b"/>'
            f'<text x="48" y="34" fill="#d4d4d8" font-family="DejaVu Sans, Liberation Sans, sans-serif" '
            f'font-size="20" font-weight="700">{safe_playing}</text>'
            f"</g>"
        )

    left_svg = "".join(left_parts)
    right_svg = "".join(right_parts)

    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1920 1080" width="{out_w}" height="{out_h}" preserveAspectRatio="xMidYMid meet">
  <defs>
    <linearGradient id="bgGrad" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="#06070b"/>
      <stop offset="55%" stop-color="#0b0e17"/>
      <stop offset="100%" stop-color="#07090f"/>
    </linearGradient>
    <radialGradient id="amberGlow" cx="0.18" cy="0.2" r="0.55">
      <stop offset="0%" stop-color="#f59e0b" stop-opacity="0.12"/>
      <stop offset="100%" stop-color="#f59e0b" stop-opacity="0"/>
    </radialGradient>
    <radialGradient id="emeraldGlow" cx="0.82" cy="0.78" r="0.5">
      <stop offset="0%" stop-color="#10b981" stop-opacity="0.09"/>
      <stop offset="100%" stop-color="#10b981" stop-opacity="0"/>
    </radialGradient>
  </defs>

  <rect x="-320" y="-180" width="2560" height="1440" fill="url(#bgGrad)"/>
  <rect x="-320" y="-180" width="2560" height="1440" fill="url(#amberGlow)"/>
  <rect x="-320" y="-180" width="2560" height="1440" fill="url(#emeraldGlow)"/>

  <g transform="translate({shift_x}, {shift_y})">
    <!-- Topplinje: Romnavn og klokke -->
    <g transform="translate(110, 86)">
      <rect x="0" y="0" width="64" height="64" rx="18" fill="#f59e0b"/>
      <text x="32" y="45" text-anchor="middle" fill="#090a10" font-family="DejaVu Sans, sans-serif" font-size="36" font-weight="900">M</text>
      <text x="86" y="35" fill="#ffffff" font-family="DejaVu Sans, sans-serif" font-size="38" font-weight="800">{safe_room}</text>
      <text x="86" y="63" fill="#a1a1aa" font-family="DejaVu Sans Mono, monospace" font-size="19">{ip_hint}</text>

      <text x="1700" y="42" text-anchor="end" fill="#ffffff" font-family="DejaVu Sans Mono, monospace" font-size="52" font-weight="800">{clock_str}</text>
      <text x="1700" y="70" text-anchor="end" fill="#71717a" font-family="DejaVu Sans, sans-serif" font-size="19" font-weight="600">{date_str}</text>
    </g>

    <!-- Venstre kolonne -->
    <g transform="translate(110, 224)">
      {left_svg}
    </g>

    <!-- Høyre kolonne -->
    {right_svg}

    {playing_block}
  </g>
</svg>
"""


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


def _format_mmss(seconds: int) -> str:
    sec = max(0, int(seconds))
    hrs, rem = divmod(sec, 3600)
    mins, secs = divmod(rem, 60)
    if hrs > 0:
        return f"{hrs}:{mins:02d}:{secs:02d}"
    return f"{mins:02d}:{secs:02d}"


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
) -> str:
    """Bygger fullskjerms OLED-sikret «Spiller nå»-visning med albumbilde og metadata for HDMI TV."""
    now = dt.datetime.now()
    clock_str = now.strftime("%H:%M")
    date_str = now.strftime("%d.%m.%Y")

    # Subtil pikselforskyvning hvert minutt for å beskytte TV/OLED-paneler mot innbrenning
    minute_idx = now.hour * 60 + now.minute
    shift_x = ((minute_idx % 7) - 3) * 3
    shift_y = (((minute_idx // 7) % 5) - 2) * 3

    src_key = (source or "radio").strip().lower()
    src_badge, src_default_accent = _SOURCE_META.get(src_key, ("AVSPILLING", "#f59e0b"))
    accent = accent_color.strip() if _HEX_COLOR_RE.match((accent_color or "").strip()) else src_default_accent

    safe_room = html.escape((room_name or "Midio TV").strip()[:48])
    safe_url = html.escape((cast_url or f"https://{hostname_local}/cast").strip()[:72])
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

    # Venstre 560x560 albumbildekort (sentrert vertikalt)
    art_x, art_y, art_sz = 120, 240, 560
    if hero_uri:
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

    # Fremdriftslinje (Podkast / Bibliotek) eller Direkte-indikator + Hi-Fi-merker
    status_y = max(y_cursor + 12, 650)
    progress_or_live_svg = ""
    if src_key in {"podcast", "library"} and duration_sec > 0:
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

    cast_hint = f"Del skjerm når som helst: AirPlay • Miracast • {safe_url}"
    if require_pin and len(clean_pin) == 4:
        cast_hint = f"{cast_hint}  •  PIN {clean_pin}"

    return f"""<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" viewBox="0 0 1920 1080" width="{out_w}" height="{out_h}" preserveAspectRatio="xMidYMid meet">
  <defs>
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
    <!-- Topplinje -->
    <g transform="translate(120, 74)">
      <rect x="0" y="0" width="58" height="58" rx="16" fill="{accent}"/>
      <text x="29" y="41" text-anchor="middle" fill="#090a10" font-family="DejaVu Sans, sans-serif" font-size="34" font-weight="900">M</text>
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
    {progress_or_live_svg}

    <!-- Bunnlinje: Volum og diskret delingshint -->
    <g transform="translate(120, 956)">
      <line x1="0" y1="-26" x2="1680" y2="-26" stroke="rgba(255,255,255,0.08)" stroke-width="1.5"/>
      <text x="0" y="14" fill="#a1a1aa" font-family="DejaVu Sans Mono, monospace" font-size="19" font-weight="700">{vol_label}</text>
      <rect x="152" y="1" width="180" height="10" rx="5" fill="rgba(255,255,255,0.14)"/>
      <rect x="152" y="1" width="{vol_bar_w}" height="10" rx="5" fill="{vol_col}"/>
      <text x="1680" y="14" text-anchor="end" fill="#71717a" font-family="DejaVu Sans, sans-serif" font-size="18" font-weight="600">{cast_hint}</text>
    </g>
  </g>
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

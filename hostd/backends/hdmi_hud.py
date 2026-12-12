"""Møteroms-velkomstskjerm (Standby HUD) og 100 % selvhostet QR-kodegenerator (ISO/IEC 18004) uten eksterne pakker."""

from __future__ import annotations

import datetime as dt
import html
from pathlib import Path
from typing import Any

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
) -> str:
    """Bygger mørk, OLED-sikret 1080p/720p Møteroms-velkomstskjerm for direkte visning i mpv DRM/KMS."""
    now = dt.datetime.now()
    clock_str = now.strftime("%H:%M")
    date_str = now.strftime("%d.%m.%Y")

    # Subtil pikselforskyvning hvert minutt for å beskytte TV/OLED-paneler mot innbrenning
    minute_idx = now.hour * 60 + now.minute
    shift_x = ((minute_idx % 7) - 3) * 3
    shift_y = (((minute_idx // 7) % 5) - 2) * 3

    safe_room = html.escape((room_name or "Midio TV").strip()[:48])
    safe_url = html.escape((cast_url or f"https://{hostname_local}/cast").strip()[:96])
    safe_host = html.escape((hostname_local or "midio.local").strip()[:64])
    safe_ip = html.escape((lan_ip or "").strip()[:45])
    clean_pin = "".join(ch for ch in (pin_code or "") if ch.isdigit())[:4]
    spaced_pin = " ".join(clean_pin) if len(clean_pin) == 4 else "----"
    safe_playing = html.escape((now_playing_text or "").strip()[:88])

    qr_target = f"{cast_url}?pin={clean_pin}" if (require_pin and len(clean_pin) == 4) else cast_url
    qr_group = render_qr_svg_group(qr_target, x=1366, y=282, box_px=268)

    mode_badge_fill = "#f59e0b" if require_pin else "#10b981"
    mode_badge_bg = "rgba(245,158,11,0.16)" if require_pin else "rgba(16,185,129,0.16)"
    mode_badge_text = "MØTEROMSMODUS • PIN-SIKRET" if require_pin else "HJEMMEMODUS • ÅPEN DELING"

    pin_heading = "ROM-KODE (PIN)" if require_pin else "KLAR TIL DELING"
    pin_display = spaced_pin if require_pin else "ÅPEN"
    pin_sub = "Roterer automatisk etter hver presentasjon" if require_pin else "Ingen PIN-kode nødvendig i hjemmemodus"
    card3_sub = (
        "Åpne adressen i Chrome, Firefox, Edge eller Safari, tast PIN-koden til høyre og klikk «Del skjerm»."
        if require_pin
        else "Åpne adressen i Chrome, Firefox, Edge eller Safari (eller skann QR-koden) og klikk «Del skjerm»."
    )

    ble_dot = "#10b981" if (uxplay_active and ble_active) else ("#f59e0b" if uxplay_active else "#52525b")
    mice_dot = "#10b981" if mice_active else "#52525b"

    ip_hint = f"{safe_host}  •  {safe_ip}" if safe_ip else safe_host
    if target_w > 0 and target_h > 0:
        out_w = int(target_w)
        out_h = int(target_h)
    else:
        out_w = 1280 if low_res else 1920
        out_h = 720 if low_res else 1080

    playing_block = ""
    if safe_playing:
        playing_block = (
            f'<g transform="translate(110, 938)">'
            f'<rect width="980" height="58" rx="18" fill="#12151f" stroke="#2a3042" stroke-width="1.5"/>'
            f'<circle cx="30" cy="29" r="6" fill="#f59e0b"/>'
            f'<text x="50" y="36" fill="#e4e4e7" font-family="DejaVu Sans, Liberation Sans, sans-serif" '
            f'font-size="21" font-weight="700">Bakgrunnslyd: {safe_playing}</text>'
            f"</g>"
        )

    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1920 1080" width="{out_w}" height="{out_h}" preserveAspectRatio="xMidYMid meet">
  <defs>
    <linearGradient id="bgGrad" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="#06070b"/>
      <stop offset="55%" stop-color="#0b0e17"/>
      <stop offset="100%" stop-color="#07090f"/>
    </linearGradient>
    <radialGradient id="amberGlow" cx="0.18" cy="0.2" r="0.55">
      <stop offset="0%" stop-color="#f59e0b" stop-opacity="0.13"/>
      <stop offset="100%" stop-color="#f59e0b" stop-opacity="0"/>
    </radialGradient>
    <radialGradient id="emeraldGlow" cx="0.82" cy="0.78" r="0.5">
      <stop offset="0%" stop-color="#10b981" stop-opacity="0.10"/>
      <stop offset="100%" stop-color="#10b981" stop-opacity="0"/>
    </radialGradient>
  </defs>

  <rect x="-320" y="-180" width="2560" height="1440" fill="url(#bgGrad)"/>
  <rect x="-320" y="-180" width="2560" height="1440" fill="url(#amberGlow)"/>
  <rect x="-320" y="-180" width="2560" height="1440" fill="url(#emeraldGlow)"/>

  <g transform="translate({shift_x}, {shift_y})">
    <!-- Topplinje: Romnavn, statusmerke og klokke -->
    <g transform="translate(110, 86)">
      <rect x="0" y="0" width="66" height="66" rx="18" fill="#f59e0b"/>
      <text x="33" y="46" text-anchor="middle" fill="#090a10" font-family="DejaVu Sans, sans-serif" font-size="38" font-weight="900">M</text>
      <text x="88" y="36" fill="#ffffff" font-family="DejaVu Sans, sans-serif" font-size="38" font-weight="800">{safe_room}</text>
      <text x="88" y="64" fill="#a1a1aa" font-family="DejaVu Sans Mono, monospace" font-size="20">{ip_hint}</text>

      <rect x="760" y="8" width="380" height="46" rx="23" fill="{mode_badge_bg}" stroke="{mode_badge_fill}" stroke-width="1.5"/>
      <text x="950" y="38" text-anchor="middle" fill="{mode_badge_fill}" font-family="DejaVu Sans, sans-serif" font-size="18" font-weight="800" letter-spacing="1.2">{mode_badge_text}</text>

      <text x="1700" y="42" text-anchor="end" fill="#ffffff" font-family="DejaVu Sans Mono, monospace" font-size="52" font-weight="800">{clock_str}</text>
      <text x="1700" y="70" text-anchor="end" fill="#71717a" font-family="DejaVu Sans, sans-serif" font-size="19" font-weight="600">{date_str}</text>
    </g>

    <!-- Venstre kolonne: 3 trådløse måter å dele skjerm + lyd på (0 ekstra software) -->
    <g transform="translate(110, 214)">
      <text x="0" y="26" fill="#f59e0b" font-family="DejaVu Sans, sans-serif" font-size="20" font-weight="800" letter-spacing="2">TRÅDLØS PRESENTASJON • LYD &amp; BILDE UTEN EKSTRA PROGRAMVARE</text>
      <text x="0" y="76" fill="#ffffff" font-family="DejaVu Sans, sans-serif" font-size="44" font-weight="800">Del skjermen din direkte til TV-en</text>

      <!-- Kort 1: Apple AirPlay + Bluetooth LE Nærhet -->
      <g transform="translate(0, 118)">
        <rect width="1020" height="162" rx="28" fill="#10131d" stroke="#252b3d" stroke-width="1.8"/>
        <circle cx="48" cy="50" r="9" fill="{ble_dot}"/>
        <text x="74" y="57" fill="#ffffff" font-family="DejaVu Sans, sans-serif" font-size="28" font-weight="800">1. Mac, iPhone &amp; iPad (AirPlay + Bluetooth-nærhet)</text>
        <text x="74" y="98" fill="#d4d4d8" font-family="DejaVu Sans, sans-serif" font-size="23">Åpne Kontrollpanel → Skjermdublering og velg «{safe_room}».</text>
        <text x="74" y="132" fill="#71717a" font-family="DejaVu Sans, sans-serif" font-size="18">Oppdages automatisk via Bluetooth LE når du er i rommet – også fra gjestenett.</text>
      </g>

      <!-- Kort 2: Windows Win+K & Linux GNOME (Miracast / MS-MICE) -->
      <g transform="translate(0, 304)">
        <rect width="1020" height="162" rx="28" fill="#10131d" stroke="#252b3d" stroke-width="1.8"/>
        <circle cx="48" cy="50" r="9" fill="{mice_dot}"/>
        <text x="74" y="57" fill="#ffffff" font-family="DejaVu Sans, sans-serif" font-size="28" font-weight="800">2. Windows 10/11 &amp; Linux GNOME (Miracast / MICE)</text>
        <text x="74" y="98" fill="#d4d4d8" font-family="DejaVu Sans, sans-serif" font-size="23">Trykk Win + K på Windows (eller Trådløse skjermer i Linux) → «{safe_room}».</text>
        <text x="74" y="132" fill="#71717a" font-family="DejaVu Sans, sans-serif" font-size="18">Strømmer H.264-bilde og lyd direkte over lokalnettet uten ekstra drivere.</text>
      </g>

      <!-- Kort 3: Universell Nettleser-deling (Alle Linux, Windows & Mac) -->
      <g transform="translate(0, 490)">
        <rect width="1020" height="162" rx="28" fill="#10131d" stroke="#2b4c3f" stroke-width="1.8"/>
        <circle cx="48" cy="50" r="9" fill="#10b981"/>
        <text x="74" y="57" fill="#ffffff" font-family="DejaVu Sans, sans-serif" font-size="28" font-weight="800">3. Alle PC-er: Linux (KDE/Wayland/X11), Windows &amp; Mac</text>
        <text x="74" y="98" fill="#34d399" font-family="DejaVu Sans Mono, monospace" font-size="25" font-weight="700">{safe_url}</text>
        <text x="74" y="132" fill="#a1a1aa" font-family="DejaVu Sans, sans-serif" font-size="18">{card3_sub}</text>
      </g>
    </g>

    <!-- Høyre kolonne: QR-kode og 4-sifret Rom-PIN -->
    <g transform="translate(1190, 214)">
      <rect width="620" height="652" rx="36" fill="#111521" stroke="#2e3548" stroke-width="2"/>
      <text x="310" y="52" text-anchor="middle" fill="#a1a1aa" font-family="DejaVu Sans, sans-serif" font-size="19" font-weight="800" letter-spacing="2">HURTIGSTART &amp; TILGANG</text>
    </g>

    {qr_group}

    <g transform="translate(1190, 584)">
      <text x="310" y="16" text-anchor="middle" fill="{mode_badge_fill}" font-family="DejaVu Sans, sans-serif" font-size="21" font-weight="800" letter-spacing="2.2">{pin_heading}</text>
      <rect x="85" y="38" width="450" height="118" rx="24" fill="#090b11" stroke="{mode_badge_fill}" stroke-width="2.2"/>
      <text x="310" y="122" text-anchor="middle" fill="#ffffff" font-family="DejaVu Sans Mono, monospace" font-size="74" font-weight="900" letter-spacing="8">{pin_display}</text>
      <text x="310" y="196" text-anchor="middle" fill="#a1a1aa" font-family="DejaVu Sans, sans-serif" font-size="18">{pin_sub}</text>
      <text x="310" y="230" text-anchor="middle" fill="#71717a" font-family="DejaVu Sans, sans-serif" font-size="16">Lyd spilles automatisk på rommets valgte høyttalere</text>
    </g>

    {playing_block}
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

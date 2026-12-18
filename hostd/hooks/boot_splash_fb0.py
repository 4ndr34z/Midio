#!/usr/bin/env python3
"""Tidlig HDMI Framebuffer Boot- & Oppgraderings-splash (/dev/fb0) med Midio-logoen.

Kjøres av midio-bootsplash.service ~2 sekunder ut i oppstarten (før midio-firstboot og midio-hostd)
samt under OTA-oppdatering (run_self_update.sh):
  - Skjuler markørblink og bytter til blank VT7 (chvt 7) uten å avbinde fbcon (trygt sammen med Wayland og nød-TTY).
  - Viker automatisk dersom eph0-MDM kjører førstegangs oppsett på tty1 eller har egen ViewPoint Signage boot-splash.
  - Bruker ffmpeg + innebygd SVG med Midio-logoen når ffmpeg er installert.
  - Har 100 % ren Python stdlib PNG-fallback (zlib/struct på icon-192.png / icon-512.png) slik at
    Midio-logoen også vises på TV-en under aller første oppstart på Raspberry Pi OS Lite før apt har kjørt!
"""

from __future__ import annotations

import argparse
import html
import os
import shutil
import struct
import subprocess
import zlib
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent.parent
ICONS_DIR = ROOT_DIR / "app" / "static" / "icons"
FB_DEV = Path("/dev/fb0")
FB_SYS = Path("/sys/class/graphics/fb0")

MODE_CAPTIONS: dict[str, tuple[str, str]] = {
    "boot": ("Starter lyd- og møteromsmotor…", "Hi-Fi Multi-rom • Trådløs Skjermdeling"),
    "firstboot": ("Førstegangs oppsett pågår…", "Installerer Midio automatisk – ikke ta strømmen"),
    "updating": ("Oppdaterer Midio…", "Systemet starter automatisk på nytt om et øyeblikk"),
}


def _should_skip_fb0_splash() -> bool:
    """Unngår å overstyre eph0-MDM sin pågående firstboot-logg på tty1 eller aktiv Wayland-kiosk."""
    if Path("/etc/eph0-mdm").is_dir() and not Path("/var/lib/midio/.eph0_firstboot_complete").exists():
        return True
    if Path("/etc/systemd/system/eph0-boot-splash.service").is_file():
        return True
    systemctl_bin = shutil.which("systemctl")
    if systemctl_bin:
        try:
            res = subprocess.run(
                [systemctl_bin, "is-active", "--quiet", "eph0-room-signage.service"],
                capture_output=True,
                timeout=1.5,
                check=False,
            )
            if res.returncode == 0:
                return True
        except (OSError, subprocess.SubprocessError):
            pass
    return False


def silence_console_and_cursor() -> None:
    """Skjuler kjerne-/konsolltekst og blinkende markør fra HDMI-skjermen uten å avbinde fbcon."""
    dmesg_bin = shutil.which("dmesg")
    if dmesg_bin:
        try:
            subprocess.run([dmesg_bin, "-n", "1"], capture_output=True, timeout=1.5, check=False)
        except (OSError, subprocess.SubprocessError):
            pass

    cursor_blink = Path("/sys/class/graphics/fbcon/cursor_blink")
    if cursor_blink.is_file():
        try:
            cursor_blink.write_text("0\n", encoding="utf-8")
        except OSError:
            pass

    for tty_name in ("/dev/tty1", "/dev/tty7"):
        tty_p = Path(tty_name)
        if tty_p.exists():
            try:
                with open(tty_p, "wb") as fh:
                    fh.write(b"\033[?25l\033[?1c")
            except OSError:
                pass

    chvt_bin = shutil.which("chvt")
    if chvt_bin:
        try:
            subprocess.run([chvt_bin, "7"], capture_output=True, timeout=1.5, check=False)
        except (OSError, subprocess.SubprocessError):
            pass


def read_fb0_geometry() -> tuple[int, int, int, int] | None:
    """Returnerer (width, height, bpp, stride_bytes) for /dev/fb0."""
    if not FB_DEV.exists() or not os.access(FB_DEV, os.W_OK) or not FB_SYS.is_dir():
        return None
    try:
        vsize = (FB_SYS / "virtual_size").read_text(encoding="utf-8").strip()
        bpp = int((FB_SYS / "bits_per_pixel").read_text(encoding="utf-8").strip())
        w_s, h_s = vsize.split(",", 1)
        fb_w, fb_h = int(w_s), int(h_s)
        if fb_w <= 0 or fb_h <= 0 or bpp not in (16, 24, 32):
            return None
    except (OSError, ValueError):
        return None

    bytes_pp = bpp // 8
    stride = fb_w * bytes_pp
    stride_file = FB_SYS / "stride"
    if stride_file.is_file():
        try:
            st_val = int(stride_file.read_text(encoding="utf-8").strip())
            if st_val >= fb_w * bytes_pp:
                stride = st_val
        except (OSError, ValueError):
            pass
    return fb_w, fb_h, bpp, stride


def build_boot_splash_svg(mode: str = "boot", width: int = 1920, height: int = 1080, title: str = "Midio") -> str:
    """Bygger skarp 16:9 SVG boot-splash med den ekte vektoriserte Midio-logoen."""
    headline, subline = MODE_CAPTIONS.get(mode, MODE_CAPTIONS["boot"])
    clean_title = (title or "Midio").strip()[:48] or "Midio"
    safe_title = html.escape(clean_title)
    safe_head = html.escape(headline)
    safe_sub = html.escape(subline)
    # Skalér Midio-ikonet (512x512 -> 176x176 sentrert på x=960, y=424)
    icon_size = 176
    icon_x = 960 - (icon_size // 2)
    icon_y = 424 - (icon_size // 2)
    icon_scale = icon_size / 512.0

    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1920 1080" width="{int(width)}" height="{int(height)}" preserveAspectRatio="xMidYMid slice">
  <defs>
    <radialGradient id="spBg" cx="50%" cy="40%" r="65%">
      <stop offset="0%" stop-color="#141926"/>
      <stop offset="58%" stop-color="#080b12"/>
      <stop offset="100%" stop-color="#05060a"/>
    </radialGradient>
    <radialGradient id="spGlow" cx="50%" cy="39%" r="26%">
      <stop offset="0%" stop-color="#f59e0b" stop-opacity="0.22"/>
      <stop offset="100%" stop-color="#f59e0b" stop-opacity="0"/>
    </radialGradient>
    <linearGradient id="mbg" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="#1a1d28"/>
      <stop offset="100%" stop-color="#06070b"/>
    </linearGradient>
    <linearGradient id="macc" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="#fcd34d"/>
      <stop offset="50%" stop-color="#f59e0b"/>
      <stop offset="100%" stop-color="#ea580c"/>
    </linearGradient>
    <linearGradient id="spRing" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="#fcd34d"/>
      <stop offset="65%" stop-color="#f59e0b"/>
      <stop offset="100%" stop-color="#10b981"/>
    </linearGradient>
  </defs>

  <rect width="1920" height="1080" fill="url(#spBg)"/>
  <rect width="1920" height="1080" fill="url(#spGlow)"/>

  <!-- Dekorativ oppstartsring rundt Midio-logoen -->
  <circle cx="960" cy="424" r="122" fill="none" stroke="#1e2434" stroke-width="4.5"/>
  <path d="M 960 302 A 122 122 0 0 1 1082 424" fill="none" stroke="url(#spRing)" stroke-width="5.5" stroke-linecap="round"/>

  <!-- Offisiell Midio-logo (fra midio-icon.svg) -->
  <g transform="translate({icon_x},{icon_y}) scale({icon_scale:.6f})">
    <rect width="512" height="512" rx="116" fill="url(#mbg)"/>
    <rect x="8" y="8" width="496" height="496" rx="108" fill="none" stroke="#f59e0b" stroke-opacity="0.38" stroke-width="6"/>
    <path d="M 88 264 H 142 L 194 136 L 274 376 L 342 192 L 386 264 H 424" fill="none" stroke="url(#macc)" stroke-width="38" stroke-linecap="round" stroke-linejoin="round"/>
  </g>

  <text x="960" y="612" text-anchor="middle" fill="#f8fafc" font-family="DejaVu Sans, Liberation Sans, sans-serif" font-size="52" font-weight="900" letter-spacing="1.5">{safe_title}</text>
  <text x="960" y="662" text-anchor="middle" fill="#fbbf24" font-family="DejaVu Sans, Liberation Sans, sans-serif" font-size="23" font-weight="700">{safe_head}</text>
  <text x="960" y="700" text-anchor="middle" fill="#94a3b8" font-family="DejaVu Sans, Liberation Sans, sans-serif" font-size="18" font-weight="500">{safe_sub}</text>
</svg>
"""


def _render_via_ffmpeg(svg_text: str, fb_w: int, fb_h: int, bpp: int, stride: int) -> bool:
    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin:
        return False
    pix_fmt = "rgb565le" if bpp == 16 else ("bgr24" if bpp == 24 else "bgra")
    bytes_pp = bpp // 8
    row_bytes = fb_w * bytes_pp
    try:
        if stride == row_bytes:
            res = subprocess.run(
                [
                    ffmpeg_bin,
                    "-y",
                    "-nostdin",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-threads",
                    "1",
                    "-f",
                    "svg_pipe",
                    "-i",
                    "pipe:0",
                    "-vf",
                    f"scale={fb_w}:{fb_h}",
                    "-pix_fmt",
                    pix_fmt,
                    "-frames:v",
                    "1",
                    "-f",
                    "rawvideo",
                    str(FB_DEV),
                ],
                input=svg_text.encode("utf-8"),
                capture_output=True,
                timeout=8.0,
                check=False,
            )
            return res.returncode == 0

        res = subprocess.run(
            [
                ffmpeg_bin,
                "-nostdin",
                "-hide_banner",
                "-loglevel",
                "error",
                "-threads",
                "1",
                "-f",
                "svg_pipe",
                "-i",
                "pipe:0",
                "-vf",
                f"scale={fb_w}:{fb_h}",
                "-pix_fmt",
                pix_fmt,
                "-frames:v",
                "1",
                "-f",
                "rawvideo",
                "pipe:1",
            ],
            input=svg_text.encode("utf-8"),
            capture_output=True,
            timeout=8.0,
            check=False,
        )
        if res.returncode != 0 or len(res.stdout) < row_bytes * fb_h:
            return False
        pad = b"\x00" * (stride - row_bytes)
        raw = res.stdout
        with open(FB_DEV, "wb") as fb_out:
            for y in range(fb_h):
                off = y * row_bytes
                fb_out.write(raw[off : off + row_bytes])
                if pad:
                    fb_out.write(pad)
        return True
    except (OSError, subprocess.SubprocessError):
        return False


def _paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa = abs(p - a)
    pb = abs(p - b)
    pc = abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    if pb <= pc:
        return b
    return c


def _decode_png_rgba(png_path: Path) -> tuple[int, int, bytes] | None:
    """Ren stdlib PNG-dekoder (8-bit RGB og RGBA, ikke-interlaced) for firstboot uten ffmpeg."""
    if not png_path.is_file():
        return None
    try:
        data = png_path.read_bytes()
    except OSError:
        return None
    if len(data) < 33 or data[:8] != b"\x89PNG\r\n\x1a\n":
        return None

    pos = 8
    width = 0
    height = 0
    color_type = 0
    idat_parts: list[bytes] = []
    while pos + 8 <= len(data):
        length, ctype = struct.unpack(">I4s", data[pos : pos + 8])
        pos += 8
        if pos + length + 4 > len(data):
            return None
        chunk = data[pos : pos + length]
        pos += length + 4
        if ctype == b"IHDR":
            width, height, bit_depth, color_type, comp, filt, interlace = struct.unpack(">IIBBBBB", chunk[:13])
            if bit_depth != 8 or color_type not in (2, 6) or comp != 0 or filt != 0 or interlace != 0:
                return None
        elif ctype == b"IDAT":
            idat_parts.append(chunk)
        elif ctype == b"IEND":
            break

    if width <= 0 or height <= 0 or not idat_parts:
        return None

    channels = 4 if color_type == 6 else 3
    try:
        raw = zlib.decompress(b"".join(idat_parts))
    except zlib.error:
        return None

    scan_len = width * channels
    expected = height * (1 + scan_len)
    if len(raw) < expected:
        return None

    prev_row = bytearray(scan_len)
    rgba_out = bytearray(width * height * 4)
    in_off = 0
    out_off = 0
    for _ in range(height):
        ftype = raw[in_off]
        in_off += 1
        cur = bytearray(raw[in_off : in_off + scan_len])
        in_off += scan_len

        if ftype == 1:  # Sub
            for i in range(channels, scan_len):
                cur[i] = (cur[i] + cur[i - channels]) & 0xFF
        elif ftype == 2:  # Up
            for i in range(scan_len):
                cur[i] = (cur[i] + prev_row[i]) & 0xFF
        elif ftype == 3:  # Average
            for i in range(scan_len):
                left = cur[i - channels] if i >= channels else 0
                cur[i] = (cur[i] + ((left + prev_row[i]) >> 1)) & 0xFF
        elif ftype == 4:  # Paeth
            for i in range(scan_len):
                left = cur[i - channels] if i >= channels else 0
                up = prev_row[i]
                up_left = prev_row[i - channels] if i >= channels else 0
                cur[i] = (cur[i] + _paeth(left, up, up_left)) & 0xFF

        prev_row = cur
        if channels == 4:
            rgba_out[out_off : out_off + width * 4] = cur
            out_off += width * 4
        else:
            for x in range(width):
                si = x * 3
                rgba_out[out_off] = cur[si]
                rgba_out[out_off + 1] = cur[si + 1]
                rgba_out[out_off + 2] = cur[si + 2]
                rgba_out[out_off + 3] = 255
                out_off += 4

    return width, height, bytes(rgba_out)


def _pack_pixel(r: int, g: int, b: int, bpp: int) -> bytes:
    if bpp == 32:
        return bytes((b, g, r, 255))
    if bpp == 24:
        return bytes((b, g, r))
    val565 = ((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3)
    return struct.pack("<H", val565)


def _render_via_python_png_fallback(fb_w: int, fb_h: int, bpp: int, stride: int) -> bool:
    """Tegner Midio-logoen sentrert på #06070b til /dev/fb0 uten ffmpeg (for firstboot)."""
    icon_file = ICONS_DIR / ("icon-192.png" if fb_h <= 768 else "icon-512.png")
    if not icon_file.is_file():
        icon_file = ICONS_DIR / "icon-192.png"
    decoded = _decode_png_rgba(icon_file)
    if decoded is None:
        return False

    src_w, src_h, rgba = decoded
    target_dim = min(220 if fb_h >= 900 else 152, max(96, min(fb_w, fb_h) // 4))
    bg_r, bg_g, bg_b = 6, 7, 11
    bytes_pp = bpp // 8
    bg_px = _pack_pixel(bg_r, bg_g, bg_b, bpp)
    amber_px = _pack_pixel(245, 158, 11, bpp)
    track_px = _pack_pixel(30, 36, 52, bpp)
    pad_bytes = b"\x00" * max(0, stride - fb_w * bytes_pp)
    blank_row = (bg_px * fb_w) + pad_bytes

    x0 = (fb_w - target_dim) // 2
    y0 = max(24, (fb_h - target_dim) // 2 - 28)
    bar_w = min(240, max(120, target_dim + 32))
    bar_x0 = (fb_w - bar_w) // 2
    bar_fill_w = (bar_w * 3) // 5
    bar_y0 = min(fb_h - 16, y0 + target_dim + 38)
    bar_h = 5

    try:
        with open(FB_DEV, "wb") as fb_out:
            for y in range(fb_h):
                if y0 <= y < y0 + target_dim:
                    sy = min(src_h - 1, ((y - y0) * src_h) // target_dim)
                    row = bytearray(blank_row)
                    for dx in range(target_dim):
                        sx = min(src_w - 1, (dx * src_w) // target_dim)
                        si = (sy * src_w + sx) * 4
                        r, g, b, a = rgba[si], rgba[si + 1], rgba[si + 2], rgba[si + 3]
                        if a < 255:
                            inv = 255 - a
                            r = (r * a + bg_r * inv) // 255
                            g = (g * a + bg_g * inv) // 255
                            b = (b * a + bg_b * inv) // 255
                        di = (x0 + dx) * bytes_pp
                        row[di : di + bytes_pp] = _pack_pixel(r, g, b, bpp)
                    fb_out.write(row)
                elif bar_y0 <= y < bar_y0 + bar_h:
                    row = bytearray(blank_row)
                    l_start = bar_x0 * bytes_pp
                    l_mid = (bar_x0 + bar_fill_w) * bytes_pp
                    l_end = (bar_x0 + bar_w) * bytes_pp
                    row[l_start:l_mid] = amber_px * bar_fill_w
                    row[l_mid:l_end] = track_px * (bar_w - bar_fill_w)
                    fb_out.write(row)
                else:
                    fb_out.write(blank_row)
        return True
    except OSError:
        return False


def render_boot_splash(mode: str = "boot", title: str = "Midio") -> bool:
    if _should_skip_fb0_splash():
        return False
    silence_console_and_cursor()
    geom = read_fb0_geometry()
    if geom is None:
        return False
    fb_w, fb_h, bpp, stride = geom
    svg_doc = build_boot_splash_svg(mode=mode, width=fb_w, height=fb_h, title=title)
    if _render_via_ffmpeg(svg_doc, fb_w, fb_h, bpp, stride):
        return True
    return _render_via_python_png_fallback(fb_w, fb_h, bpp, stride)


def main() -> int:
    parser = argparse.ArgumentParser(description="Midio HDMI Framebuffer Boot Splash")
    parser.add_argument("--mode", choices=("boot", "firstboot", "updating"), default="boot")
    parser.add_argument("--title", default="Midio", help="Visningsnavn under Midio-logoen")
    parser.add_argument("--print-svg", action="store_true", help="Skriv SVG til stdout for testing")
    args = parser.parse_args()

    if args.print_svg:
        print(build_boot_splash_svg(mode=args.mode, title=args.title))
        return 0

    render_boot_splash(mode=args.mode, title=args.title)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

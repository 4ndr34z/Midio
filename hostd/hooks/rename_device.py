#!/usr/bin/env python3
"""Privilegert, smal hook for atomisk bytte av vertsnavn (.local) og visningsnavn fra Midio Admin.

Sikkerhetsprinsipper:
  - Streng RFC-1123 validering av vertsnavn (`^[a-z0-9]([a-z0-9-]{0,30}[a-z0-9])?$`) og sanitering av visningsnavn.
  - Ingen shell=True; alle systemkall utføres med eksplisitte argumentlister.
  - Rører ALDRI Let's Encrypt- eller eph0-MDM PKI-sertifikater — regenererer kun selvsignert lokalt TLS SAN.
  - Nekter å overskrive vertsnavn på eph0-MDM-administrert møteromsenhet med mindre `--force` gis eksplisitt.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

HOSTNAME_RE = re.compile(r"^[a-z0-9]([a-z0-9-]{0,30}[a-z0-9])?$")
UNSAFE_DISP_RE = re.compile(r'[\x00-\x1f\x7f"`$\\;]')

MIDIO_ROOT = Path("/opt/midio")
STATE_DIR = Path("/var/lib/midio")


def _run(cmd: list[str], timeout: float = 12.0) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)


def _update_env_file(env_path: Path, display_name: str) -> str:
    old_name = "Midio"
    if not env_path.is_file():
        return old_name
    lines = env_path.read_text(encoding="utf-8", errors="replace").splitlines()
    new_lines: list[str] = []
    found = False
    for ln in lines:
        if ln.startswith("MIDIO_DEVICE_NAME="):
            old_name = ln.split("=", 1)[1].strip().strip('"') or old_name
            new_lines.append(f"MIDIO_DEVICE_NAME={display_name}")
            found = True
        else:
            new_lines.append(ln)
    if not found:
        new_lines.insert(0, f"MIDIO_DEVICE_NAME={display_name}")
    tmp = env_path.with_suffix(".env.tmp")
    tmp.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o600)
    tmp.replace(env_path)
    return old_name


def _maybe_refresh_self_signed_tls(hostname: str) -> bool:
    """Regenererer kun /srv/midio/tls/midio.crt dersom aktivt sertifikat er selvsignert."""
    docker_bin = shutil.which("docker")
    if not docker_bin:
        return False
    chk = _run(
        [
            docker_bin,
            "exec",
            "midio-web",
            "python3",
            "-c",
            (
                "from pathlib import Path; from cryptography import x509; "
                "p = Path('/srv/midio/tls/midio.crt'); "
                "c = x509.load_pem_x509_certificate(p.read_bytes()) if p.is_file() else None; "
                "print('SELF' if (c is None or c.issuer == c.subject) else 'CA')"
            ),
        ],
        timeout=6.0,
    )
    if chk.returncode != 0 or chk.stdout.strip() != "SELF":
        return False

    san = f"DNS:{hostname}.local,DNS:midio.local,DNS:localhost,IP:127.0.0.1"
    gen = _run(
        [
            docker_bin,
            "exec",
            "midio-web",
            "sh",
            "-c",
            (
                f'RANDFILE=/tmp/.rnd openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 '
                f'-nodes -days 3650 -keyout /tmp/midio.key -out /tmp/midio.crt '
                f'-subj "/CN={hostname}.local" -addext "subjectAltName={san}" >/dev/null 2>&1 && '
                f'chmod 644 /tmp/midio.crt /tmp/midio.key && '
                f'cp -f /tmp/midio.crt /srv/midio/tls/midio.crt && '
                f'cp -f /tmp/midio.key /srv/midio/tls/midio.key && '
                f'rm -f /tmp/midio.crt /tmp/midio.key /tmp/.rnd'
            ),
        ],
        timeout=10.0,
    )
    if gen.returncode == 0:
        _run([docker_bin, "restart", "midio-nginx"], timeout=10.0)
        return True
    return False


def main() -> int:
    parser = argparse.ArgumentParser(description="Midio Device & mDNS Hostname Updater")
    parser.add_argument("--hostname", required=True)
    parser.add_argument("--display-name", required=True)
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()

    clean_host = args.hostname.strip().lower().removesuffix(".local").removesuffix(".lan")
    if not HOSTNAME_RE.match(clean_host):
        print(json.dumps({"ok": False, "error": "Ugyldig vertsnavn (bruk kun a-z, 0-9 og bindestrek, 1–32 tegn)."}))
        return 1

    clean_disp = " ".join(UNSAFE_DISP_RE.sub("", args.display_name).split())[:40]
    if len(clean_disp) < 2:
        print(json.dumps({"ok": False, "error": "Visningsnavn må være minst 2 tegn."}))
        return 1

    if Path("/etc/eph0-mdm/state.json").is_file() and not args.force:
        print(
            json.dumps(
                {
                    "ok": False,
                    "error": "Enheten administreres av eph0-MDM. Endre rom- og enhetsnavn fra MDM-portalen.",
                }
            )
        )
        return 1

    try:
        # 1. Systemvertsnavn + /etc/hosts + Avahi (.local)
        Path("/etc/hostname").write_text(f"{clean_host}\n", encoding="utf-8")
        if shutil.which("hostnamectl"):
            _run(["hostnamectl", "set-hostname", clean_host])
        elif shutil.which("hostname"):
            _run(["hostname", clean_host])

        hosts_path = Path("/etc/hosts")
        if hosts_path.is_file():
            h_lines = hosts_path.read_text(encoding="utf-8", errors="replace").splitlines()
            replaced = False
            out_h: list[str] = []
            for ln in h_lines:
                if ln.lstrip().startswith("127.0.1.1"):
                    out_h.append(f"127.0.1.1\t{clean_host}")
                    replaced = True
                else:
                    out_h.append(ln)
            if not replaced:
                out_h.append(f"127.0.1.1\t{clean_host}")
            hosts_path.write_text("\n".join(out_h) + "\n", encoding="utf-8")

        if shutil.which("systemctl"):
            _run(["systemctl", "restart", "avahi-daemon"])

        # 2. Oppdater .env og systemd-enheter
        old_disp = _update_env_file(MIDIO_ROOT / ".env", clean_disp)

        hostd_unit = Path("/etc/systemd/system/midio-hostd.service")
        if hostd_unit.is_file():
            txt = hostd_unit.read_text(encoding="utf-8", errors="replace")
            txt = re.sub(
                r"^Environment=\"?MIDIO_DEVICE_NAME=.*$",
                f'Environment="MIDIO_DEVICE_NAME={clean_disp}"',
                txt,
                flags=re.MULTILINE,
            )
            hostd_unit.write_text(txt, encoding="utf-8")

        shairport_cfg = Path("/etc/shairport-sync.conf")
        if shairport_cfg.is_file():
            stxt = shairport_cfg.read_text(encoding="utf-8", errors="replace")
            stxt = re.sub(r'(?m)^(\s*)name\s*=\s*"[^"]*";', rf'\1name = "{clean_disp}";', stxt, count=1)
            stxt = re.sub(r'(?m)^(\s*)pipe_name\s*=\s*"[^"]*";', r'\1pipe_name = "/run/midio/shairport-meta";', stxt)
            shairport_cfg.write_text(stxt, encoding="utf-8")

        for ls_path in (
            Path("/etc/systemd/system/midio-librespot.service"),
            Path("/etc/systemd/system/librespot.service"),
        ):
            if ls_path.is_file():
                ltxt = ls_path.read_text(encoding="utf-8", errors="replace")
                ltxt = re.sub(r'--name\s+"[^"]*"', f'--name "{clean_disp}"', ltxt)
                ls_path.write_text(ltxt, encoding="utf-8")

        dlna_unit = Path("/etc/systemd/system/midio-dlna.service")
        if dlna_unit.is_file():
            dtxt = dlna_unit.read_text(encoding="utf-8", errors="replace")
            dtxt = re.sub(r'-f\s+"[^"]*"', f'-f "{clean_disp} TV (DLNA)"', dtxt)
            dlna_unit.write_text(dtxt, encoding="utf-8")

        splash_unit = Path("/etc/systemd/system/midio-bootsplash.service")
        if splash_unit.is_file():
            btxt = splash_unit.read_text(encoding="utf-8", errors="replace")
            btxt = re.sub(r'--title="[^"]*"', f'--title="{clean_disp}"', btxt)
            splash_unit.write_text(btxt, encoding="utf-8")

        owntone_cfg = STATE_DIR / "owntone.conf"
        if owntone_cfg.is_file():
            otxt = owntone_cfg.read_text(encoding="utf-8", errors="replace")
            otxt = re.sub(r'^airplay\s+"[^"]*"\s*\{', f'airplay "{clean_disp}" {{', otxt, count=1, flags=re.MULTILINE)
            owntone_cfg.write_text(otxt, encoding="utf-8")

        # 3. Oppdater standard romnavn og hotspot-SSID hvis de fremdeles matcher forrige standardnavn
        hs_cfg = STATE_DIR / "hotspot_config.json"
        if hs_cfg.is_file():
            try:
                hd = json.loads(hs_cfg.read_text(encoding="utf-8"))
                if hd.get("ssid") in {f"{old_disp[:22].strip()} Wi-Fi", "Midio Wi-Fi", ""}:
                    hd["ssid"] = f"{clean_disp[:22].strip()} Wi-Fi"
                    hs_cfg.write_text(json.dumps(hd, ensure_ascii=False, indent=2), encoding="utf-8")
            except (OSError, ValueError):
                pass

        cf_cfg = STATE_DIR / "conference_config.json"
        if cf_cfg.is_file():
            try:
                cd = json.loads(cf_cfg.read_text(encoding="utf-8"))
                if cd.get("room_name") in {f"{old_disp} TV", "Midio TV", ""}:
                    cd["room_name"] = f"{clean_disp} TV"
                    cf_cfg.write_text(json.dumps(cd, ensure_ascii=False, indent=2), encoding="utf-8")
            except (OSError, ValueError):
                pass

        # 4. Oppdater selvsignert TLS SAN (kun hvis ikke Let's Encrypt / PKI)
        tls_updated = _maybe_refresh_self_signed_tls(clean_host)

        # 5. Reload tjenester i bakgrunnen slik at RPC-svaret rekker å returnere først
        if shutil.which("systemctl"):
            _run(["systemctl", "daemon-reload"])
            _run(["systemctl", "restart", "shairport-sync"])
            _run(["systemctl", "restart", "midio-librespot.service"])
            if _run(["systemctl", "is-active", "--quiet", "midio-dlna.service"]).returncode == 0:
                _run(["systemctl", "restart", "midio-dlna.service"])

        if shutil.which("docker"):
            _run(["docker", "restart", "midio-owntone"], timeout=10.0)

        print(
            json.dumps(
                {
                    "ok": True,
                    "hostname": clean_host,
                    "fqdn_local": f"{clean_host}.local",
                    "display_name": clean_disp,
                    "tls_san_updated": tls_updated,
                }
            )
        )
        return 0
    except Exception as exc:
        print(json.dumps({"ok": False, "error": f"Kunne ikke oppdatere enhetsnavn: {exc}"}))
        return 1


if __name__ == "__main__":
    sys.exit(main())

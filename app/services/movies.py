"""Tjenestelag i Flask (midio-web) for Filmbibliotek & DVD-ROM.

Håndterer:
- Kryptert lagring av SMB/NFS Film-NAS-konfigurasjon i PostgreSQL (`app_settings.movie_nas_config`).
- Strømmebro mot `/run/midio/movie_stream.sock` på verten (`midio-hostd`) for sanntids remux/transkoding.
- Sikker stivalidering for direkte HTTP 206 byte-range avspilling av nettleser-native H.264/AAC MP4-filer.
"""

from __future__ import annotations

import json
import os
import re
import socket
import urllib.parse
from pathlib import Path
from typing import Any, Iterator

from app.services.nas_music import decrypt_nas_secret, encrypt_nas_secret
from app.validators import ValidationError

_HLS_SID_RE = re.compile(r"^[a-zA-Z0-9_-]{8,48}$")
_HLS_SEG_RE = re.compile(r"^seg_\d{5}\.ts$")


def resolve_hls_segment_file(sid: str, seg_name: str) -> Path | None:
    """Returnerer verifisert lokal HLS MPEG-TS segmentfil i /run/midio/movie_hls/<sid>/."""
    clean_sid = (sid or "").strip()
    clean_seg = (seg_name or "").strip()
    if not _HLS_SID_RE.match(clean_sid) or not _HLS_SEG_RE.match(clean_seg):
        return None
    run_dir = Path(os.getenv("MIDIO_RUN_DIR", "/run/midio"))
    hls_base = run_dir / "movie_hls"
    if not hls_base.is_dir():
        return None
    try:
        base_res = hls_base.resolve(strict=True)
        cand = (base_res / clean_sid / clean_seg).resolve(strict=True)
        if cand.is_file() and cand.is_relative_to(base_res):
            return cand
    except OSError:
        return None
    return None


def rewrite_hls_playlist_urls(m3u8_text: str, sid: str, mt_token: str = "") -> str:
    """Omskriver segmentstier i FFmpeg index.m3u8 og tvinger start ved 0.0s på iOS Safari / Android."""
    clean_sid = urllib.parse.quote((sid or "").strip(), safe="")
    qs = f"?mt={urllib.parse.quote(mt_token, safe='')}" if mt_token else ""
    out_lines: list[str] = []
    injected_start = False
    has_start = "#EXT-X-START:" in (m3u8_text or "")

    for raw_ln in (m3u8_text or "").splitlines():
        ln = raw_ln.strip()
        if not ln:
            continue
        out_lines.append(ln)
        if ln == "#EXTM3U" and not has_start and not injected_start:
            out_lines.append("#EXT-X-START:TIME-OFFSET=0,PRECISE=YES")
            injected_start = True
        elif _HLS_SEG_RE.match(ln):
            out_lines[-1] = f"/api/player/movies/hls/{clean_sid}/{ln}{qs}"

    return "\n".join(out_lines) + "\n"


def _safe_is_dir(p: Path) -> bool:
    try:
        return p.is_dir()
    except OSError:
        return False


def get_web_movie_roots() -> list[Path]:
    roots = [
        Path(os.getenv("MIDIO_MOVIES_DIR", "/var/lib/midio/movies")),
        Path(os.getenv("MIDIO_MOVIES_NAS_DIR", "/var/lib/midio/movies-nas")),
    ]
    return [r for r in roots if _safe_is_dir(r)]


def resolve_direct_web_movie_file(source_kind: str, rel_path: str) -> Path | None:
    """Returnerer verifisert lokal container-sti dersom filen kan sendes direkte med HTTP 206 Range."""
    clean_rel = (rel_path or "").strip().lstrip("/")
    if not clean_rel or ".." in clean_rel.split("/"):
        return None
    base = (
        Path(os.getenv("MIDIO_MOVIES_NAS_DIR", "/var/lib/midio/movies-nas"))
        if source_kind == "nas"
        else Path(os.getenv("MIDIO_MOVIES_DIR", "/var/lib/midio/movies"))
    )
    if not _safe_is_dir(base):
        return None
    try:
        base_res = base.resolve(strict=True)
        cand_res = (base_res / clean_rel).resolve(strict=True)
        if cand_res.is_file() and cand_res.is_relative_to(base_res):
            return cand_res
    except OSError:
        return None
    return None


def resolve_web_poster_file(movie_uid: str) -> Path | None:
    uid = (movie_uid or "").strip()
    if not uid or "/" in uid or "\\" in uid or ".." in uid:
        return None
    posters_dir = Path(os.getenv("MIDIO_MOVIE_POSTERS_DIR", "/var/lib/midio/movie-posters"))
    if not posters_dir.is_dir():
        return None
    try:
        base_res = posters_dir.resolve(strict=True)
        cand = (base_res / f"{uid}.jpg").resolve(strict=True)
        if cand.is_file() and cand.is_relative_to(base_res):
            return cand
    except OSError:
        return None
    return None


def open_hostd_movie_stream(req_payload: dict[str, Any]) -> tuple[dict[str, Any], Iterator[bytes]]:
    """Kobler til /run/midio/movie_stream.sock og returnerer (header_dict, byte_chunk_iterator)."""
    run_dir = Path(os.getenv("MIDIO_RUN_DIR", "/run/midio"))
    sock_path = run_dir / "movie_stream.sock"
    if not sock_path.exists():
        raise ValidationError("Videostrømmetjenesten på Midio er ikke klar ennå.")

    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(24.0)
    try:
        sock.connect(str(sock_path))
        line = json.dumps(req_payload, ensure_ascii=False) + "\n"
        sock.sendall(line.encode("utf-8"))

        hdr_buf = b""
        while b"\n" not in hdr_buf and len(hdr_buf) < 4096:
            chunk = sock.recv(1024)
            if not chunk:
                break
            hdr_buf += chunk
        if b"\n" not in hdr_buf:
            sock.close()
            raise ValidationError("Fikk ikke svar fra FFmpeg-strømmemotoren.")

        hdr_raw, remainder = hdr_buf.split(b"\n", 1)
        header = json.loads(hdr_raw.decode("utf-8", errors="replace"))
        if not header.get("ok"):
            sock.close()
            raise ValidationError(str(header.get("error") or "Kunne ikke starte videostrøm."))
    except ValidationError:
        raise
    except (OSError, ValueError) as exc:
        try:
            sock.close()
        except OSError:
            pass
        raise ValidationError(f"Videostrøm feilet: {exc}") from exc

    sock.settimeout(60.0)

    def _iter_chunks() -> Iterator[bytes]:
        try:
            if remainder:
                yield remainder
            while True:
                data = sock.recv(65536)
                if not data:
                    break
                yield data
        except OSError:
            pass
        finally:
            try:
                sock.close()
            except OSError:
                pass

    return header, _iter_chunks()


def load_movie_nas_config(conn: Any) -> dict[str, Any]:
    from app.services.nas_music import normalize_smb_connections_store

    with conn.cursor() as cur:
        cur.execute("SELECT value_json FROM app_settings WHERE key = 'movie_nas_config' LIMIT 1")
        row = cur.fetchone()
    raw = (row.get("value_json") if isinstance(row, dict) else (row[0] if row else None)) or {}
    return normalize_smb_connections_store(raw)


def public_movie_nas_config(cfg: dict[str, Any], mount_status: dict[str, Any] | None = None) -> dict[str, Any]:
    from app.services.nas_music import public_smb_connections_view

    return public_smb_connections_view(cfg, mount_status=mount_status)


def save_movie_nas_config(conn: Any, payload: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Lagrer kryptert Film-NAS-konfigurasjon (støtter flere SMB/NFS-tilkoblinger) og returnerer (db_cfg, mount_rpc_cfg)."""
    from app.services.nas_music import mutate_smb_connections_store

    existing = load_movie_nas_config(conn)
    action = str(payload.get("action") or "upsert").strip().lower()
    if action in {"upsert", "add"} and payload.get("enabled", True) is not False and not isinstance(payload.get("connections"), list):
        if not str(payload.get("host") or "").strip() and not str(payload.get("share") or "").strip() and not payload.get("id"):
            raise ValidationError("Skriv inn serveradresse og delt mappe (f.eks. 192.168.16.10 og Filmer).")
    new_cfg, mount_cfg = mutate_smb_connections_store(existing, payload)

    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO app_settings (key, value_json, updated_at)
            VALUES ('movie_nas_config', %s::jsonb, NOW())
            ON CONFLICT (key) DO UPDATE SET
                value_json = EXCLUDED.value_json,
                updated_at = NOW()
            """,
            (json.dumps(new_cfg, ensure_ascii=False),),
        )
    conn.commit()
    return new_cfg, mount_cfg


def clear_movie_nas_enabled(conn: Any, slot_id: str = "") -> dict[str, Any]:
    from app.services.nas_music import mutate_smb_connections_store

    existing = load_movie_nas_config(conn)
    clean_slot = str(slot_id or "").strip().lower()
    payload: dict[str, Any] = {"action": "disconnect", "enabled": False}
    if clean_slot:
        payload["id"] = clean_slot
    new_cfg, mount_cfg = mutate_smb_connections_store(existing, payload)
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO app_settings (key, value_json, updated_at)
            VALUES ('movie_nas_config', %s::jsonb, NOW())
            ON CONFLICT (key) DO UPDATE SET
                value_json = EXCLUDED.value_json,
                updated_at = NOW()
            """,
            (json.dumps(new_cfg, ensure_ascii=False),),
        )
    conn.commit()
    return mount_cfg

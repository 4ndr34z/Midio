"""«Følg meg i huset» – 100 % lokal Bluetooth RSSI Nærhets-Handoff mellom sammenkoblede Midio-bokser.

Sammenligner lokal Bluetooth-signalstyrke (RSSI i dBm) på en valgt personlig enhet (smartklokke, telefon,
hodetelefoner eller BLE-brikke) mellom Midio-bokser på LAN (f.eks. stue.local <-> kjokken.local).
Har innebygd A2DP-lydvern (skanner aldri mens klassisk Bluetooth-høyttaler spiller A2DP) samt streng
anti-pendlingshysterese (+9 dB margin i minst 12 sekunder + 25 sekunders hviletid etter rombytte).
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

logger = logging.getLogger("midio.follow_me")

_MAC_RE = re.compile(r"^([0-9A-F]{2}:){5}[0-9A-F]{2}$", re.IGNORECASE)
_DEV_FOUND_RE = re.compile(
    r"dev_found:\s+([0-9A-Fa-f:]{17})\s+type\s+([^\s]+(?:\s+[^\s]+)?)\s+rssi\s+(-?\d+)",
    re.IGNORECASE,
)


def hash_mac_for_lan(mac: str) -> str:
    """Returnerer SHA-256-forkortet nøkkel så rå Bluetooth-MAC aldri trenger å lekke i klartekst på nettverket."""
    norm = (mac or "").strip().upper()
    if not _MAC_RE.match(norm):
        return ""
    return hashlib.sha256(f"midio-follow-v1::{norm}".encode("utf-8")).hexdigest()[:24]


class FollowMeProximityCoordinator:
    """Måler lokal Bluetooth RSSI og koordinerer myk handoff når brukeren bytter rom."""

    def __init__(
        self,
        *,
        state_dir: Path,
        self_node_label: str,
        is_simulator: bool = False,
        is_bt_audio_busy_cb: Callable[[], bool] | None = None,
        on_handoff_target_cb: Callable[[str], None] | None = None,
    ) -> None:
        self.state_dir = state_dir
        self.config_path = self.state_dir / "follow_me_config.json"
        self.self_node_label = self_node_label or "Midio"
        self.is_simulator = is_simulator
        self._is_bt_audio_busy_cb = is_bt_audio_busy_cb
        self._on_handoff_target_cb = on_handoff_target_cb

        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._cfg: dict[str, Any] = {
            "enabled": False,
            "tracked_mac": "",
            "tracked_label": "",
            "margin_db": 9,
            "dwell_sec": 12,
            "cooldown_sec": 25,
            "mode": "move",  # move | expand
        }
        self._local_rssi_by_hash: dict[str, tuple[int, float]] = {}  # mac_hash -> (rssi_dbm, ts)
        self._recent_discovered: list[dict[str, Any]] = []
        self._peer_readings: dict[str, dict[str, Any]] = {}  # peer_id -> {name, host, rssi_dbm, ts}
        self._active_owner_id = "self"
        self._candidate_owner_id = ""
        self._candidate_since_ts = 0.0
        self._last_handoff_ts = 0.0

        self._load()
        self._thread = threading.Thread(target=self._scan_loop, name="midio-follow-me", daemon=True)
        self._thread.start()

    def _load(self) -> None:
        if not self.config_path.is_file():
            return
        try:
            raw = json.loads(self.config_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                self._apply_cfg_locked(raw)
        except (OSError, ValueError):
            pass

    def _apply_cfg_locked(self, raw: dict[str, Any]) -> None:
        if "enabled" in raw:
            self._cfg["enabled"] = bool(raw["enabled"])
        if "tracked_mac" in raw:
            m = str(raw.get("tracked_mac") or "").strip().upper()
            if not m:
                self._cfg["tracked_mac"] = ""
            elif _MAC_RE.match(m):
                self._cfg["tracked_mac"] = m
            else:
                raise ValueError("Ugyldig Bluetooth MAC-adresse (forventet XX:XX:XX:XX:XX:XX).")
        if "tracked_label" in raw:
            self._cfg["tracked_label"] = str(raw.get("tracked_label") or "").strip()[:64]
        if "margin_db" in raw and raw["margin_db"] is not None:
            self._cfg["margin_db"] = max(4, min(24, int(raw["margin_db"])))
        if "dwell_sec" in raw and raw["dwell_sec"] is not None:
            self._cfg["dwell_sec"] = max(6, min(60, int(raw["dwell_sec"])))
        if "cooldown_sec" in raw and raw["cooldown_sec"] is not None:
            self._cfg["cooldown_sec"] = max(10, min(120, int(raw["cooldown_sec"])))
        if "mode" in raw:
            md = str(raw.get("mode") or "move").strip().lower()
            if md in {"move", "expand"}:
                self._cfg["mode"] = md

    def configure(self, raw: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self._apply_cfg_locked(raw)
            try:
                self.state_dir.mkdir(parents=True, exist_ok=True)
                tmp = self.config_path.with_suffix(".json.tmp")
                tmp.write_text(json.dumps(self._cfg, ensure_ascii=False, indent=2), encoding="utf-8")
                os.chmod(tmp, 0o600)
                tmp.replace(self.config_path)
            except OSError:
                pass
        return self.status()

    def scan_nearby_devices(self, timeout_sec: float = 4.2) -> list[dict[str, Any]]:
        """Kjører et kort Bluetooth LE/BR-EDR-skann og returnerer enheter sortert etter sterkest RSSI."""
        if self.is_simulator:
            demo = [
                {"mac": "AA:BB:CC:11:22:33", "name": "Andreas sin Smartklokke", "rssi_dbm": -44, "type": "LE"},
                {"mac": "AA:BB:CC:44:55:66", "name": "iPhone (Nærhet)", "rssi_dbm": -58, "type": "BR/EDR"},
            ]
            now = time.time()
            with self._lock:
                self._recent_discovered = demo
                for d in demo:
                    self._local_rssi_by_hash[hash_mac_for_lan(d["mac"])] = (int(d["rssi_dbm"]), now)
            return list(demo)

        if self._is_bt_audio_busy_cb and self._is_bt_audio_busy_cb():
            # Når en Bluetooth-høyttaler spiller A2DP, bruk kun passiv LE-skanning (-l) så lydstrømmen aldri hakker
            flags = ["-l"]
        else:
            flags = ["-l", "-b"]

        found: dict[str, dict[str, Any]] = {}
        for fl in flags:
            cmd = ["sudo", "-n", "/usr/bin/btmgmt", "find", fl]
            try:
                res = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    timeout=max(2.0, min(6.0, timeout_sec / len(flags) + 1.2)),
                    check=False,
                )
                out = (res.stdout or "") + "\n" + (res.stderr or "")
                self._parse_btmgmt_output(out, found)
            except subprocess.TimeoutExpired as exc:
                raw_out = ""
                if exc.stdout:
                    raw_out += exc.stdout.decode("utf-8", errors="ignore") if isinstance(exc.stdout, bytes) else str(exc.stdout)
                if exc.stderr:
                    raw_out += "\n" + (exc.stderr.decode("utf-8", errors="ignore") if isinstance(exc.stderr, bytes) else str(exc.stderr))
                self._parse_btmgmt_output(raw_out, found)
            except Exception:
                continue

        items = sorted(found.values(), key=lambda d: int(d["rssi_dbm"]), reverse=True)[:20]
        now = time.time()
        with self._lock:
            if items:
                self._recent_discovered = items
            for d in items:
                mh = hash_mac_for_lan(d["mac"])
                if mh:
                    self._local_rssi_by_hash[mh] = (int(d["rssi_dbm"]), now)
        return items

    @staticmethod
    def _parse_btmgmt_output(text: str, acc: dict[str, dict[str, Any]]) -> None:
        last_mac = ""
        for raw_ln in (text or "").splitlines():
            ln = raw_ln.strip()
            m = _DEV_FOUND_RE.search(ln)
            if m:
                mac = m.group(1).upper()
                dtype = m.group(2).strip()
                rssi = int(m.group(3))
                last_mac = mac
                prev = acc.get(mac)
                if prev is None or rssi > int(prev["rssi_dbm"]):
                    acc[mac] = {
                        "mac": mac,
                        "name": prev["name"] if prev and prev.get("name") else f"Bluetooth ({mac[-5:]})",
                        "rssi_dbm": rssi,
                        "type": dtype,
                    }
            elif ln.lower().startswith("name ") and last_mac and last_mac in acc:
                nm = ln[5:].strip()[:64]
                if nm:
                    acc[last_mac]["name"] = nm

    def get_local_tracked_reading(self) -> dict[str, Any]:
        now = time.time()
        with self._lock:
            mac = str(self._cfg["tracked_mac"])
            mh = hash_mac_for_lan(mac)
            rec = self._local_rssi_by_hash.get(mh) if mh else None
            fresh = bool(rec and (now - rec[1]) <= 28.0)
            return {
                "tracked_hash": mh,
                "rssi_dbm": int(rec[0]) if fresh and rec else None,
                "updated_at": float(rec[1]) if rec else 0.0,
                "fresh": fresh,
            }

    def get_rssi_for_hash(self, mac_hash: str) -> dict[str, Any]:
        """Brukes av sammenkoblede Midio-naboer over HMAC-signert LAN for å sammenligne RSSI."""
        clean_h = (mac_hash or "").strip().lower()[:24]
        now = time.time()
        with self._lock:
            rec = self._local_rssi_by_hash.get(clean_h)
            fresh = bool(rec and (now - rec[1]) <= 28.0)
            return {
                "mac_hash": clean_h,
                "rssi_dbm": int(rec[0]) if (fresh and rec) else None,
                "updated_at": float(rec[1]) if rec else 0.0,
                "fresh": fresh,
            }

    def ingest_reading_for_simulation(self, *, local_rssi: int | None, peer_id: str = "", peer_name: str = "", peer_host: str = "", peer_rssi: int | None = None, now_ts: float | None = None) -> str | None:
        """Oppdaterer lokal/peer RSSI og kjører hysterese-evaluering (brukes både i produksjon og i E2E-tester)."""
        ts = float(now_ts if now_ts is not None else time.time())
        with self._lock:
            mh = hash_mac_for_lan(str(self._cfg["tracked_mac"]))
            if mh and local_rssi is not None:
                self._local_rssi_by_hash[mh] = (int(local_rssi), ts)
            if peer_id:
                self._peer_readings[peer_id] = {
                    "peer_id": peer_id,
                    "name": peer_name or peer_id,
                    "host": peer_host,
                    "rssi_dbm": int(peer_rssi) if peer_rssi is not None else None,
                    "updated_at": ts,
                }
        return self.evaluate_handoff(now_ts=ts)

    def update_peer_readings(self, readings: list[dict[str, Any]]) -> str | None:
        now = time.time()
        with self._lock:
            for r in readings:
                pid = str(r.get("peer_id") or "").strip()
                if not pid:
                    continue
                rssi_val = r.get("rssi_dbm")
                self._peer_readings[pid] = {
                    "peer_id": pid,
                    "name": str(r.get("name") or pid)[:48],
                    "host": str(r.get("host") or "")[:96],
                    "rssi_dbm": int(rssi_val) if isinstance(rssi_val, (int, float)) else None,
                    "updated_at": float(r.get("updated_at") or now),
                }
        return self.evaluate_handoff(now_ts=now)

    def evaluate_handoff(self, now_ts: float | None = None) -> str | None:
        """Returnerer mål-owner ('self' eller peer_id) kun dersom hysterese (+margin_db i >= dwell_sec) er oppfylt."""
        now = float(now_ts if now_ts is not None else time.time())
        triggered_target: str | None = None

        with self._lock:
            if not self._cfg["enabled"] or not self._cfg["tracked_mac"]:
                return None
            margin = int(self._cfg["margin_db"])
            dwell = float(self._cfg["dwell_sec"])
            cooldown = float(self._cfg["cooldown_sec"])
            if (now - self._last_handoff_ts) < cooldown:
                return None

            mh = hash_mac_for_lan(str(self._cfg["tracked_mac"]))
            candidates: dict[str, int] = {}
            loc_rec = self._local_rssi_by_hash.get(mh)
            if loc_rec and (now - loc_rec[1]) <= 28.0:
                candidates["self"] = int(loc_rec[0])

            for pid, pinfo in self._peer_readings.items():
                pr = pinfo.get("rssi_dbm")
                pts = float(pinfo.get("updated_at") or 0.0)
                if isinstance(pr, int) and (now - pts) <= 28.0:
                    candidates[pid] = pr

            if len(candidates) < 2:
                return None

            best_id, best_rssi = max(candidates.items(), key=lambda kv: kv[1])
            cur_owner = self._active_owner_id if self._active_owner_id in candidates else "self"
            cur_rssi = candidates.get(cur_owner, -105)

            if best_id == cur_owner or (best_rssi - cur_rssi) < margin:
                self._candidate_owner_id = ""
                self._candidate_since_ts = 0.0
                return None

            if self._candidate_owner_id != best_id:
                self._candidate_owner_id = best_id
                self._candidate_since_ts = now
                return None

            if (now - self._candidate_since_ts) >= dwell:
                self._active_owner_id = best_id
                self._last_handoff_ts = now
                self._candidate_owner_id = ""
                self._candidate_since_ts = 0.0
                triggered_target = best_id

        if triggered_target is not None and self._on_handoff_target_cb is not None:
            try:
                self._on_handoff_target_cb(triggered_target)
            except Exception as exc:
                logger.warning("Follow-Me handoff-feil: %s", exc)
        return triggered_target

    def status(self) -> dict[str, Any]:
        loc = self.get_local_tracked_reading()
        with self._lock:
            peers_list = list(self._peer_readings.values())
            return {
                "enabled": bool(self._cfg["enabled"]),
                "config": dict(self._cfg),
                "tracked_hash": loc["tracked_hash"],
                "local_rssi_dbm": loc["rssi_dbm"],
                "local_fresh": loc["fresh"],
                "active_owner_id": self._active_owner_id,
                "candidate_owner_id": self._candidate_owner_id,
                "peers": peers_list,
                "discovered": list(self._recent_discovered),
            }

    def _scan_loop(self) -> None:
        while not self._stop_event.is_set():
            with self._lock:
                want = bool(self._cfg["enabled"] and self._cfg["tracked_mac"])
            if want and not self.is_simulator:
                self.scan_nearby_devices(timeout_sec=3.2)
            self._stop_event.wait(8.5)

    def shutdown(self) -> None:
        self._stop_event.set()

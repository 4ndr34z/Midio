"""Enhetstester for volumpersistering og beskyttelse mot uønskede volumhopp på AirPlay 2-høyttalere."""

from __future__ import annotations

import json
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from hostd.backends.airplay_sender import OwnToneMultiroomController
from hostd.daemon import MidioStateEngine


class FakeOwnToneServer:
    """Simulerer OwnTone 29.4 REST API inkl. database.db-etterslep, Midio Synk og HomePod RTSP-volumhopp."""

    def __init__(self) -> None:
        self.state = "stop"
        self.item_id = 0
        self.simulate_homepod_rtsp_jump_to: int | None = None
        self.simulate_synk_relvol_spike: bool = False
        self.volume_history_before_play: list[dict[str, int]] = []
        self.outputs: dict[str, dict[str, Any]] = {
            "100": {
                "id": "100",
                "name": "Midio Synk",
                "type": "fifo",
                "selected": False,
                "volume": 100,
                "offset_ms": -900,
            },
            "3248564643509": {
                "id": "3248564643509",
                "name": "Kjøkken",
                "type": "AirPlay 2",
                "selected": True,
                "volume": 77,
                "requires_auth": False,
            },
            "57717317630140": {
                "id": "57717317630140",
                "name": "Kjøkken 2",
                "type": "AirPlay 2",
                "selected": True,
                "volume": 32,
                "requires_auth": False,
            },
        }

    def handle_api(
        self,
        path: str,
        method: str = "GET",
        payload: dict[str, Any] | None = None,
        timeout: float = 3.0,
    ) -> tuple[int, Any]:
        if path == "/api/config":
            return 200, {"version": "29.4"}
        if path == "/api/player":
            return 200, {"state": self.state, "volume": 100, "item_id": self.item_id}
        if path == "/api/player/play" and method == "PUT":
            self.state = "play"
            return 204, {}
        if path == "/api/player/stop" and method == "PUT":
            self.state = "stop"
            return 204, {}
        if path == "/api/queue/clear" and method == "PUT":
            return 204, {}
        if path == "/api/outputs" and method == "GET":
            return 200, {"outputs": [dict(v) for v in self.outputs.values()]}
        if path.startswith("/api/outputs/") and method == "PUT":
            oid = path.split("/api/outputs/", 1)[1]
            out = self.outputs.get(oid)
            if out is None:
                return 404, {}
            body = payload or {}
            prev_sel = bool(out.get("selected"))
            if "selected" in body:
                out["selected"] = bool(body["selected"])
            if "volume" in body:
                out["volume"] = int(body["volume"])
            if "offset_ms" in body:
                out["offset_ms"] = int(body["offset_ms"])
            if oid == "100" and self.simulate_synk_relvol_spike and not prev_sel and out["selected"]:
                # Simuler uønsket OwnTone relvol-skalering når en 100 %-utgang skrus på
                self.outputs["3248564643509"]["volume"] = 89
            return 204, {}
        if path.startswith("/api/queue/items/add") and method == "POST":
            self.volume_history_before_play.append(
                {k: int(v["volume"]) for k, v in self.outputs.items()}
            )
            self.state = "play"
            self.item_id += 1
            if self.simulate_homepod_rtsp_jump_to is not None:
                self.outputs["3248564643509"]["volume"] = int(self.simulate_homepod_rtsp_jump_to)
            return 200, {"count": 1}
        return 200, {}


class SpeakerVolumePersistenceTests(unittest.TestCase):
    def _make_prod_controller(self, state_dir: Path, fake: FakeOwnToneServer) -> OwnToneMultiroomController:
        with patch.object(OwnToneMultiroomController, "sync_owntone_config", return_value=False), patch.object(
            OwnToneMultiroomController, "ensure_sync_out_fifo", return_value=state_dir / "sync_fifo"
        ):
            ctrl = OwnToneMultiroomController(
                env_mode="prod",
                own_device_name="Midio",
                state_dir=state_dir,
            )
        ctrl._api = fake.handle_api  # type: ignore[method-assign]
        return ctrl

    def test_saved_volume_overrides_stale_owntone_db_and_homepod_rtsp_jump(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            fake = FakeOwnToneServer()
            ctrl = self._make_prod_controller(state_dir, fake)

            # Brukeren setter Kjøkken (HomePod) til 39 % og Kjøkken 2 (Sonos) til 32 %
            ok1, _ = ctrl.set_speaker_state("3248564643509", volume=39)
            ok2, _ = ctrl.set_speaker_state("57717317630140", volume=32)
            self.assertTrue(ok1 and ok2)

            saved_json = json.loads((state_dir / "speaker_volumes.json").read_text(encoding="utf-8"))
            self.assertEqual(saved_json["speakers_by_id"]["3248564643509"], 39)
            self.assertEqual(saved_json["speakers_by_name"]["kjøkken"], 39)
            self.assertEqual(saved_json["speakers_by_id"]["57717317630140"], 32)

            # Simuler at midio-owntone restartet og leste utdatert 77 % fra database.db,
            # OG at HomePod rapporterer gammelt Siri-volum (78 %) under RTSP playback=start!
            fake.outputs["3248564643509"]["volume"] = 77
            fake.simulate_homepod_rtsp_jump_to = 78

            ctrl2 = self._make_prod_controller(state_dir, fake)
            ok_play = ctrl2.play_stream("https://lyd.nrk.no/nrk_radio_p1_ostlandssendingen_aac_h", volume=55)
            self.assertTrue(ok_play)

            # 1) Allerede FØR playback=start skal Kjøkken være satt ned fra 77 % til 39 % (ingen høy lydglipp!)
            self.assertEqual(fake.volume_history_before_play[-1]["3248564643509"], 39)
            # 2) Rett etter playback=start skal også HomePod sitt RTSP-hopp (78 %) være korrigert tilbake til 39 %!
            self.assertEqual(fake.outputs["3248564643509"]["volume"], 39)
            self.assertEqual(fake.outputs["57717317630140"]["volume"], 32)
            ctrl2.stop()

    def test_midio_synk_toggle_never_alters_airplay_speaker_volumes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            fake = FakeOwnToneServer()
            fake.outputs["3248564643509"]["volume"] = 39
            fake.simulate_synk_relvol_spike = True
            ctrl = self._make_prod_controller(state_dir, fake)
            ctrl.set_speaker_state("3248564643509", volume=39)

            ok = ctrl.set_local_sync_output(selected=True, volume=100, offset_ms=-900)
            self.assertTrue(ok)
            self.assertTrue(fake.outputs["100"]["selected"])
            self.assertEqual(fake.outputs["3248564643509"]["volume"], 39)

    def test_selecting_speaker_with_new_airplay_id_restores_by_name(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            fake = FakeOwnToneServer()
            ctrl = self._make_prod_controller(state_dir, fake)
            ctrl.set_speaker_state("3248564643509", volume=35)

            # Simuler at HomePod fikk ny mDNS/AirPlay-ID og dukket opp med OwnTone standardvolum 50 % (eller 77 %)
            del fake.outputs["3248564643509"]
            fake.outputs["999999111222"] = {
                "id": "999999111222",
                "name": "Kjøkken",
                "type": "AirPlay 2",
                "selected": False,
                "volume": 77,
                "requires_auth": False,
            }
            ok, speakers = ctrl.set_speaker_state("999999111222", selected=True)
            self.assertTrue(ok)
            kj = next(s for s in speakers if s["id"] == "999999111222")
            self.assertTrue(kj["selected"])
            self.assertEqual(kj["volume"], 35)

    def test_engine_restart_sleep_fade_alarm_and_intercom_preserve_speaker_volume(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            run_dir = base / "run"
            state_dir = base / "state"
            station = {
                "id": 1,
                "slug": "nrk-p1",
                "name": "NRK P1",
                "subtitle": "Direkte",
                "stream_url": "https://lyd.nrk.no/nrk_radio_p1_ostlandssendingen_aac_h",
            }

            eng = MidioStateEngine(run_dir=run_dir, state_dir=state_dir, env_mode="dev")
            try:
                eng.sync_catalog(stations=[station], alarms=[])
                eng.set_volume(volume=48, muted=False)
                eng.update_airplay_speaker("sim_kjokken_hp", selected=True, volume=34)

                # 1) Midlertidig intercom-boost (persist_volume=False) må ALDRI lagre 75 % som nytt høyttalervolum
                eng.airplay_sender.set_speaker_state("sim_kjokken_hp", volume=75, persist_volume=False)
                self.assertEqual(eng.airplay_sender.get_saved_speaker_volume("sim_kjokken_hp", "Kjøkken (HomePod)"), 34)
                eng.airplay_sender.set_speaker_state("sim_kjokken_hp", volume=34, persist_volume=False)

                # 2) Start radio -> innsovnings-nedtoning (sleep fade) -> stopp -> start radio på nytt
                eng.play_station(station)
                eng.sleep_until_ts = time.time() + 5.0
                eng.pre_fade_volume = 48
                eng._tick_sleep_timer()
                kj_faded = next(s for s in eng.airplay_sender.list_speakers() if s["id"] == "sim_kjokken_hp")
                self.assertLess(kj_faded["volume"], 34)
                self.assertEqual(eng.airplay_sender.get_saved_speaker_volume("sim_kjokken_hp"), 34)

                eng.stop_all()
                self.assertEqual(eng.volume, 48)
                eng.play_station(station)
                kj_after_fade = next(s for s in eng.airplay_sender.list_speakers() if s["id"] == "sim_kjokken_hp")
                self.assertEqual(kj_after_fade["volume"], 34)

                # 3) Alarm fade-in (start_vol=8 -> target_vol=48) skal lande på 34 % på Kjøkken (ALDRI 34 + 40 = 74 %!)
                eng.trigger_alarm(
                    {
                        "id": 1,
                        "label": "Morgen",
                        "station_slug": "nrk-p1",
                        "target_volume": 48,
                        "fade_in_sec": 30,
                    }
                )
                kj_alarm_start = next(s for s in eng.airplay_sender.list_speakers() if s["id"] == "sim_kjokken_hp")
                self.assertLess(kj_alarm_start["volume"], 20)
                eng._apply_live_volume_targets(48, False, persist_speakers=False, scale_ratio=1.0)
                kj_alarm_end = next(s for s in eng.airplay_sender.list_speakers() if s["id"] == "sim_kjokken_hp")
                self.assertEqual(kj_alarm_end["volume"], 34)
                eng.stop_all()
            finally:
                eng._stop_event.set()

            # 4) Full omstart av MidioStateEngine fra disk skal huske både master_volume=48 og Kjøkken=34 %
            eng2 = MidioStateEngine(run_dir=run_dir, state_dir=state_dir, env_mode="dev")
            try:
                self.assertEqual(eng2.volume, 48)
                eng2.update_airplay_speaker("sim_kjokken_hp", selected=True)
                eng2.play_station(station)
                kj_restarted = next(s for s in eng2.airplay_sender.list_speakers() if s["id"] == "sim_kjokken_hp")
                self.assertEqual(kj_restarted["volume"], 34)
            finally:
                eng2._stop_event.set()


if __name__ == "__main__":
    unittest.main()

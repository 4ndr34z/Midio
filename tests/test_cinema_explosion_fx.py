"""Grundige enhetstester for sanntids Kino-Eksplosjonsmodus (PCM -> PipeWireAudioMeter -> CinemaExplosionDetector -> Smarthuslys)."""

from __future__ import annotations

import array
import math
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from hostd.backends.atmosphere import (
    AtmosphereEngine,
    CINEMA_CALM_PALETTE,
    CINEMA_EXPLOSION_FIREBALL_PALETTE,
    CINEMA_EXPLOSION_PEAK_PALETTE,
    CINEMA_EXPLOSION_TAIL_PALETTE,
    CINEMA_MUZZLE_PALETTE,
    CinemaExplosionDetector,
)
from hostd.backends.audio_meter import PipeWireAudioMeter, SAMPLE_RATE


def _synth_pcm_block(
    *,
    n_frames: int = 640,
    tones: list[tuple[float, float]] | None = None,
    burst_tones: list[tuple[float, float]] | None = None,
    burst_start: int = 0,
    burst_end: int = 0,
    phase_offset: float = 0.0,
) -> bytes:
    """Syntetiserer 16 kHz stereo s16le PCM-blokk med valgfrie kontinuerlige toner og kortvarig transient-impuls."""
    buf = array.array("h", [0] * (n_frames * 2))
    base_tones = tones or []
    b_tones = burst_tones or []
    for i in range(n_frames):
        t = phase_offset + (i / float(SAMPLE_RATE))
        s = 0.0
        for freq_hz, amp in base_tones:
            s += amp * math.sin(2.0 * math.pi * freq_hz * t)
        if b_tones and burst_start <= i < burst_end:
            # Kort perkussiv konvolutt
            rel = (i - burst_start) / float(max(1, burst_end - burst_start))
            env = math.sin(math.pi * min(1.0, rel * 3.0)) if rel < 0.33 else math.exp(-3.2 * (rel - 0.33))
            for freq_hz, amp in b_tones:
                s += amp * env * math.sin(2.0 * math.pi * freq_hz * t)
        clamped = max(-0.98, min(0.98, s))
        val = int(round(clamped * 32767.0))
        buf[i * 2] = val
        buf[i * 2 + 1] = val
    return buf.tobytes()


class CinemaExplosionFxPipelineTests(unittest.TestCase):
    def test_loud_shouting_dialogue_and_steady_music_bass_do_not_false_trigger(self) -> None:
        meter = PipeWireAudioMeter(is_simulator=True)
        meter._playing_hint = True
        det = CinemaExplosionDetector()
        now = 50.0

        # 1. Rolig rombakgrunn (-34 dBFS)
        for idx in range(15):
            now += 0.04
            pcm = _synth_pcm_block(tones=[(180.0, 0.008), (620.0, 0.015), (1400.0, 0.008)], phase_offset=now)
            meter._process_pcm_block(pcm)
            st = det.update(meter.get_snapshot(mark_subscriber=False), now)
            self.assertFalse(st["hit"])

        # 2. Plutselig høy roping / skrik fra skuespiller (kraftig vokal-formanter 450..2100 Hz opp til -2 dBFS, uten LFE!)
        for idx in range(8):
            now += 0.04
            pcm_shout = _synth_pcm_block(
                tones=[(480.0, 0.36), (960.0, 0.28), (1650.0, 0.18), (2150.0, 0.10)],
                phase_offset=now,
            )
            meter._process_pcm_block(pcm_shout)
            st_shout = det.update(meter.get_snapshot(mark_subscriber=False), now)
            self.assertFalse(st_shout["hit"], f"Høy dialog/roping utløste falsk eksplosjon på ramme {idx}: {st_shout}")

        # 3. Jevn kontinuerlig synth-bass i filmmusikk skal IKKE trigge repeterende strobeblink
        hits_in_steady_bass = 0
        for idx in range(30):
            now += 0.04
            # Myk innfading av filmmusikk-bass (som i et vanlig lydspor)
            ramp = min(1.0, (idx + 1) / 12.0)
            pcm_score = _synth_pcm_block(
                tones=[(62.0, 0.22 * ramp), (124.0, 0.14 * ramp), (440.0, 0.08 * ramp)],
                phase_offset=now,
            )
            meter._process_pcm_block(pcm_score)
            st_score = det.update(meter.get_snapshot(mark_subscriber=False), now)
            if st_score["hit"]:
                hits_in_steady_bass += 1
        self.assertEqual(hits_in_steady_bass, 0, "Jevn filmmusikk-bass skal ikke gi falske eksplosjonsblaff")
        meter.shutdown()

    def test_hot_limited_explosion_and_early_window_double_tap_gunshots_trigger_accurately(self) -> None:
        meter = PipeWireAudioMeter(is_simulator=True)
        meter._playing_hint = True
        det = CinemaExplosionDetector()
        now = 200.0

        # 1. Høylytt action-dialog/musikk nær -6 dBFS (der gamle +3.5 dB peak-tak tidligere klippet og ble blind!)
        for _ in range(16):
            now += 0.04
            pcm_loud_scene = _synth_pcm_block(
                tones=[(110.0, 0.05), (520.0, 0.22), (1150.0, 0.16), (2400.0, 0.05)],
                phase_offset=now,
            )
            meter._process_pcm_block(pcm_loud_scene)
            det.update(meter.get_snapshot(mark_subscriber=False), now)

        # 2. Massiv LFE-detonasjon som treffer limiter-taket (~0.95 amplitude) -> skal trigge 'explosion' med varmhvit kjerne!
        now += 0.04
        pcm_blast = _synth_pcm_block(
            tones=[(48.0, 0.44), (72.0, 0.28), (135.0, 0.18), (680.0, 0.12), (3600.0, 0.08)],
            phase_offset=now,
        )
        meter._process_pcm_block(pcm_blast)
        st_blast = det.update(meter.get_snapshot(mark_subscriber=False), now)
        self.assertTrue(st_blast["hit"])
        self.assertEqual(st_blast["fx_kind"], "explosion")
        self.assertEqual(st_blast["palette"], CINEMA_EXPLOSION_PEAK_PALETTE)
        self.assertGreater(st_blast["white_mix"], 0.35)
        self.assertGreater(st_blast["rumble"], 0.55)

        # La eksplosjonen legge seg tilbake til rolig bakgrunn
        for _ in range(25):
            now += 0.04
            pcm_quiet = _synth_pcm_block(tones=[(420.0, 0.025), (900.0, 0.015)], phase_offset=now)
            meter._process_pcm_block(pcm_quiet)
            det.update(meter.get_snapshot(mark_subscriber=False), now)

        # 3. Kort 11 ms pistolskudd helt i STARTEN av en 40 ms PCM-blokk (samples 10..190 av 640 – tidligere i blindsone!)
        now += 0.04
        pcm_shot1 = _synth_pcm_block(
            tones=[(420.0, 0.02)],
            burst_tones=[(155.0, 0.34), (3200.0, 0.32), (5100.0, 0.26), (6400.0, 0.18)],
            burst_start=10,
            burst_end=190,
            phase_offset=now,
        )
        meter._process_pcm_block(pcm_shot1)
        st_shot1 = det.update(meter.get_snapshot(mark_subscriber=False), now)
        self.assertTrue(st_shot1["hit"], f"Kort skudd i starten av PCM-blokk ble ikke fanget: {st_shot1}")
        self.assertEqual(st_shot1["fx_kind"], "muzzle")
        self.assertEqual(st_shot1["palette"], CINEMA_MUZZLE_PALETTE)

        # 4. Raskt oppfølgingsskudd (double-tap) 200 ms senere skal OGSÅ fanges (ikke blokkeres av treg peak-hold!)
        for _ in range(4):
            now += 0.04
            pcm_gap = _synth_pcm_block(tones=[(420.0, 0.02)], phase_offset=now)
            meter._process_pcm_block(pcm_gap)
            det.update(meter.get_snapshot(mark_subscriber=False), now)

        now += 0.04
        pcm_shot2 = _synth_pcm_block(
            tones=[(420.0, 0.02)],
            burst_tones=[(160.0, 0.36), (3400.0, 0.34), (5300.0, 0.25)],
            burst_start=20,
            burst_end=200,
            phase_offset=now,
        )
        meter._process_pcm_block(pcm_shot2)
        st_shot2 = det.update(meter.get_snapshot(mark_subscriber=False), now)
        self.assertTrue(st_shot2["hit"], f"Double-tap oppfølgingsskudd ble svelget: {st_shot2}")
        self.assertEqual(st_shot2["fx_kind"], "muzzle")
        meter.shutdown()

    def test_four_stage_fireball_envelope_zero_popcorn_batching_and_guaranteed_settle(self) -> None:
        state: dict = {}
        t = 500.0

        # Start: rolig innfading til 18 % kinolys
        calm_fx = {"hit": False, "hit_count": 0, "fx_kind": "calm", "flash": 0.0, "rumble": 0.0, "white_mix": 0.0, "palette": CINEMA_CALM_PALETTE}
        c_init, w_init = AtmosphereEngine._compute_cinema_fx_actions(
            fx=calm_fx, now=t, base_bri_pct=18, intensity_pct=90, state=state
        )
        self.assertIsNotNone(c_init)
        assert c_init is not None
        self.assertEqual(c_init["bri_pct"], 18)

        # Trinn 1 (t = 501.0): Eksplosjon -> 0 ms synkront antennelsesblaff med glovarm hvitkjerne (white_mix > 0.38, unified_color=True)
        t = 501.0
        blast_fx = {
            "hit": True,
            "hit_count": 1,
            "fx_kind": "explosion",
            "flash": 0.92,
            "rumble": 0.78,
            "white_mix": 0.55,
            "palette": CINEMA_EXPLOSION_PEAK_PALETTE,
        }
        c_ign, w_ign = AtmosphereEngine._compute_cinema_fx_actions(
            fx=blast_fx, now=t, base_bri_pct=18, intensity_pct=90, state=state
        )
        assert c_ign is not None and w_ign is not None
        self.assertEqual(c_ign["transition_s"], 0.0)
        self.assertTrue(c_ign["unified_color"])
        self.assertGreater(c_ign["white_mix"], 0.38)
        self.assertGreaterEqual(c_ign["bri_pct"], 72)

        # Under antennelseshold (t + 0.05s): ingen unødig pakkespam til Zigbee
        c_hold, w_hold = AtmosphereEngine._compute_cinema_fx_actions(
            fx={**blast_fx, "hit": False, "flash": 0.72}, now=t + 0.05, base_bri_pct=18, intensity_pct=90, state=state
        )
        self.assertIsNone(c_hold)
        self.assertIsNone(w_hold)

        # Trinn 2 (t + 0.15s): Ildkule-utvidelse i 100 % mettet oransje-rød (white_mix == 0.0) som IKKE avbryter seg selv 55 ms senere!
        c_fb, w_fb = AtmosphereEngine._compute_cinema_fx_actions(
            fx={**blast_fx, "hit": False, "flash": 0.50, "rumble": 0.72},
            now=t + 0.15,
            base_bri_pct=18,
            intensity_pct=90,
            state=state,
        )
        assert c_fb is not None and w_fb is not None
        self.assertEqual(c_fb["palette"], CINEMA_EXPLOSION_FIREBALL_PALETTE)
        self.assertEqual(c_fb["white_mix"], 0.0)
        self.assertGreater(c_fb["bri_pct"], 45)

        # 55 ms etter ildkule-start (t + 0.205s): skal HVILE i ildkulen, IKKE kansellere til 18 % slik den gamle koden gjorde!
        c_fb_hold, _ = AtmosphereEngine._compute_cinema_fx_actions(
            fx={**blast_fx, "hit": False, "flash": 0.32, "rumble": 0.68},
            now=t + 0.205,
            base_bri_pct=18,
            intensity_pct=90,
            state=state,
        )
        self.assertIsNone(c_fb_hold)

        # Trinn 3 (t + 0.41s): LFE-romling pågår fremdeles -> overgang til glødende brannglød (CINEMA_EXPLOSION_TAIL_PALETTE)
        c_rumble, _ = AtmosphereEngine._compute_cinema_fx_actions(
            fx={**blast_fx, "hit": False, "fx_kind": "rumble", "flash": 0.12, "rumble": 0.64},
            now=t + 0.41,
            base_bri_pct=18,
            intensity_pct=90,
            state=state,
        )
        assert c_rumble is not None
        self.assertEqual(c_rumble["palette"], CINEMA_EXPLOSION_TAIL_PALETTE)
        self.assertGreater(c_rumble["bri_pct"], 32)

        # Trinn 4 (t + 0.72s): Romlingen legger seg -> myk 0.65s tilbakevending til 18 % CINEMA_CALM_PALETTE
        c_settle, w_settle = AtmosphereEngine._compute_cinema_fx_actions(
            fx=calm_fx,
            now=t + 0.72,
            base_bri_pct=18,
            intensity_pct=90,
            state=state,
        )
        assert c_settle is not None and w_settle is not None
        self.assertEqual(c_settle["bri_pct"], 18)
        self.assertEqual(c_settle["palette"], CINEMA_CALM_PALETTE)
        self.assertAlmostEqual(c_settle["transition_s"], 0.65)

        # Trinn 5 (t + 1.70s): Én ekstra Zigbee-mesh sikkerhetsbekreftelse på 18 %, deretter 100 % taushet!
        c_confirm, _ = AtmosphereEngine._compute_cinema_fx_actions(
            fx=calm_fx,
            now=t + 1.70,
            base_bri_pct=18,
            intensity_pct=90,
            state=state,
        )
        assert c_confirm is not None
        self.assertEqual(c_confirm["bri_pct"], 18)

        c_silent, w_silent = AtmosphereEngine._compute_cinema_fx_actions(
            fx=calm_fx,
            now=t + 2.50,
            base_bri_pct=18,
            intensity_pct=90,
            state=state,
        )
        self.assertIsNone(c_silent)
        self.assertIsNone(w_silent)

        # Verifiser at 4 RGB-lamper i Home Assistant samles i ÉN enkelt synkron HTTP-batch (null popcorn-forsinkelse) under blaffet!
        with tempfile.TemporaryDirectory() as tmp:
            atm = AtmosphereEngine(state_dir=Path(tmp), is_simulator=True)
            try:
                fake_tok = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.midiotesttoken1234567890"
                eids = ["light.rgb_1", "light.rgb_2", "light.rgb_3", "light.rgb_4"]
                atm._ha_lights = [{"entity_id": e, "state": "on"} for e in eids]
                atm._ha_light_caps = {e: "rgb" for e in eids}
                atm._ha_light_trans = {e: True for e in eids}
                ha_sent: list[dict] = []
                with mock.patch(
                    "hostd.backends.atmosphere._ha_api_request",
                    side_effect=lambda _u, _t, _m, _p, payload=None, timeout=2.5: ha_sent.append(payload),
                ):
                    atm._push_palette_to_ha(
                        "http://192.168.16.170",
                        fake_tok,
                        eids,
                        c_ign["palette"],
                        c_ign["bri_pct"],
                        transition_s=c_ign["transition_s"],
                        unified_color=bool(c_ign["unified_color"]),
                        white_mix=float(c_ign["white_mix"]),
                    )
                self.assertEqual(len(ha_sent), 1, "Alle RGB-lys i rommet skal tennes i 1 enkelt samlet HA-kall")
                self.assertEqual(ha_sent[0]["entity_id"], eids)
                self.assertEqual(ha_sent[0]["transition"], 0)
                # Glovarm hvitgyllen kjerne skal ha reelt hvitbidrag (min(R,G,B) > 40), i motsetning til vanlig mettet modus
                self.assertGreater(min(ha_sent[0]["rgb_color"]), 40)

                # Verifiser også at et Hue-rom med 4 fargepærer bruker 1 enkelt Zigbee Group Multicast (/groups/1/action)!
                atm._hue_groups = [{"id": "1", "name": "Stue", "lights": ["1", "2", "3", "4"]}]
                atm._hue_light_caps = {"1": "xy", "2": "xy", "3": "xy", "4": "xy"}
                hue_paths: list[str] = []
                with mock.patch(
                    "hostd.backends.atmosphere._hue_bridge_request",
                    side_effect=lambda _ip, _m, path, payload=None, timeout=1.8: hue_paths.append(path),
                ):
                    atm._push_palette_to_hue(
                        "192.168.16.50",
                        "validhueappkey12345",
                        "1",
                        c_ign["palette"],
                        220,
                        transition_ds=0,
                        only_kind="color",
                        unified_color=True,
                        white_mix=0.5,
                    )
                self.assertEqual(hue_paths, ["/api/validhueappkey12345/groups/1/action"])
            finally:
                atm.shutdown()

    def test_daemon_meter_sink_retargeting_and_settle_retry_after_bridge_error(self) -> None:
        from hostd.daemon import MidioStateEngine

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            daemon = MidioStateEngine(run_dir=root / "run", state_dir=root / "state", env_mode="dev")
            try:
                fake_tok = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.midiotesttoken1234567890"
                daemon.atmosphere._cfg["ha_enabled"] = True
                daemon.atmosphere._cfg["ha_url"] = "http://192.168.16.170:8123"
                daemon.atmosphere._cfg["ha_token"] = fake_tok
                daemon.atmosphere._cfg["ha_entity_ids"] = ["light.stue_kino"]

                # Simuler aktiv TV-film i multirom (OwnTone Master-synk -> midio_owntone_out)
                daemon.playing = True
                daemon.source = "video"
                daemon._active_tv_movie = {
                    "kind": "movie",
                    "movie_uid": "m1",
                    "title": "Actionfilm",
                    "cinema_lights": True,
                    "cinema_fx": True,
                    "tv_audio_mode": "airplay_lipsync",
                }
                daemon.backend._use_owntone_sync_bus = True
                daemon._apply_tv_movie_cinema_lights(paused=False)
                self.assertEqual(daemon.audio_meter._capture_target, "midio_owntone_out")

                # Bytt til direkte HDMI-modus -> PipeWireAudioMeter må umiddelbart bytte til midio_input_bus!
                daemon.backend._use_owntone_sync_bus = False
                daemon._active_tv_movie["tv_audio_mode"] = "hdmi"
                daemon._sync_audio_meter_tap()
                self.assertEqual(daemon.audio_meter._capture_target, "midio_input_bus")

                # Verifiser at nettverksglipp på returen til 18 % nullstiller settled_sig slik at neste runde prøver på nytt
                r_state = {"blast_phase": "idle", "settled_sig": ""}
                calm_fx = {"hit": False, "hit_count": 2, "fx_kind": "calm", "flash": 0.0, "rumble": 0.0, "palette": CINEMA_CALM_PALETTE}
                c_try1, _ = AtmosphereEngine._compute_cinema_fx_actions(
                    fx=calm_fx, now=100.0, base_bri_pct=18, intensity_pct=85, state=r_state
                )
                self.assertIsNotNone(c_try1)
                self.assertEqual(r_state["settled_sig"], "calm_cinema:18")

                # Simuler at _hue_loop fanger ConnectionError under utsending og nullstiller settled_sig
                r_state["settled_sig"] = ""
                c_retry, _ = AtmosphereEngine._compute_cinema_fx_actions(
                    fx=calm_fx, now=100.04, base_bri_pct=18, intensity_pct=85, state=r_state
                )
                self.assertIsNotNone(c_retry)
                assert c_retry is not None
                self.assertEqual(c_retry["bri_pct"], 18)
            finally:
                daemon.shutdown()


if __name__ == "__main__":
    unittest.main()

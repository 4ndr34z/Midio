"""Enhetstester for Home Assistant / MQTT LAN-oppdagelse, tilkoblingstest og SSRF-/passordvern."""

from __future__ import annotations

import socket
import struct
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from hostd.backends.atmosphere import (
    AdaptiveMusicAnalyzer,
    AtmosphereEngine,
    MOOD_PRESETS,
    PARTY_PULSE_COLORS,
    TwinklyRealtimeSession,
    _normalize_private_ha_url,
)
from hostd.backends.mqtt_bridge import (
    HA_DISCOVERY_ENTITY_COUNT,
    MidioMqttBridge,
    classify_mqtt_exception,
    MqttConnackError,
    is_private_lan_ipv4,
    probe_homeassistant_host,
    resolve_private_lan_host,
)


def _start_mock_mqtt_broker(connack_rc: int = 0) -> tuple[int, list[dict[str, str]], threading.Event]:
    """Starter en minimal MQTT v3.1.1-testbroker på tilfeldig lokal port og fanger mottatt brukernavn/passord."""
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)
    port = srv.getsockname()[1]
    captured: list[dict[str, str]] = []
    stop_ev = threading.Event()

    def _serve() -> None:
        srv.settimeout(0.25)
        while not stop_ev.is_set():
            try:
                conn, _ = srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with conn:
                conn.settimeout(2.0)
                try:
                    data = conn.recv(2048)
                    if not data or (data[0] & 0xF0) != 0x10:
                        continue
                    # Parse MQTT CONNECT payload (varlen etter byte 0)
                    idx = 1
                    mult = 1
                    rem = 0
                    while idx < len(data):
                        b = data[idx]
                        idx += 1
                        rem += (b & 0x7F) * mult
                        if (b & 0x80) == 0:
                            break
                        mult *= 128
                    body = data[idx : idx + rem]
                    # Variable header: "MQTT" (2+4) + level (1) + flags (1) + keepalive (2) = 10 bytes
                    flags = body[7]
                    pos = 10

                    def _read_str() -> str:
                        nonlocal pos
                        slen = struct.unpack("!H", body[pos : pos + 2])[0]
                        pos += 2
                        val = body[pos : pos + slen].decode("utf-8", errors="replace")
                        pos += slen
                        return val

                    client_id = _read_str()
                    if flags & 0x04:  # Will flag
                        _read_str()
                        _read_str()
                    user = _read_str() if (flags & 0x80) else ""
                    pw = _read_str() if (flags & 0x40) else ""
                    captured.append({"client_id": client_id, "username": user, "password": pw})
                    conn.sendall(bytes([0x20, 0x02, 0x00, connack_rc & 0xFF]))
                except Exception:
                    pass
        try:
            srv.close()
        except OSError:
            pass

    t = threading.Thread(target=_serve, daemon=True)
    t.start()
    return port, captured, stop_ev


class MqttHomeAssistantUxTests(unittest.TestCase):
    def test_ssrf_private_lan_validation(self) -> None:
        self.assertTrue(is_private_lan_ipv4("192.168.16.170"))
        self.assertTrue(is_private_lan_ipv4("10.0.0.15"))
        self.assertFalse(is_private_lan_ipv4("127.0.0.1"))
        self.assertFalse(is_private_lan_ipv4("169.254.169.254"))
        self.assertFalse(is_private_lan_ipv4("8.8.8.8"))

        self.assertEqual(resolve_private_lan_host("192.168.16.170"), "192.168.16.170")
        with self.assertRaises(ValueError):
            resolve_private_lan_host("127.0.0.1")
        with self.assertRaises(ValueError):
            resolve_private_lan_host("169.254.169.254")
        with self.assertRaises(ValueError):
            resolve_private_lan_host("8.8.8.8")

    def test_connack_classification(self) -> None:
        code, msg = classify_mqtt_exception(MqttConnackError(5))
        self.assertEqual(code, "auth_failed")
        self.assertIn("brukernavn eller passord", msg.lower())

    def test_probe_detects_ha_on_port_80_and_observer_4357(self) -> None:
        def _fake_tcp(_ip: str, port: int, timeout_s: float = 0.25) -> bool:
            return port in (4357, 80)

        def _fake_http(_ip: str, port: int, path: str = "/", timeout_s: float = 0.75) -> str:
            if port == 4357:
                return "<html><head><title>Home Assistant observer</title></head></html>"
            if port == 80:
                return "<!DOCTYPE html><html><head><title>Home Assistant</title></head></html>"
            return ""

        with (
            mock.patch("hostd.backends.mqtt_bridge._tcp_port_open", side_effect=_fake_tcp),
            mock.patch("hostd.backends.mqtt_bridge._http_fetch_snippet", side_effect=_fake_http),
        ):
            res = probe_homeassistant_host("192.168.16.170")
            self.assertIsNotNone(res)
            assert res is not None
            self.assertTrue(res["is_homeassistant"])
            self.assertEqual(res["ha_port"], 80)
            self.assertEqual(res["ha_web_url"], "http://192.168.16.170")
            self.assertFalse(res["mqtt_open"])

    def test_probe_ignores_generic_port_80_web_server(self) -> None:
        with (
            mock.patch("hostd.backends.mqtt_bridge._tcp_port_open", side_effect=lambda _ip, p, timeout_s=0.25: p == 80),
            mock.patch("hostd.backends.mqtt_bridge._http_fetch_snippet", return_value="<html><title>Router</title></html>"),
        ):
            self.assertIsNone(probe_homeassistant_host("192.168.16.1"))

    def test_connection_probe_success_auth_fail_and_no_password_exfiltration(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bridge = MidioMqttBridge(
                state_dir=Path(tmp),
                node_id="stue",
                device_name="Midio Stue",
                hostname_local="midio-stue.local",
                on_command=lambda _a, _v: None,
            )
            try:
                bridge.configure(
                    {
                        "enabled": False,
                        "broker_host": "192.168.16.170",
                        "broker_port": 1883,
                        "username": "ha_user",
                        "password": "TopSecretHaPassword!",
                    }
                )

                port_ok, cap_ok, stop_ok = _start_mock_mqtt_broker(connack_rc=0)
                try:
                    real_create_conn = socket.create_connection

                    def _redir_conn(addr, *args, **kwargs):
                        return real_create_conn(("127.0.0.1", port_ok), *args, **kwargs)

                    with (
                        mock.patch("hostd.backends.mqtt_bridge.probe_homeassistant_host", return_value={
                            "ip": "192.168.16.170",
                            "is_homeassistant": True,
                            "ha_web_url": "http://192.168.16.170",
                            "mqtt_open": True,
                        }),
                        mock.patch("hostd.backends.mqtt_bridge.socket.create_connection", side_effect=_redir_conn),
                    ):
                        # 1. Samme vert med maskert passord ("********") skal bruke lagret passord
                        res_same = bridge.test_connection(
                            {
                                "broker_host": "192.168.16.170",
                                "broker_port": port_ok,
                                "username": "ha_user",
                                "password": "********",
                            }
                        )
                        self.assertTrue(res_same["ok"])
                        self.assertEqual(res_same["stage"], "connected")
                        self.assertEqual(res_same["entity_count"], HA_DISCOVERY_ENTITY_COUNT)
                        self.assertEqual(cap_ok[-1]["password"], "TopSecretHaPassword!")

                        # 2. Endret vert med maskert passord ("********") skal ALDRI lekke lagret passord
                        res_other = bridge.test_connection(
                            {
                                "broker_host": "192.168.16.250",
                                "broker_port": port_ok,
                                "username": "ha_user",
                                "password": "********",
                            }
                        )
                        self.assertTrue(res_other["ok"])
                        self.assertEqual(cap_ok[-1]["password"], "")
                finally:
                    stop_ok.set()

                # 3. Broker avviser passord (CONNACK 5) -> stage == "auth_failed"
                port_deny, _cap_deny, stop_deny = _start_mock_mqtt_broker(connack_rc=5)
                try:
                    real_create_conn = socket.create_connection
                    with (
                        mock.patch("hostd.backends.mqtt_bridge.probe_homeassistant_host", return_value=None),
                        mock.patch(
                            "hostd.backends.mqtt_bridge.socket.create_connection",
                            side_effect=lambda _a, *args, **kw: real_create_conn(("127.0.0.1", port_deny), *args, **kw),
                        ),
                    ):
                        res_deny = bridge.test_connection(
                            {
                                "broker_host": "192.168.16.170",
                                "broker_port": port_deny,
                                "username": "wrong",
                                "password": "wrong",
                            }
                        )
                        self.assertFalse(res_deny["ok"])
                        self.assertEqual(res_deny["stage"], "auth_failed")
                finally:
                    stop_deny.set()

                # 4. HA er oppe, men Mosquitto-port 1883 avviser tilkobling -> stage == "mqtt_missing_on_ha"
                with (
                    mock.patch("hostd.backends.mqtt_bridge.probe_homeassistant_host", return_value={
                        "ip": "192.168.16.170",
                        "is_homeassistant": True,
                        "ha_web_url": "http://192.168.16.170",
                        "mqtt_open": False,
                    }),
                    mock.patch(
                        "hostd.backends.mqtt_bridge.socket.create_connection",
                        side_effect=ConnectionRefusedError(111, "Connection refused"),
                    ),
                ):
                    res_no_mosq = bridge.test_connection({"broker_host": "192.168.16.170", "broker_port": 1883})
                    self.assertFalse(res_no_mosq["ok"])
                    self.assertEqual(res_no_mosq["stage"], "mqtt_missing_on_ha")
                    self.assertEqual(res_no_mosq["ha_web_url"], "http://192.168.16.170")
            finally:
                bridge.shutdown()

    def test_ha_lights_url_ssrf_and_mood_engine_security(self) -> None:
        self.assertEqual(_normalize_private_ha_url("http://192.168.16.170/"), "http://192.168.16.170")
        self.assertEqual(_normalize_private_ha_url("http://192.168.16.170:8123"), "http://192.168.16.170:8123")
        with self.assertRaises(ValueError):
            _normalize_private_ha_url("http://127.0.0.1:8123")
        with self.assertRaises(ValueError):
            _normalize_private_ha_url("http://169.254.169.254")
        with self.assertRaises(ValueError):
            _normalize_private_ha_url("https://8.8.8.8:8123")
        with self.assertRaises(ValueError):
            _normalize_private_ha_url("http://user:pass@192.168.16.170:8123")

        with tempfile.TemporaryDirectory() as tmp:
            atm = AtmosphereEngine(
                state_dir=Path(tmp),
                is_simulator=False,
                get_bass_energy_cb=lambda: 0.4,
                is_playing_cb=lambda: True,
            )
            try:
                fake_tok = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.midiotesttoken1234567890"
                # 1. Uautentisert stue-configure skal IKKE kunne endre ha_url / ha_token / ha_entity_ids
                atm.configure(
                    {
                        "ha_url": "http://192.168.16.170",
                        "ha_token": fake_tok,
                        "ha_entity_ids": ["light.stue"],
                    },
                    allow_ha_credentials=False,
                )
                self.assertFalse(atm.status()["ha"]["paired"])

                # 2. Admin-tilkobling henter og klassifiserer farge vs RGBW (uten transition) vs fargetemperatur
                fake_states = [
                    {
                        "entity_id": "light.stue_farge",
                        "state": "on",
                        "attributes": {
                            "friendly_name": "Stue Farge",
                            "supported_color_modes": ["rgb", "color_temp"],
                            "supported_features": 32,
                        },
                    },
                    {
                        "entity_id": "light.stue_juletrelys",
                        "state": "on",
                        "attributes": {
                            "friendly_name": "Juletrelys",
                            "supported_color_modes": ["rgbw"],
                            "supported_features": 4,
                        },
                    },
                    {
                        "entity_id": "light.kjokken_hvit",
                        "state": "off",
                        "attributes": {"friendly_name": "Kjøkken Hvit", "supported_color_modes": ["color_temp"]},
                    },
                    {"entity_id": "switch.kaffetrakter", "state": "off", "attributes": {}},
                ]
                sent_calls: list[dict] = []

                def _fake_ha_req(ha_url, token, method, path, payload=None, timeout=3.0):
                    if path == "/api/states":
                        return fake_states
                    if path == "/api/services/light/turn_on":
                        sent_calls.append({"url": ha_url, "token": token, "payload": payload})
                        return []
                    return {}

                with (
                    mock.patch("hostd.backends.atmosphere._ha_api_request", side_effect=_fake_ha_req),
                    mock.patch("hostd.backends.atmosphere.discover_local_twinkly_devices", return_value=[]),
                ):
                    res = atm.connect_and_fetch_ha_lights(
                        ha_url="http://192.168.16.170",
                        ha_token=fake_tok,
                        ha_entity_ids=["light.stue_farge", "light.stue_juletrelys", "light.kjokken_hvit", "switch.evil_ignored"],
                        ha_enabled=True,
                    )
                    self.assertTrue(res["ok"])
                    self.assertEqual(len(res["lights"]), 3)
                    st = atm.status()
                    self.assertNotIn("ha_token", st["config"])
                    self.assertEqual(st["ha"]["entity_ids"], ["light.stue_farge", "light.stue_juletrelys", "light.kjokken_hvit"])

                    # 3. Peiskveld-stemning skal låse peispaletten selv mens musikk spiller, og sende rgbw_color (w=0, null transition) til Juletrelys
                    atm.configure({"active_mood": "fireplace", "ha_brightness_pct": 48})
                    self.assertEqual(atm.status()["primary_hex"], MOOD_PRESETS["fireplace"]["palette"][0])
                    sent_calls.clear()
                    atm.test_ha_lights()
                    self.assertGreaterEqual(len(sent_calls), 3)
                    by_eid = {c["payload"]["entity_id"]: c["payload"] for c in sent_calls[-3:]}
                    self.assertIn("rgb_color", by_eid["light.stue_farge"])
                    self.assertIn("transition", by_eid["light.stue_farge"])
                    self.assertIn("rgbw_color", by_eid["light.stue_juletrelys"])
                    self.assertEqual(by_eid["light.stue_juletrelys"]["rgbw_color"][3], 0)
                    self.assertEqual(min(by_eid["light.stue_juletrelys"]["rgbw_color"][:3]), 0)
                    self.assertNotIn("transition", by_eid["light.stue_juletrelys"])
                    self.assertIn("color_temp_kelvin", by_eid["light.kjokken_hvit"])

                    # 3b. Følg musikken (album_glow) med pastellrød (#ef4444) skal fjerne alt hvitstikk (min(R,G,B)==0, W==0)
                    atm.update_artwork(None, fallback_accent="#ef4444")
                    atm.configure({"active_mood": "album_glow", "ha_brightness_pct": 72})
                    sent_calls.clear()
                    atm.test_ha_lights()
                    by_eid_ag = {c["payload"]["entity_id"]: c["payload"] for c in sent_calls[-3:]}
                    jule_rgbw = by_eid_ag["light.stue_juletrelys"]["rgbw_color"]
                    self.assertEqual(jule_rgbw[3], 0)
                    self.assertEqual(min(jule_rgbw[:3]), 0)
                    self.assertGreater(jule_rgbw[0], 220)

                    # 4. Bytte av ha_url uten nytt token skal nullstille lagret token (0 % token-lekkasje)
                    atm.configure({"ha_url": "http://192.168.16.250"}, allow_ha_credentials=True)
                    self.assertFalse(atm.status()["ha"]["paired"])
            finally:
                atm.shutdown()

    def test_adaptive_music_analyzer_and_twinkly_rt_frame_security(self) -> None:
        # 1. SSRF-vern: TwinklyRealtimeSession skal avvise ikke-private og loopback IP-er
        with self.assertRaises(ValueError):
            TwinklyRealtimeSession({"ip": "127.0.0.1", "number_of_led": 250, "bytes_per_led": 4})
        with self.assertRaises(ValueError):
            TwinklyRealtimeSession({"ip": "8.8.8.8", "number_of_led": 250, "bytes_per_led": 4})

        # 2. Adaptiv AGC skal gi tydelig utslag og tromme-deteksjon på komprimert radiosignal (0.38 dal -> 0.59 slag)
        ana = AdaptiveMusicAnalyzer()
        for idx in range(12):
            val = 0.38 if idx % 2 == 0 else 0.40
            st_low = ana.update({"seq": idx + 1, "spectrum": [val] * 24, "peak_l_db": -3.8}, 10.0 + idx * 0.05)
        st_valley = ana.update({"seq": 20, "spectrum": [0.375] * 24, "peak_l_db": -4.4}, 11.0)
        self.assertLess(st_valley["bass"], 0.25)

        st_kick = ana.update({"seq": 21, "spectrum": [0.59] * 4 + [0.54] * 9 + [0.35] * 11, "peak_l_db": 2.9}, 11.35)
        self.assertTrue(st_kick["beat_hit"])
        self.assertGreater(st_kick["bass"], 0.80)
        self.assertEqual(st_kick["beat_flash"], 1.0)

        # 3. Twinkly 250-LED RGBW-ramme skal alltid ha W=0 (byte 0 per LED) og løfte VU-søylen opp langs treet ved slag
        sess = TwinklyRealtimeSession({"ip": "192.168.16.53", "device_name": "Juletrelys", "number_of_led": 250, "bytes_per_led": 4})
        pal = ("#f50a0a", "#f5820a", "#f50aac")
        quiet_frame = AtmosphereEngine._render_twinkly_frame(sess, "album_glow", pal, st_valley, list(PARTY_PULSE_COLORS), 1)
        loud_frame = AtmosphereEngine._render_twinkly_frame(sess, "album_glow", pal, st_kick, list(PARTY_PULSE_COLORS), 2)
        self.assertEqual(len(quiet_frame), 1000)
        self.assertEqual(len(loud_frame), 1000)
        # Hvit-kanalen (hver 4. byte ved indeks 0, 4, 8, ...) skal ALLTID være 0!
        self.assertTrue(all(quiet_frame[i] == 0 for i in range(0, 1000, 4)))
        self.assertTrue(all(loud_frame[i] == 0 for i in range(0, 1000, 4)))
        # Toppen av treet (siste 40 LEDs) skal være nesten mørk i dalen og lyse kraftig opp på slaget
        top_quiet_sum = sum(quiet_frame[840:])
        top_loud_sum = sum(loud_frame[840:])
        self.assertGreater(top_loud_sum, top_quiet_sum * 5)

    def test_zigbee_batching_unavailable_skip_and_transition_zero(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            atm = AtmosphereEngine(state_dir=Path(tmp), is_simulator=True)
            try:
                fake_tok = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.midiotesttoken1234567890"
                atm._ha_lights = [
                    {"entity_id": "light.apekatt", "state": "on"},
                    {"entity_id": "light.stalampe_1", "state": "on"},
                    {"entity_id": "light.stalampe_2", "state": "on"},
                    {"entity_id": "light.stuelys_2", "state": "unavailable"},
                ]
                atm._ha_light_caps = {
                    "light.apekatt": "rgb",
                    "light.stalampe_1": "ct",
                    "light.stalampe_2": "ct",
                    "light.stuelys_2": "ct",
                }
                atm._ha_light_trans = {
                    "light.apekatt": True,
                    "light.stalampe_1": True,
                    "light.stalampe_2": True,
                    "light.stuelys_2": True,
                }
                sent: list[dict] = []
                with mock.patch("hostd.backends.atmosphere._ha_api_request", side_effect=lambda _u, _t, _m, _p, payload=None, timeout=2.5: sent.append(payload)):
                    # 1. Hvite lamper med samme palett grupperes i ÉN batch, og unavailable (stuelys_2) hoppes over!
                    atm._push_palette_to_ha(
                        "http://192.168.16.170",
                        fake_tok,
                        ["light.stalampe_1", "light.stalampe_2", "light.stuelys_2"],
                        ("#ea580c", "#ea580c", "#ea580c"),
                        24,
                        transition_s=0.9,
                    )
                    self.assertEqual(len(sent), 1)
                    self.assertEqual(sent[0]["entity_id"], ["light.stalampe_1", "light.stalampe_2"])
                    self.assertEqual(sent[0]["brightness_pct"], 24)

                    # 2. RGB-lampe i Fest & Rytme får eksplisitt transition=0 og ren fargeendring uten lysstyrkerampe
                    sent.clear()
                    atm._push_palette_to_ha(
                        "http://192.168.16.170",
                        fake_tok,
                        ["light.apekatt"],
                        ("#ff0055", "#00b4ff", "#00e676"),
                        92,
                        transition_s=0.0,
                        include_brightness=False,
                    )
                    self.assertEqual(len(sent), 1)
                    self.assertEqual(sent[0]["entity_id"], "light.apekatt")
                    self.assertEqual(sent[0]["transition"], 0)
                    self.assertNotIn("brightness_pct", sent[0])

                    # 3. brightness_only=True samler både ct- og bri-hvitlamper i ÉN felles batch med transition=0 på taktslag
                    atm._ha_lights.append({"entity_id": "light.bulldog", "state": "on"})
                    atm._ha_light_caps["light.bulldog"] = "bri"
                    atm._ha_light_trans["light.bulldog"] = True
                    sent.clear()
                    atm._push_palette_to_ha(
                        "http://192.168.16.170",
                        fake_tok,
                        ["light.stalampe_1", "light.stalampe_2", "light.bulldog", "light.stuelys_2"],
                        ("#f59e0b", "#f59e0b", "#f59e0b"),
                        82,
                        transition_s=0.0,
                        brightness_only=True,
                    )
                    self.assertEqual(len(sent), 1)
                    self.assertEqual(sent[0]["entity_id"], ["light.stalampe_1", "light.stalampe_2", "light.bulldog"])
                    self.assertEqual(sent[0]["brightness_pct"], 82)
                    self.assertEqual(sent[0]["transition"], 0)
                    self.assertNotIn("color_temp_kelvin", sent[0])
            finally:
                atm.shutdown()

    def test_beat_synced_color_and_white_light_modes_no_random_timer(self) -> None:
        pal = ("#ea580c", "#f59e0b", "#d97706")
        # Monokrom oransjepalett utvides automatisk med harmoniske kontrastfarger så taktslag synes tydelig
        ring = AtmosphereEngine._build_musical_color_ring(pal, "album_glow")
        self.assertGreaterEqual(len(ring), 4)

        state: dict = {}
        quiet_ana = {"bass": 0.12, "mid": 0.15, "high": 0.10, "level": 0.13, "beat_flash": 0.0, "beat_hit": False, "beat_count": 5}

        # 1. Initielt hvilenivå (color=pulse, white=calm): setter startfarge og demper hvite lys én gang
        c0, w0 = AtmosphereEngine._compute_rhythm_actions(
            src_mode="album_glow",
            pal=pal,
            ana=quiet_ana,
            playing_now=True,
            now=100.0,
            color_mode="pulse",
            white_mode="calm",
            base_bri_pct=75,
            state=state,
        )
        self.assertIsNotNone(c0)
        self.assertIsNotNone(w0)

        # 2. 10 sekunder uten taktslag -> NULL tilfeldige fargebytter!
        for dt_s in (1.2, 2.5, 3.8, 6.0, 9.5):
            c_idle, w_idle = AtmosphereEngine._compute_rhythm_actions(
                src_mode="album_glow",
                pal=pal,
                ana=quiet_ana,
                playing_now=True,
                now=100.0 + dt_s,
                color_mode="pulse",
                white_mode="calm",
                base_bri_pct=75,
                state=state,
            )
            self.assertIsNone(c_idle)
            self.assertIsNone(w_idle)

        # 3. Faktisk taktslag (beat_count øker til 6) -> Fargelys smeller opp i Peak med transition=0, mens hvite i 'calm' holder roen
        beat_ana = {"bass": 0.85, "mid": 0.60, "high": 0.40, "level": 0.72, "beat_flash": 0.85, "beat_hit": False, "beat_count": 6}
        c_peak, w_calm = AtmosphereEngine._compute_rhythm_actions(
            src_mode="album_glow",
            pal=pal,
            ana=beat_ana,
            playing_now=True,
            now=110.0,
            color_mode="pulse",
            white_mode="calm",
            base_bri_pct=75,
            state=state,
        )
        self.assertIsNotNone(c_peak)
        self.assertIsNone(w_calm)
        assert c_peak is not None
        self.assertEqual(c_peak["transition_s"], 0.0)
        self.assertGreaterEqual(c_peak["bri_pct"], 70)
        self.assertFalse(c_peak["brightness_only"])

        # 4. 0.20s etter slaget -> Fargelys faller ned til Dip (brightness_only=True) så blinket blir tydelig
        after_ana = {"bass": 0.25, "mid": 0.20, "high": 0.15, "level": 0.22, "beat_flash": 0.25, "beat_hit": False, "beat_count": 6}
        c_dip, _ = AtmosphereEngine._compute_rhythm_actions(
            src_mode="album_glow",
            pal=pal,
            ana=after_ana,
            playing_now=True,
            now=110.21,
            color_mode="pulse",
            white_mode="calm",
            base_bri_pct=75,
            state=state,
        )
        self.assertIsNotNone(c_dip)
        assert c_dip is not None
        self.assertTrue(c_dip["brightness_only"])
        self.assertLessEqual(c_dip["bri_pct"], 28)

        # 5. Slå på white_mode='pulse' -> Hvite lys blinker også med Peak + Dip i takt med musikken!
        beat2_ana = {"bass": 0.90, "mid": 0.65, "high": 0.45, "level": 0.78, "beat_flash": 1.0, "beat_hit": True, "beat_count": 7}
        _c_p2, w_peak = AtmosphereEngine._compute_rhythm_actions(
            src_mode="album_glow",
            pal=pal,
            ana=beat2_ana,
            playing_now=True,
            now=111.0,
            color_mode="pulse",
            white_mode="pulse",
            base_bri_pct=75,
            state=state,
        )
        self.assertIsNotNone(w_peak)
        assert w_peak is not None
        self.assertEqual(w_peak["transition_s"], 0.0)
        self.assertGreaterEqual(w_peak["bri_pct"], 60)

        _c_d2, w_dip = AtmosphereEngine._compute_rhythm_actions(
            src_mode="album_glow",
            pal=pal,
            ana=after_ana,
            playing_now=True,
            now=111.22,
            color_mode="pulse",
            white_mode="pulse",
            base_bri_pct=75,
            state=state,
        )
        self.assertIsNotNone(w_dip)
        assert w_dip is not None
        self.assertTrue(w_dip["brightness_only"])
        self.assertLessEqual(w_dip["bri_pct"], 24)


if __name__ == "__main__":
    unittest.main()

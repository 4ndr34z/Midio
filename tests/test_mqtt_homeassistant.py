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


if __name__ == "__main__":
    unittest.main()

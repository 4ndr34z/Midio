#!/usr/bin/env python3
"""Lav-latens LAN WebRTC-mottaker (GStreamer webrtcbin -> vc4 kmssink / pipewiresink) for Midio /cast.

Kommuniserer med midio-hostd via linjebasert JSON på stdin/stdout:
  stdin:  {"cmd": "offer", "sdp": "...", "volume": 75, "muted": false}
          {"cmd": "pause", "paused": true|false}
          {"cmd": "volume", "volume": 0..100, "muted": true|false}
          {"cmd": "stop"}
  stdout: {"ok": true, "type": "answer", "sdp": "..."}
          {"ok": false, "unavailable": true|false, "error": "..."}
"""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any


def filter_offer_sdp(
    sdp_text: str,
    allowed_video: tuple[str, ...] = ("H264", "VP8"),
    allowed_audio: tuple[str, ...] = ("OPUS",),
) -> str:
    """Begrenser SDP-tilbudet til kodeker Raspberry Pi kan dekode i sanntid (H.264/VP8 + Opus)."""
    lines = [ln.rstrip("\r") for ln in (sdp_text or "").splitlines()]
    if not lines:
        return sdp_text

    # Del opp i sesjonsheader + m=-seksjoner
    sections: list[list[str]] = []
    cur: list[str] = []
    for ln in lines:
        if ln.startswith("m=") and cur:
            sections.append(cur)
            cur = [ln]
        else:
            cur.append(ln)
    if cur:
        sections.append(cur)

    rtpmap_re = re.compile(r"^a=rtpmap:(\d+)\s+([A-Za-z0-9_-]+)/", re.IGNORECASE)
    fmtp_apt_re = re.compile(r"^a=fmtp:(\d+)\s+.*?\bapt=(\d+)", re.IGNORECASE)
    pt_attr_re = re.compile(r"^a=(?:rtpmap|fmtp|rtcp-fb):(\d+)(?:\s|$)", re.IGNORECASE)

    out_lines: list[str] = []
    for idx, sec in enumerate(sections):
        if idx == 0 or not sec[0].startswith("m="):
            out_lines.extend(sec)
            continue

        m_parts = sec[0].split()
        if len(m_parts) < 4:
            out_lines.extend(sec)
            continue
        media_type = m_parts[0][2:].lower()
        if media_type not in {"video", "audio"}:
            out_lines.extend(sec)
            continue

        allowed_order = [c.upper() for c in (allowed_video if media_type == "video" else allowed_audio)]
        allowed_set = set(allowed_order)
        pt_codec: dict[str, str] = {}
        rtx_apt: dict[str, str] = {}
        for ln in sec[1:]:
            m_rtp = rtpmap_re.match(ln)
            if m_rtp:
                pt_codec[m_rtp.group(1)] = m_rtp.group(2).upper()
            m_apt = fmtp_apt_re.match(ln)
            if m_apt:
                rtx_apt[m_apt.group(1)] = m_apt.group(2)

        orig_pts = m_parts[3:]
        primary_pts = [pt for pt in orig_pts if pt_codec.get(pt) in allowed_set]
        if not primary_pts:
            # Ukjente kodeker – behold original seksjon fremfor å ødelegge SDP
            out_lines.extend(sec)
            continue

        # Sorter primær-kodeker i prioritert rekkefølge (H.264 før VP8) og ta med tilhørende RTX
        primary_pts.sort(key=lambda pt: allowed_order.index(pt_codec[pt]))
        keep_pts: list[str] = []
        keep_set: set[str] = set()
        for pt in primary_pts:
            if pt not in keep_set:
                keep_pts.append(pt)
                keep_set.add(pt)
            for rtx_pt in orig_pts:
                if pt_codec.get(rtx_pt) == "RTX" and rtx_apt.get(rtx_pt) == pt and rtx_pt not in keep_set:
                    keep_pts.append(rtx_pt)
                    keep_set.add(rtx_pt)

        out_lines.append(" ".join(m_parts[:3] + keep_pts))
        for ln in sec[1:]:
            m_attr = pt_attr_re.match(ln)
            if m_attr and m_attr.group(1) not in keep_set:
                continue
            out_lines.append(ln)

    return "\r\n".join(out_lines) + "\r\n"


_CAND_IP_RE = re.compile(r"^a=candidate:\S+\s+\d+\s+\S+\s+\d+\s+(\S+)\s+\d+\s+typ\s+", re.IGNORECASE)
_CAPS_MEDIA_RE = re.compile(r"\bmedia=\(string\)([A-Za-z0-9_-]+)", re.IGNORECASE)
_CAPS_ENC_RE = re.compile(r"\bencoding-name=\(string\)([A-Za-z0-9_-]+)", re.IGNORECASE)
_VIRTUAL_IFACE_PREFIXES = ("docker", "br-", "veth", "virbr", "cni", "flannel", "lo")


def _detect_virtual_bridge_ips() -> set[str]:
    """Finner lokale Docker/veth/loopback-adresser slik at døde bro-kandidater ikke forsinker LAN ICE."""
    ignore: set[str] = {"127.0.0.1", "::1"}
    try:
        res = subprocess.run(
            ["ip", "-o", "addr", "show"],
            capture_output=True,
            text=True,
            timeout=1.5,
            check=False,
        )
        for ln in (res.stdout or "").splitlines():
            parts = ln.split()
            if len(parts) < 4:
                continue
            iface = parts[1].split("@", 1)[0].lower()
            if iface.startswith(_VIRTUAL_IFACE_PREFIXES):
                addr = parts[3].split("/", 1)[0].strip().lower()
                if addr:
                    ignore.add(addr)
    except (OSError, subprocess.SubprocessError):
        pass
    return ignore


def _is_usable_lan_candidate(cand_line: str, ignored_ips: set[str]) -> bool:
    m = _CAND_IP_RE.match(cand_line.strip())
    if not m:
        return True
    ip_str = m.group(1).split("%", 1)[0].strip().lower()
    if ip_str.startswith("fe80:") or ip_str.startswith("127.") or ip_str == "::1":
        return False
    if ip_str in ignored_ips:
        return False
    return True


def inject_candidates_into_sdp(sdp_text: str, candidates: list[tuple[int, str]]) -> str:
    """Sikrer at samlede ICE-kandidater finnes i answer-SDP, fjerner døde Docker/fe80-kandidater og setter LAN start-bitrate."""
    raw_sdp = sdp_text
    if candidates and "a=candidate:" not in raw_sdp:
        lines = [ln.rstrip("\r") for ln in raw_sdp.splitlines()]
        by_mline: dict[int, list[str]] = {}
        for m_idx, cand in candidates:
            clean = cand.strip()
            if not clean:
                continue
            if not clean.startswith("a="):
                clean = f"a={clean}"
            by_mline.setdefault(int(m_idx), []).append(clean)

        injected: list[str] = []
        cur_m = -1
        for ln in lines:
            if ln.startswith("m="):
                if cur_m >= 0 and cur_m in by_mline:
                    injected.extend(by_mline.pop(cur_m))
                cur_m += 1
            injected.append(ln)
        if cur_m >= 0 and cur_m in by_mline:
            injected.extend(by_mline.pop(cur_m))
        raw_sdp = "\r\n".join(injected) + "\r\n"

    ignored_ips = _detect_virtual_bridge_ips()
    all_lines = [ln.rstrip("\r") for ln in raw_sdp.splitlines() if ln.strip()]
    usable_cands = [
        ln for ln in all_lines if ln.startswith("a=candidate:") and _is_usable_lan_candidate(ln, ignored_ips)
    ]
    filter_cands = len(usable_cands) > 0

    # Del opp i sesjonsheader + m=-seksjoner så vi også kan sette høy LAN start-bitrate på m=video
    sections: list[list[str]] = []
    cur_sec: list[str] = []
    for ln in all_lines:
        if ln.startswith("m=") and cur_sec:
            sections.append(cur_sec)
            cur_sec = [ln]
        else:
            cur_sec.append(ln)
    if cur_sec:
        sections.append(cur_sec)

    bitrate_hint = "x-google-start-bitrate=2500;x-google-min-bitrate=800;x-google-max-bitrate=4500"
    out_lines: list[str] = []
    for sec in sections:
        if not sec:
            continue
        is_video = sec[0].startswith("m=video ")
        primary_v_pt = ""
        if is_video:
            m_parts = sec[0].split()
            if len(m_parts) >= 4:
                primary_v_pt = m_parts[3]

        has_b_as = any(ln.startswith("b=AS:") for ln in sec[1:])
        augmented_fmtp = False
        sec_out: list[str] = [sec[0]]
        inserted_b_as = False

        for ln in sec[1:]:
            if filter_cands and ln.startswith("a=candidate:") and not _is_usable_lan_candidate(ln, ignored_ips):
                continue
            if is_video and primary_v_pt and ln.startswith(f"a=fmtp:{primary_v_pt} "):
                if "x-google-start-bitrate" not in ln:
                    ln = ln.rstrip(" ;") + ";" + bitrate_hint
                augmented_fmtp = True
            sec_out.append(ln)
            if is_video and not has_b_as and not inserted_b_as and ln.startswith("c="):
                sec_out.append("b=AS:4000")
                inserted_b_as = True

        if is_video and not has_b_as and not inserted_b_as:
            sec_out.insert(1, "b=AS:4000")
        if is_video and primary_v_pt and not augmented_fmtp:
            sec_out.append(f"a=fmtp:{primary_v_pt} {bitrate_hint}")

        out_lines.extend(sec_out)

    return "\r\n".join(out_lines) + "\r\n"


def _extract_rtp_caps_fields(caps: Any) -> tuple[str, str]:
    """Leser media og encoding-name versjonsuavhengig (unngår GStreamer 1.26 StructureWrapper.get_string-feil)."""
    try:
        caps_str = caps.to_string() or ""
    except Exception:
        caps_str = ""
    m_media = _CAPS_MEDIA_RE.search(caps_str)
    m_enc = _CAPS_ENC_RE.search(caps_str)
    media = (m_media.group(1) if m_media else "").lower()
    enc = (m_enc.group(1) if m_enc else "").upper()
    if media and enc:
        return media, enc
    try:
        st = caps.get_structure(0)
        if hasattr(st, "get_string"):
            media = media or (st.get_string("media") or "").lower()
            enc = enc or (st.get_string("encoding-name") or "").upper()
    except Exception:
        pass
    return media, enc


def _is_low_memory_board() -> bool:
    try:
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            if line.startswith("MemTotal:"):
                return (int(line.split()[1]) // 1024) < 1800
    except (OSError, ValueError):
        pass
    return False


_PHYSICAL_DRM_PREFIXES = ("HDMI", "DP", "eDP", "DVI", "VGA")


def _iter_physical_drm_connectors(drm_root: Path) -> list[Path]:
    if not drm_root.is_dir():
        return []
    out: list[Path] = []
    for entry in sorted(drm_root.glob("card*-*")):
        if not entry.is_dir() or "-" not in entry.name:
            continue
        _card, conn = entry.name.split("-", 1)
        if conn.startswith(_PHYSICAL_DRM_PREFIXES):
            out.append(entry)
    return out


def _is_hdmi_connected() -> bool:
    for entry in _iter_physical_drm_connectors(Path("/sys/class/drm")):
        status_file = entry / "status"
        try:
            if status_file.read_text(encoding="utf-8").strip() == "connected":
                return True
        except OSError:
            continue
    return False


def _pick_hdmi_output_res(low_mem: bool = False) -> tuple[int, int]:
    """Velger 1080p (eller 720p på lavminne-kort) som faktisk finnes i skjermens DRM-modi (HDMI/DP/eDP/DVI/VGA)."""
    default_w, default_h = (1280, 720) if low_mem else (1920, 1080)
    drm_root = Path("/sys/class/drm")
    if not drm_root.is_dir():
        return default_w, default_h

    preferred = ["1280x720", "1920x1080"] if low_mem else ["1920x1080", "1280x720"]
    for entry in _iter_physical_drm_connectors(drm_root):
        try:
            if (entry / "status").read_text(encoding="utf-8").strip() != "connected":
                continue
            modes = [m.strip() for m in (entry / "modes").read_text(encoding="utf-8").splitlines() if m.strip()]
        except OSError:
            continue
        if not modes:
            continue
        for cand in preferred:
            if cand in modes:
                w_s, h_s = cand.split("x", 1)
                return int(w_s), int(h_s)
        for m_str in modes:
            if "i" in m_str or "x" not in m_str:
                continue
            w_s, h_s = m_str.split("x", 1)
            if w_s.isdigit() and h_s.isdigit() and int(w_s) <= 1920:
                return int(w_s), int(h_s)
    return default_w, default_h


def _emit_json(obj: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def _run_receiver() -> int:
    if os.environ.get("WAYLAND_DISPLAY"):
        os.environ.setdefault("GST_PLUGIN_FEATURE_RANK", "kmssink:NONE,waylandsink:MAX")

    try:
        import gi  # type: ignore[import-not-found]

        gi.require_version("Gst", "1.0")
        gi.require_version("GstWebRTC", "1.0")
        gi.require_version("GstSdp", "1.0")
        from gi.repository import GLib, Gst, GstSdp, GstWebRTC  # type: ignore[import-not-found]
    except Exception as exc:
        _emit_json({"ok": False, "unavailable": True, "error": f"PyGObject/GStreamer WebRTC mangler: {exc}"})
        return 2

    Gst.init(None)

    if Gst.ElementFactory.find("webrtcbin") is None:
        _emit_json({"ok": False, "unavailable": True, "error": "GStreamer webrtcbin-plugin er ikke installert."})
        return 2
    if Gst.ElementFactory.find("nicesrc") is None:
        _emit_json({"ok": False, "unavailable": True, "error": "gstreamer1.0-nice (ICE/UDP) mangler."})
        return 2

    has_h264 = Gst.ElementFactory.find("avdec_h264") is not None or Gst.ElementFactory.find("openh264dec") is not None
    has_vp8 = Gst.ElementFactory.find("vp8dec") is not None or Gst.ElementFactory.find("avdec_vp8") is not None
    if not has_h264 and not has_vp8:
        _emit_json({"ok": False, "unavailable": True, "error": "Ingen H.264/VP8 GStreamer-dekoder funnet."})
        return 2

    # Les første JSON-kommando (offer) fra midio-hostd
    first_line = sys.stdin.readline()
    if not first_line:
        _emit_json({"ok": False, "unavailable": False, "error": "Ingen WebRTC-offer mottatt."})
        return 1
    try:
        req = json.loads(first_line)
    except json.JSONDecodeError as exc:
        _emit_json({"ok": False, "unavailable": False, "error": f"Ugyldig JSON-offer: {exc}"})
        return 1

    if str(req.get("cmd") or "") == "probe":
        _emit_json({"ok": True, "available": True, "h264": has_h264, "vp8": has_vp8})
        return 0

    offer_sdp_raw = str(req.get("sdp") or "").strip()
    if not offer_sdp_raw or "m=video" not in offer_sdp_raw:
        _emit_json({"ok": False, "unavailable": False, "error": "Ugyldig WebRTC SDP-offer."})
        return 1

    allowed_v = tuple(c for c, ok in (("H264", has_h264), ("VP8", has_vp8)) if ok)
    filtered_offer = filter_offer_sdp(offer_sdp_raw, allowed_video=allowed_v, allowed_audio=("OPUS",))
    init_vol = max(0, min(100, int(req.get("volume", 75))))
    init_muted = bool(req.get("muted", False))

    low_mem = _is_low_memory_board()
    out_w, out_h = _pick_hdmi_output_res(low_mem=low_mem)
    dec_threads = 2 if low_mem else 4

    loop = GLib.MainLoop()
    pipeline = Gst.Pipeline.new("midio-webrtc-cast")
    webrtc = Gst.ElementFactory.make("webrtcbin", "midio_webrtc")
    if pipeline is None or webrtc is None:
        _emit_json({"ok": False, "unavailable": True, "error": "Kunne ikke opprette GStreamer WebRTC-pipeline."})
        return 2

    try:
        webrtc.set_property("bundle-policy", GstWebRTC.WebRTCBundlePolicy.MAX_BUNDLE)
    except Exception:
        pass
    try:
        webrtc.set_property("latency", 25)
    except Exception:
        pass
    pipeline.add(webrtc)

    state: dict[str, Any] = {
        "answer_sent": False,
        "local_desc_set": False,
        "candidates": [],
        "audio_vol_elem": None,
        "video_freeze_elem": None,
        "video_pad": None,
        "current_muted": init_muted,
        "paused": False,
        "disconnect_timer_id": 0,
        "gather_timeout_id": 0,
        "video_linked": False,
        "audio_linked": False,
        "webrtc_hids": [],
        "bus_hid": 0,
    }

    bus = pipeline.get_bus()

    def _shutdown() -> bool:
        if state.get("shutting_down"):
            return False
        state["shutting_down"] = True
        try:
            signal.signal(signal.SIGALRM, lambda _s, _f: os._exit(0))
            signal.setitimer(signal.ITIMER_REAL, 0.45)
        except Exception:
            pass
        for hid in state.get("webrtc_hids", []):
            try:
                webrtc.disconnect(hid)
            except Exception:
                pass
        state["webrtc_hids"] = []
        if state.get("bus_hid"):
            try:
                bus.disconnect(state["bus_hid"])
            except Exception:
                pass
            state["bus_hid"] = 0
        try:
            bus.remove_signal_watch()
        except Exception:
            pass
        try:
            pipeline.set_state(Gst.State.NULL)
        except Exception:
            pass
        if loop.is_running():
            loop.quit()
        return False

    def _finish_answer() -> bool:
        if state["answer_sent"]:
            return False
        state["answer_sent"] = True
        if state["gather_timeout_id"]:
            try:
                GLib.source_remove(state["gather_timeout_id"])
            except Exception:
                pass
            state["gather_timeout_id"] = 0

        local_desc = webrtc.get_property("local-description")
        if local_desc is None or local_desc.sdp is None:
            _emit_json({"ok": False, "unavailable": False, "error": "Kunne ikke generere WebRTC-svar (SDP)."})
            GLib.idle_add(_shutdown)
            return False

        sdp_out = local_desc.sdp.as_text()
        sdp_out = inject_candidates_into_sdp(sdp_out, state["candidates"])
        _emit_json({"ok": True, "type": "answer", "sdp": sdp_out})
        return False

    def _on_ice_candidate(_elem: Any, mlineindex: int, candidate: str) -> None:
        if candidate:
            state["candidates"].append((int(mlineindex), str(candidate)))

    def _on_ice_gathering_notify(_elem: Any, _pspec: Any) -> None:
        g_state = webrtc.get_property("ice-gathering-state")
        if g_state == GstWebRTC.WebRTCICEGatheringState.COMPLETE:
            GLib.idle_add(lambda: (_finish_answer() if state["local_desc_set"] else False))

    def _on_ice_conn_notify(_elem: Any, _pspec: Any) -> None:
        c_state = webrtc.get_property("ice-connection-state")
        if c_state in (
            GstWebRTC.WebRTCICEConnectionState.CONNECTED,
            GstWebRTC.WebRTCICEConnectionState.COMPLETED,
        ):
            if state["disconnect_timer_id"]:
                try:
                    GLib.source_remove(state["disconnect_timer_id"])
                except Exception:
                    pass
                state["disconnect_timer_id"] = 0
        elif c_state in (
            GstWebRTC.WebRTCICEConnectionState.FAILED,
            GstWebRTC.WebRTCICEConnectionState.CLOSED,
        ):
            GLib.idle_add(_shutdown)
        elif c_state == GstWebRTC.WebRTCICEConnectionState.DISCONNECTED:
            if not state["disconnect_timer_id"]:
                state["disconnect_timer_id"] = GLib.timeout_add_seconds(6, _shutdown)

    has_vconvscale = Gst.ElementFactory.find("videoconvertscale") is not None
    has_valve = Gst.ElementFactory.find("valve") is not None
    has_waylandsink = Gst.ElementFactory.find("waylandsink") is not None

    def _build_video_sink_desc() -> str:
        if os.environ.get("WAYLAND_DISPLAY") and has_waylandsink:
            return "videoconvert ! video/x-raw,format=BGRx ! waylandsink fullscreen=true sync=false"
        if os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"):
            return "videoconvert ! autovideosink sync=false"
        if _is_hdmi_connected():
            if Path("/sys/module/vc4").is_dir():
                # IKKE lås pixel-aspect-ratio=1/1 i capsfilteret før kmssink: 4K DCI TV-er (4096x2160 i EDID)
                # rapporterer pixel-aspect-ratio=15/16 på alle modi og avviser 1/1 med not-negotiated (-4).
                # videoconvertscale add-borders=true tilpasser proporsjonene automatisk mot kmssink sin PAR.
                if has_vconvscale:
                    return (
                        f"videoconvertscale n-threads={dec_threads} method=bilinear add-borders=true "
                        f"! video/x-raw,width={out_w},height={out_h} "
                        f"! kmssink driver-name=vc4 force-modesetting=true can-scale=false sync=false"
                    )
                return (
                    f"videoconvert ! videoscale add-borders=true "
                    f"! video/x-raw,width={out_w},height={out_h},pixel-aspect-ratio=1/1 "
                    f"! videoconvert ! capsfilter caps=video/x-raw,width={out_w},height={out_h} "
                    f"! kmssink driver-name=vc4 force-modesetting=true can-scale=false sync=false"
                )
            if has_vconvscale:
                return (
                    f"videoconvertscale n-threads={dec_threads} method=bilinear add-borders=true "
                    f"! video/x-raw,width={out_w},height={out_h} "
                    f"! kmssink sync=false"
                )
            return "videoconvert ! kmssink sync=false"
        return "fakesink sync=false"

    def _request_keyframe(pad: Any) -> bool:
        if pad is None:
            return False
        try:
            ev = Gst.Event.new_custom(
                Gst.EventType.CUSTOM_UPSTREAM,
                Gst.Structure.new_empty("GstForceKeyUnit"),
            )
            pad.send_event(ev)
        except Exception:
            pass
        return False

    def _on_pad_added(_elem: Any, pad: Any) -> None:
        if pad.get_direction() != Gst.PadDirection.SRC:
            return
        caps = pad.get_current_caps() or pad.query_caps(None)
        if caps is None or caps.is_empty():
            return
        media, enc = _extract_rtp_caps_fields(caps)

        if media == "video" and not state["video_linked"]:
            valve_part = " ! valve name=midio_vfreeze drop=false" if has_valve else ""
            if enc == "H264":
                dec = (
                    f"rtph264depay request-keyframe=true wait-for-keyframe=true{valve_part} ! h264parse "
                    f"! avdec_h264 thread-type=slice max-threads={dec_threads} automatic-request-sync-points=true"
                    if Gst.ElementFactory.find("avdec_h264") is not None
                    else f"rtph264depay request-keyframe=true wait-for-keyframe=true{valve_part} ! h264parse ! openh264dec"
                )
            elif enc == "VP8":
                dec = (
                    f"rtpvp8depay wait-for-keyframe=true{valve_part} "
                    f"! vp8dec threads={dec_threads} automatic-request-sync-points=true"
                    if Gst.ElementFactory.find("vp8dec") is not None
                    else f"rtpvp8depay wait-for-keyframe=true{valve_part} ! avdec_vp8 thread-type=slice max-threads={dec_threads}"
                )
            else:
                return

            sink_desc = _build_video_sink_desc()
            bin_desc = f"{dec} ! queue max-size-buffers=1 leaky=downstream ! {sink_desc}"
            try:
                vbin = Gst.parse_bin_from_description(bin_desc, True)
            except Exception as exc:
                sys.stderr.write(f"Kunne ikke bygge WebRTC video-bin ({enc}): {exc}\n")
                return
            vfreeze_elem = vbin.get_by_name("midio_vfreeze")
            if vfreeze_elem is not None:
                vfreeze_elem.set_property("drop", bool(state["paused"]))
                state["video_freeze_elem"] = vfreeze_elem
            pipeline.add(vbin)
            vbin.sync_state_with_parent()
            sink_pad = vbin.get_static_pad("sink")
            if sink_pad is not None and pad.link(sink_pad) == Gst.PadLinkReturn.OK:
                state["video_linked"] = True
                state["video_pad"] = pad
                GLib.timeout_add(120, _request_keyframe, pad)
                GLib.timeout_add(650, _request_keyframe, pad)
            else:
                vbin.set_state(Gst.State.NULL)
                pipeline.remove(vbin)

        elif media == "audio" and enc == "OPUS" and not state["audio_linked"]:
            if Gst.ElementFactory.find("rtpopusdepay") is None or Gst.ElementFactory.find("opusdec") is None:
                return
            asink = "pipewiresink" if Gst.ElementFactory.find("pipewiresink") is not None else "autoaudiosink"
            abin_desc = (
                f"rtpopusdepay ! opusdec ! audioconvert ! audioresample "
                f"! queue max-size-buffers=3 leaky=downstream ! volume name=midio_vol ! {asink} sync=false"
            )
            try:
                abin = Gst.parse_bin_from_description(abin_desc, True)
            except Exception as exc:
                sys.stderr.write(f"Kunne ikke bygge WebRTC audio-bin: {exc}\n")
                return
            vol_elem = abin.get_by_name("midio_vol")
            if vol_elem is not None:
                vol_elem.set_property("volume", float(init_vol) / 100.0)
                vol_elem.set_property("mute", bool(state["current_muted"] or state["paused"]))
                state["audio_vol_elem"] = vol_elem
            pipeline.add(abin)
            abin.sync_state_with_parent()
            sink_pad = abin.get_static_pad("sink")
            if sink_pad is not None and pad.link(sink_pad) == Gst.PadLinkReturn.OK:
                state["audio_linked"] = True
            else:
                abin.set_state(Gst.State.NULL)
                pipeline.remove(abin)

    def _on_local_desc_set(_promise: Any, _user_data: Any) -> None:
        def _after_local() -> bool:
            state["local_desc_set"] = True
            g_state = webrtc.get_property("ice-gathering-state")
            if g_state == GstWebRTC.WebRTCICEGatheringState.COMPLETE:
                _finish_answer()
            else:
                state["gather_timeout_id"] = GLib.timeout_add(1200, _finish_answer)
            return False

        GLib.idle_add(_after_local)

    def _on_answer_created(promise: Any, _user_data: Any) -> None:
        reply = promise.get_reply()
        if reply is None or not reply.has_field("answer"):
            _emit_json({"ok": False, "unavailable": False, "error": "GStreamer create-answer ga tomt svar."})
            GLib.idle_add(_shutdown)
            return
        # VIKTIG: answer er lånt fra promise-reply og må sendes til set-local-description før callback returnerer!
        answer = reply.get_value("answer")
        local_p = Gst.Promise.new_with_change_func(_on_local_desc_set, None)
        webrtc.emit("set-local-description", answer, local_p)

    def _on_remote_desc_set(_promise: Any, _user_data: Any) -> None:
        def _create_ans() -> bool:
            # Sett transceivere til RECVONLY der støttet
            for idx in range(4):
                try:
                    tr = webrtc.emit("get-transceiver", idx)
                    if tr is None:
                        break
                    tr.set_property("direction", GstWebRTC.WebRTCRTPTransceiverDirection.RECVONLY)
                except Exception:
                    break
            ans_p = Gst.Promise.new_with_change_func(_on_answer_created, None)
            webrtc.emit("create-answer", None, ans_p)
            return False

        GLib.idle_add(_create_ans)

    state["webrtc_hids"] = [
        webrtc.connect("pad-added", _on_pad_added),
        webrtc.connect("on-ice-candidate", _on_ice_candidate),
        webrtc.connect("notify::ice-gathering-state", _on_ice_gathering_notify),
        webrtc.connect("notify::ice-connection-state", _on_ice_conn_notify),
    ]

    bus.add_signal_watch()

    def _on_bus_message(_bus: Any, msg: Any) -> None:
        if msg.type == Gst.MessageType.ERROR:
            err, dbg = msg.parse_error()
            sys.stderr.write(f"WebRTC GStreamer-feil: {err} ({dbg})\n")
            if not state["answer_sent"]:
                state["answer_sent"] = True
                _emit_json({"ok": False, "unavailable": False, "error": f"WebRTC-feil: {err}"})
            _shutdown()
        elif msg.type == Gst.MessageType.EOS:
            _shutdown()

    state["bus_hid"] = bus.connect("message", _on_bus_message)

    # Parse SDP-offer (støtter både GstSdp >= 1.20 og eldre API)
    try:
        if hasattr(GstSdp.SDPMessage, "new_from_text"):
            sdp_res, sdpmsg = GstSdp.SDPMessage.new_from_text(filtered_offer)
        else:
            sdp_res, sdpmsg = GstSdp.SDPMessage.new()
            if sdp_res == GstSdp.SDPResult.OK:
                sdp_res = GstSdp.sdp_message_parse_buffer(filtered_offer.encode("utf-8"), sdpmsg)
        if sdp_res != GstSdp.SDPResult.OK:
            _emit_json({"ok": False, "unavailable": False, "error": "Kunne ikke parse SDP-offer."})
            return 1
        offer_desc = GstWebRTC.WebRTCSessionDescription.new(GstWebRTC.WebRTCSDPType.OFFER, sdpmsg)
    except Exception as exc:
        _emit_json({"ok": False, "unavailable": False, "error": f"SDP-feil: {exc}"})
        return 1

    # Bakgrunnstråd for kontrollkommandoer (pause, volume, stop) fra midio-hostd over stdin
    def _stdin_ctrl_loop() -> None:
        while True:
            raw_ln = sys.stdin.readline()
            if not raw_ln:
                break
            ln = raw_ln.strip()
            if not ln:
                continue
            try:
                cmd_obj = json.loads(ln)
            except json.JSONDecodeError:
                continue
            cmd = str(cmd_obj.get("cmd") or "").lower()
            if cmd == "stop":
                GLib.idle_add(_shutdown)
                return
            if cmd == "pause":
                paused = bool(cmd_obj.get("paused", False))

                def _apply_pause(p: bool = paused) -> bool:
                    state["paused"] = p
                    vf = state.get("video_freeze_elem")
                    if vf is not None:
                        vf.set_property("drop", p)
                        if not p:
                            _request_keyframe(state.get("video_pad"))
                    else:
                        pipeline.set_state(Gst.State.PAUSED if p else Gst.State.PLAYING)
                    el = state.get("audio_vol_elem")
                    if el is not None:
                        el.set_property("mute", bool(p or state.get("current_muted", False)))
                    return False

                GLib.idle_add(_apply_pause)
            elif cmd == "volume":
                vol = max(0, min(100, int(cmd_obj.get("volume", 75))))
                muted = bool(cmd_obj.get("muted", False))

                def _apply_vol(v: int = vol, m: bool = muted) -> bool:
                    state["current_muted"] = m
                    el = state.get("audio_vol_elem")
                    if el is not None:
                        el.set_property("volume", float(v) / 100.0)
                        el.set_property("mute", bool(m or state.get("paused", False)))
                    return False

                GLib.idle_add(_apply_vol)
        # EOF på stdin betyr at hostd avsluttet økten
        GLib.idle_add(_shutdown)

    threading.Thread(target=_stdin_ctrl_loop, name="webrtc-stdin-ctrl", daemon=True).start()

    def _on_sig(_signum: int, _frame: Any) -> None:
        GLib.idle_add(_shutdown)

    signal.signal(signal.SIGTERM, _on_sig)
    signal.signal(signal.SIGINT, _on_sig)

    pipeline.set_state(Gst.State.PLAYING)

    def _kickoff_offer() -> bool:
        rem_p = Gst.Promise.new_with_change_func(_on_remote_desc_set, None)
        webrtc.emit("set-remote-description", offer_desc, rem_p)
        return False

    GLib.idle_add(_kickoff_offer)
    loop.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(_run_receiver())

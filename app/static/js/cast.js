/* Midio /cast – Dedikert 1-klikks møteromspresentasjon (Linux, Windows & Mac, 100 % 'self' CSP) */
(() => {
  "use strict";

  const csrfToken = document.querySelector('meta[name="csrf-token"]')?.getAttribute("content") || "";
  const root = document.getElementById("cast-app-root");
  let requirePin = root?.dataset.requirePin === "1";
  let activeStream = null;
  let activeRecorder = null;
  let activePeer = null;
  let castingActive = false;
  let frozen = false;
  let wakeLock = null;

  function tx(nb, en) {
    const lang = window.MidioI18n?.getLang ? window.MidioI18n.getLang() : (document.body.dataset.lang || "nb");
    return lang === "en" ? en : nb;
  }

  function showToast(msg, isError = false) {
    const banner = document.getElementById("toast-banner");
    if (!banner) return;
    banner.textContent = msg;
    banner.className = isError
      ? "pointer-events-none fixed right-4 top-4 z-[70] max-w-sm rounded-2xl border border-rose-400/60 bg-rose-950/95 px-4 py-3 text-sm font-semibold text-rose-100 shadow-2xl backdrop-blur-xl"
      : "pointer-events-none fixed right-4 top-4 z-[70] max-w-sm rounded-2xl border border-amber-400/40 bg-zinc-900/90 px-4 py-3 text-sm font-semibold text-zinc-50 shadow-2xl backdrop-blur-xl";
    clearTimeout(showToast._timer);
    showToast._timer = setTimeout(() => {
      banner.classList.add("hidden");
    }, 4200);
  }

  async function apiJson(url, method = "GET", body = null) {
    const opts = {
      method,
      credentials: "same-origin",
      headers: { "X-CSRF-Token": csrfToken },
    };
    if (body !== null) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    const resp = await fetch(url, opts);
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok || data.ok === false) {
      const err = new Error(data.error || `HTTP ${resp.status}`);
      err.code = data.error_code || "";
      err.status = resp.status;
      err.retryAfterSec = Number(data.retry_after_sec || 0);
      throw err;
    }
    return data;
  }

  let castLockTimer = null;

  function startCastLockoutCountdown(seconds) {
    const startBtn = document.getElementById("cast-start-btn");
    if (!startBtn) return;
    if (castLockTimer) {
      clearInterval(castLockTimer);
      castLockTimer = null;
    }
    const origText = startBtn.dataset.origLabel || startBtn.textContent || "";
    if (!startBtn.dataset.origLabel) startBtn.dataset.origLabel = origText;
    let rem = Math.max(0, Math.ceil(Number(seconds) || 0));
    if (rem <= 0) return;

    const tick = () => {
      if (rem <= 0) {
        clearInterval(castLockTimer);
        castLockTimer = null;
        startBtn.disabled = false;
        startBtn.textContent = startBtn.dataset.origLabel || origText;
        return;
      }
      startBtn.disabled = true;
      const m = Math.floor(rem / 60);
      const s = rem % 60;
      const waitTxt = m > 0 ? (s > 0 ? `${m}m ${s}s` : `${m}m`) : `${s}s`;
      startBtn.textContent = tx(`Sperret (${waitTxt})`, `Locked (${waitTxt})`);
      rem -= 1;
    };
    tick();
    castLockTimer = setInterval(tick, 1000);
  }

  async function requestWakeLock() {
    if (!("wakeLock" in navigator) || wakeLock) return;
    try {
      wakeLock = await navigator.wakeLock.request("screen");
      wakeLock.addEventListener("release", () => {
        wakeLock = null;
      });
    } catch (_err) {
      wakeLock = null;
    }
  }

  function releaseWakeLock() {
    if (!wakeLock) return;
    try {
      wakeLock.release().catch(() => {});
    } catch (_err) {
      // Ignorer
    }
    wakeLock = null;
  }

  function waitForIceGathering(pc, timeoutMs = 1200) {
    if (pc.iceGatheringState === "complete") return Promise.resolve();
    return new Promise((resolve) => {
      let done = false;
      const finish = () => {
        if (done) return;
        done = true;
        clearTimeout(timer);
        pc.removeEventListener("icegatheringstatechange", onState);
        resolve();
      };
      const onState = () => {
        if (pc.iceGatheringState === "complete") finish();
      };
      const timer = setTimeout(finish, timeoutMs);
      pc.addEventListener("icegatheringstatechange", onState);
    });
  }

  function waitForIceConnected(pc, timeoutMs = 4500) {
    const okStates = new Set(["connected", "completed"]);
    if (okStates.has(pc.iceConnectionState)) return Promise.resolve(true);
    return new Promise((resolve) => {
      let done = false;
      const finish = (ok) => {
        if (done) return;
        done = true;
        clearTimeout(timer);
        pc.removeEventListener("iceconnectionstatechange", onState);
        resolve(ok);
      };
      const onState = () => {
        if (okStates.has(pc.iceConnectionState)) finish(true);
        else if (pc.iceConnectionState === "failed" || pc.iceConnectionState === "closed") finish(false);
      };
      const timer = setTimeout(() => finish(okStates.has(pc.iceConnectionState)), timeoutMs);
      pc.addEventListener("iceconnectionstatechange", onState);
    });
  }

  async function tryStartWebRtcCast(stream, label, pinVal) {
    if (typeof RTCPeerConnection !== "function") {
      return { ok: false, fallback: true };
    }
    let pc = null;
    try {
      // Tom iceServers = 100 % lokalt LAN (ingen eksterne STUN/TURN-servere)
      pc = new RTCPeerConnection({ iceServers: [] });
      stream.getTracks().forEach((tr) => pc.addTrack(tr, stream));

      // Prioriter H.264 og VP8 (unngå tung VP9/AV1 på Raspberry Pi)
      try {
        const caps = typeof RTCRtpSender !== "undefined" && RTCRtpSender.getCapabilities
          ? RTCRtpSender.getCapabilities("video")
          : null;
        if (caps && Array.isArray(caps.codecs)) {
          const pref = [
            ...caps.codecs.filter((c) => /h264/i.test(c.mimeType)),
            ...caps.codecs.filter((c) => /vp8/i.test(c.mimeType)),
            ...caps.codecs.filter((c) => /rtx/i.test(c.mimeType)),
          ];
          if (pref.length) {
            pc.getTransceivers().forEach((t) => {
              if (t.sender?.track?.kind === "video" && typeof t.setCodecPreferences === "function") {
                t.setCodecPreferences(pref);
              }
            });
          }
        }
      } catch (_e) {}

      // Sett balansert sanntidsprofil (full FPS ved bevegelse + skarp 1080p tekst)
      try {
        for (const sender of pc.getSenders()) {
          if (sender.track && sender.track.kind === "video" && typeof sender.getParameters === "function") {
            const params = sender.getParameters();
            params.degradationPreference = "balanced";
            if (!params.encodings || !params.encodings.length) params.encodings = [{}];
            params.encodings[0].maxBitrate = 4_000_000;
            params.encodings[0].maxFramerate = 30;
            await sender.setParameters(params);
          }
        }
      } catch (_e) {}

      const offer = await pc.createOffer();
      await pc.setLocalDescription(offer);
      await waitForIceGathering(pc, 1200);

      let ans = null;
      try {
        ans = await apiJson("/api/player/tv/webrtc/offer", "POST", {
          sdp: pc.localDescription?.sdp || offer.sdp,
          type: "offer",
          label,
          pin: pinVal,
        });
      } catch (err) {
        pc.close();
        if (err.code === "invalid_room_pin" || err.status === 429 || err.status === 401) {
          throw err;
        }
        return { ok: false, fallback: true };
      }

      if (!ans || !ans.ok || !ans.sdp) {
        pc.close();
        return { ok: false, fallback: true };
      }

      await pc.setRemoteDescription({ type: "answer", sdp: ans.sdp });
      const connected = await waitForIceConnected(pc, 4500);
      if (!connected) {
        pc.close();
        apiJson("/api/player/tv/screencast/stop", "POST", {}).catch(() => {});
        return { ok: false, fallback: true };
      }

      return { ok: true, pc, status: ans.status };
    } catch (err) {
      if (pc) {
        try {
          pc.close();
        } catch (_e) {}
      }
      if (err && (err.code === "invalid_room_pin" || err.status === 429 || err.status === 401)) {
        throw err;
      }
      return { ok: false, fallback: true };
    }
  }

  function pickHardwareFriendlyMime(hasAudio) {
    // Prioriter strømmebar WebM (H.264 først, deretter VP8) for sanntids-HTTP til mpv uten moov-seek,
    // og utelat opus når brukeren deler skjerm uten lyd (viktig på Linux/Wayland og macOS).
    const candidates = hasAudio
      ? [
          "video/webm;codecs=h264,opus",
          "video/webm;codecs=avc1,opus",
          "video/webm;codecs=vp8,opus",
          "video/webm",
          "video/mp4;codecs=avc1",
        ]
      : [
          "video/webm;codecs=h264",
          "video/webm;codecs=avc1",
          "video/webm;codecs=vp8",
          "video/webm",
          "video/mp4;codecs=avc1",
        ];
    if (typeof MediaRecorder !== "undefined") {
      for (const cand of candidates) {
        if (MediaRecorder.isTypeSupported(cand)) {
          return cand;
        }
      }
    }
    return "";
  }

  function syncUiState() {
    document.getElementById("cast-idle-actions")?.classList.toggle("hidden", castingActive);
    document.getElementById("cast-live-controls")?.classList.toggle("hidden", !castingActive);
    const pinInput = document.getElementById("cast-pin-input");
    const nameInput = document.getElementById("cast-presenter-name");
    if (pinInput) pinInput.disabled = castingActive;
    if (nameInput) nameInput.disabled = castingActive;

    const freezeBtn = document.getElementById("cast-freeze-btn");
    const liveDot = document.getElementById("cast-live-dot");
    const statusTxt = document.getElementById("cast-live-status-text");
    if (freezeBtn) {
      freezeBtn.textContent = frozen
        ? tx("Fortsett visning", "Resume Live View")
        : tx("Frys bilde på TV", "Freeze Frame on TV");
    }
    if (liveDot) {
      liveDot.className = frozen
        ? "h-3 w-3 rounded-full bg-amber-400"
        : "h-3 w-3 rounded-full bg-emerald-400 animate-pulse";
    }
    if (statusTxt && castingActive) {
      statusTxt.textContent = frozen
        ? tx("Bildet er fryst på TV-en – du kan jobbe privat på skjermen din.", "Frame is frozen on TV – you can work privately on your laptop.")
        : tx("Direktestrømmer skjerm og lyd til TV og møteromshøyttalere...", "Streaming screen & audio live to TV and room speakers...");
    }
  }

  async function startPresentation(ev) {
    if (ev) ev.preventDefault();

    if (!navigator.mediaDevices || typeof navigator.mediaDevices.getDisplayMedia !== "function") {
      document.getElementById("cast-https-box")?.classList.remove("hidden");
      showToast(
        tx(
          "Bytt til https:// for å gi nettleseren tilgang til skjerm- og lydopptak.",
          "Switch to https:// to allow browser screen and audio capture."
        ),
        true
      );
      return;
    }

    const pinVal = (document.getElementById("cast-pin-input")?.value || "").trim();
    if (requirePin && !/^[0-9]{4}$/.test(pinVal)) {
      document.getElementById("cast-pin-input")?.focus();
      showToast(
        tx(
          "Skriv inn den 4-sifrede Rom-koden som vises på TV-skjermen.",
          "Enter the 4-digit Room PIN shown on the TV screen."
        ),
        true
      );
      return;
    }

    const presenter = (document.getElementById("cast-presenter-name")?.value || "").trim();
    const label = presenter
      ? tx(`Presentasjon: ${presenter}`, `Presentation: ${presenter}`)
      : tx("Møteromspresentasjon (Nettleser)", "Room Presentation (Browser)");

    let stream = null;
    const videoConstraints = {
      width: { ideal: 1920, max: 1920 },
      height: { ideal: 1080, max: 1080 },
      frameRate: { ideal: 25, max: 30 },
    };
    try {
      stream = await navigator.mediaDevices.getDisplayMedia({
        video: videoConstraints,
        audio: true,
      });
    } catch (capErr) {
      if (capErr && capErr.name !== "NotAllowedError" && capErr.name !== "AbortError") {
        try {
          stream = await navigator.mediaDevices.getDisplayMedia({
            video: videoConstraints,
            audio: false,
          });
        } catch (_fallbackErr) {
          showToast(tx("Skjermdeling ble avbrutt.", "Screen sharing was cancelled."), true);
          return;
        }
      } else {
        showToast(tx("Skjermdeling ble avbrutt.", "Screen sharing was cancelled."), true);
        return;
      }
    }

    // 1. Prøv sanntids LAN WebRTC først (~100–250 ms forsinkelse, null container-buffering)
    let rtcRes = { ok: false, fallback: true };
    try {
      rtcRes = await tryStartWebRtcCast(stream, label, pinVal);
    } catch (err) {
      stream.getTracks().forEach((t) => t.stop());
      if (err.code === "invalid_room_pin" || err.code === "room_pin_locked") {
        requirePin = true;
        document.getElementById("cast-pin-group")?.classList.remove("hidden");
        document.getElementById("cast-pin-input")?.focus();
      }
      if (err.retryAfterSec > 0) {
        startCastLockoutCountdown(err.retryAfterSec);
      }
      showToast(err.message, true);
      return;
    }

    if (rtcRes.ok && rtcRes.pc) {
      activeStream = stream;
      activePeer = rtcRes.pc;
      activeRecorder = null;
      castingActive = true;
      frozen = false;
      const codecBadge = document.getElementById("cast-codec-badge");
      if (codecBadge) codecBadge.textContent = "WebRTC Live";
      await requestWakeLock();
      syncUiState();

      rtcRes.pc.addEventListener("iceconnectionstatechange", () => {
        if (!castingActive || activePeer !== rtcRes.pc) return;
        const st = rtcRes.pc.iceConnectionState;
        if (st === "failed" || st === "closed") {
          showToast(tx("WebRTC-tilkoblingen til TV-en ble brutt.", "WebRTC connection to TV was lost."), true);
          stopPresentation(true);
        }
      });

      stream.getVideoTracks().forEach((tr) => {
        tr.addEventListener("ended", () => {
          if (castingActive) stopPresentation(true);
        });
      });

      showToast(tx("Sanntids WebRTC-presentasjon startet på TV!", "Real-time WebRTC presentation started on TV!"));
      return;
    }

    // 2. Automatisk reserve: MediaRecorder -> UNIX-socket/HTTP hvis WebRTC ikke er tilgjengelig
    try {
      await apiJson("/api/player/tv/screencast/start", "POST", {
        label,
        pin: pinVal,
      });
    } catch (err) {
      stream.getTracks().forEach((t) => t.stop());
      if (err.code === "invalid_room_pin" || err.code === "room_pin_locked") {
        requirePin = true;
        document.getElementById("cast-pin-group")?.classList.remove("hidden");
        document.getElementById("cast-pin-input")?.focus();
      }
      if (err.retryAfterSec > 0) {
        startCastLockoutCountdown(err.retryAfterSec);
      }
      showToast(err.message, true);
      return;
    }

    const hasAudio = stream.getAudioTracks().length > 0;
    const chosenMime = pickHardwareFriendlyMime(hasAudio);
    const codecBadge = document.getElementById("cast-codec-badge");
    if (codecBadge) {
      codecBadge.textContent = chosenMime.includes("h264") || chosenMime.includes("avc1") ? "H.264 Live" : "WebM Live";
    }

    let recorder = null;
    try {
      const recOpts = chosenMime
        ? { mimeType: chosenMime, videoBitsPerSecond: 2_200_000 }
        : { videoBitsPerSecond: 2_200_000 };
      try {
        recorder = new MediaRecorder(stream, recOpts);
      } catch (_mimeErr) {
        recorder = new MediaRecorder(stream);
      }
    } catch (recErr) {
      stream.getTracks().forEach((t) => t.stop());
      apiJson("/api/player/tv/screencast/stop", "POST", {}).catch(() => {});
      showToast(
        recErr?.message || tx("Nettleseren kunne ikke starte skjermopptak.", "Browser could not start screen recording."),
        true
      );
      return;
    }

    activeStream = stream;
    activeRecorder = recorder;
    castingActive = true;
    frozen = false;
    await requestWakeLock();
    syncUiState();

    const pendingBlobs = [];
    let uploading = false;
    const pumpUploads = async () => {
      if (uploading) return;
      uploading = true;
      try {
        while (castingActive && !frozen && pendingBlobs.length > 0) {
          const batch = [];
          let batchBytes = 0;
          while (pendingBlobs.length > 0 && (batch.length === 0 || batchBytes + pendingBlobs[0].size <= 2_200_000)) {
            const next = pendingBlobs.shift();
            batch.push(next);
            batchBytes += next.size;
          }
          const payload = batch.length === 1 ? batch[0] : new Blob(batch);
          try {
            const resp = await fetch("/api/player/tv/screencast/chunk", {
              method: "POST",
              headers: {
                "X-CSRF-Token": csrfToken,
                "Content-Type": "application/octet-stream",
              },
              body: payload,
              credentials: "same-origin",
            });
            if (!resp.ok && (resp.status === 409 || resp.status === 403)) {
              const errData = await resp.json().catch(() => ({}));
              showToast(
                errData.error || tx("Tilkoblingen til TV-mottakeren ble brutt.", "Connection to TV receiver was lost."),
                true
              );
              stopPresentation(false);
              return;
            }
          } catch (_netErr) {
            // Tolerer kort nettverksglipp
          }
        }
      } finally {
        uploading = false;
        if (castingActive && !frozen && pendingBlobs.length > 0) {
          pumpUploads();
        }
      }
    };

    recorder.ondataavailable = (chunkEv) => {
      if (!castingActive || frozen || !chunkEv.data || chunkEv.data.size === 0) return;
      pendingBlobs.push(chunkEv.data);
      pumpUploads();
    };

    stream.getVideoTracks().forEach((tr) => {
      tr.addEventListener("ended", () => {
        if (castingActive) stopPresentation(true);
      });
    });

    try {
      recorder.start(80);
    } catch (startErr) {
      await stopPresentation(true);
      showToast(
        startErr?.message || tx("Kunne ikke starte videostrømmen.", "Could not start video stream."),
        true
      );
      return;
    }
    showToast(tx("Presentasjon startet på TV!", "Presentation started on TV!"));
  }

  async function toggleFreezeFrame() {
    if (!castingActive) return;
    try {
      const res = await apiJson("/api/player/tv/control", "POST", { action: "toggle_pause" });
      frozen = Boolean(res.paused);
      if (activeStream) {
        activeStream.getAudioTracks().forEach((t) => {
          t.enabled = !frozen;
        });
      }
      syncUiState();
    } catch (err) {
      showToast(err.message, true);
    }
  }

  async function stopPresentation(notifyServer = true) {
    castingActive = false;
    frozen = false;
    releaseWakeLock();

    if (activePeer) {
      try {
        activePeer.close();
      } catch (_e) {
        // Stille
      }
      activePeer = null;
    }
    if (activeRecorder) {
      try {
        if (activeRecorder.state !== "inactive") activeRecorder.stop();
      } catch (_e) {
        // Stille
      }
      activeRecorder = null;
    }
    if (activeStream) {
      activeStream.getTracks().forEach((t) => t.stop());
      activeStream = null;
    }
    syncUiState();

    if (notifyServer) {
      try {
        await apiJson("/api/player/tv/screencast/stop", "POST", {});
        // Når økten stopper i møteromsmodus roteres PIN på TV-skjermen automatisk
        if (requirePin) {
          const pinEl = document.getElementById("cast-pin-input");
          if (pinEl) pinEl.value = "";
        }
        showToast(tx("Presentasjon avsluttet.", "Presentation ended."));
      } catch (_e) {
        // Stille
      }
    }
  }

  document.addEventListener("DOMContentLoaded", () => {
    if (window.location.protocol !== "https:" && window.location.hostname !== "localhost" && window.location.hostname !== "127.0.0.1") {
      document.getElementById("cast-https-box")?.classList.remove("hidden");
    }

    document.getElementById("cast-switch-https-btn")?.addEventListener("click", () => {
      const httpsPort = window.location.port === "8080" ? ":8443" : "";
      window.location.href = `https://${window.location.hostname}${httpsPort}${window.location.pathname}${window.location.search}`;
    });

    document.querySelectorAll("[data-set-lang]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const nextLang = btn.getAttribute("data-set-lang") || "nb";
        if (window.MidioI18n?.setLang) {
          window.MidioI18n.setLang(nextLang);
        }
        document.querySelectorAll("[data-set-lang]").forEach((b) => {
          const active = b.getAttribute("data-set-lang") === nextLang;
          b.className = active
            ? "rounded-xl bg-amber-500 px-2.5 py-1 text-xs font-extrabold text-zinc-950 shadow transition"
            : "rounded-xl px-2.5 py-1 text-xs font-extrabold text-zinc-400 transition hover:text-white";
        });
        syncUiState();
      });
    });

    document.getElementById("cast-start-form")?.addEventListener("submit", startPresentation);
    document.getElementById("cast-freeze-btn")?.addEventListener("click", toggleFreezeFrame);
    document.getElementById("cast-stop-btn")?.addEventListener("click", () => stopPresentation(true));
  });
})();

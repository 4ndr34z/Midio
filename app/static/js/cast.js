/* Midio /cast – Dedikert 1-klikks sanntids WebRTC møteromspresentasjon (Linux, Windows & Mac, 100 % 'self' CSP) */
(() => {
  "use strict";

  const PRESENTER_STORAGE_KEY = "midio_cast_presenter";
  const csrfToken = document.querySelector('meta[name="csrf-token"]')?.getAttribute("content") || "";
  const root = document.getElementById("cast-app-root");
  let requirePin = root?.dataset.requirePin === "1";
  let activeStream = null;
  let activePeer = null;
  let castingActive = false;
  let negotiating = false;
  let frozen = false;
  let wakeLock = null;
  let castSessionToken = "";
  let castLockTimer = null;
  let durationTimer = null;
  let castStartedAtMs = 0;
  let iceDisconnectGraceTimer = null;

  function dismissBootSplash() {
    if (window.MidioI18n?.dismissBootSplash) {
      window.MidioI18n.dismissBootSplash();
      return;
    }
    document.getElementById("midio-boot-splash")?.classList.add("is-hidden");
  }

  function tx(nb, en) {
    const lang = window.MidioI18n?.getLang ? window.MidioI18n.getLang() : (document.body.dataset.lang || "nb");
    return lang === "en" ? en : nb;
  }

  function showToast(msg, isError = false) {
    const banner = document.getElementById("toast-banner");
    if (!banner) return;
    banner.textContent = msg;
    banner.className = isError
      ? "pointer-events-none fixed left-1/2 z-[75] w-max max-w-[calc(100vw-2rem)] -translate-x-1/2 rounded-full border border-rose-400/60 bg-rose-950/95 px-4 py-2.5 text-center text-xs font-bold text-rose-100 shadow-2xl backdrop-blur-2xl sm:max-w-md sm:text-sm"
      : "pointer-events-none fixed left-1/2 z-[75] w-max max-w-[calc(100vw-2rem)] -translate-x-1/2 rounded-full border border-amber-400/45 bg-zinc-950/95 px-4 py-2.5 text-center text-xs font-bold text-zinc-50 shadow-2xl backdrop-blur-2xl sm:max-w-md sm:text-sm";
    clearTimeout(showToast._timer);
    showToast._timer = setTimeout(() => {
      banner.classList.add("hidden");
    }, 4800);
  }

  async function apiJson(url, method = "GET", body = null, extraOpts = {}) {
    const headers = { "X-CSRF-Token": csrfToken };
    if (castSessionToken) {
      headers["X-Cast-Session-Token"] = castSessionToken;
    }
    const opts = {
      method,
      credentials: "same-origin",
      headers,
      ...extraOpts,
    };
    if (body !== null) {
      opts.headers["Content-Type"] = "application/json";
      const payload = castSessionToken && typeof body === "object"
        ? { ...body, cast_session_token: castSessionToken }
        : body;
      opts.body = JSON.stringify(payload);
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

  function formatDurationMmSs(ms) {
    const totalSec = Math.max(0, Math.floor(ms / 1000));
    const mins = Math.floor(totalSec / 60);
    const secs = totalSec % 60;
    return `${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
  }

  function startDurationTimer() {
    stopDurationTimer();
    castStartedAtMs = Date.now();
    const badge = document.getElementById("cast-duration-badge");
    if (badge) badge.textContent = "00:00";
    durationTimer = setInterval(() => {
      if (!castingActive) return;
      const el = document.getElementById("cast-duration-badge");
      if (el) el.textContent = formatDurationMmSs(Date.now() - castStartedAtMs);
    }, 1000);
  }

  function stopDurationTimer() {
    if (durationTimer) {
      clearInterval(durationTimer);
      durationTimer = null;
    }
  }

  function setSubmitBusy(busy, customText = "") {
    const submitBtn = document.getElementById("cast-submit-btn");
    const lblEl = document.getElementById("cast-submit-btn-label") || submitBtn?.querySelector("span");
    if (!submitBtn) return;
    if (lblEl && !submitBtn.dataset.origLabel) {
      submitBtn.dataset.origLabel = (lblEl.textContent || "").trim();
    }
    submitBtn.disabled = Boolean(busy);
    submitBtn.classList.toggle("opacity-70", Boolean(busy));
    submitBtn.classList.toggle("cursor-not-allowed", Boolean(busy));
    if (lblEl) {
      lblEl.textContent = customText || submitBtn.dataset.origLabel || tx("Del skjerm og lyd nå", "Share Screen & Audio Now");
    }
  }

  function startCastLockoutCountdown(seconds) {
    const submitBtn = document.getElementById("cast-submit-btn");
    const pinInput = document.getElementById("cast-pin-input");
    if (!submitBtn) return;
    if (castLockTimer) {
      clearInterval(castLockTimer);
      castLockTimer = null;
    }
    let rem = Math.max(0, Math.ceil(Number(seconds) || 0));
    if (rem <= 0) return;

    const tick = () => {
      if (rem <= 0) {
        clearInterval(castLockTimer);
        castLockTimer = null;
        if (pinInput) pinInput.disabled = false;
        setSubmitBusy(false);
        return;
      }
      if (pinInput) pinInput.disabled = true;
      const m = Math.floor(rem / 60);
      const s = rem % 60;
      const waitTxt = m > 0 ? (s > 0 ? `${m}m ${s}s` : `${m}m`) : `${s}s`;
      setSubmitBusy(true, tx(`Sperret (${waitTxt})`, `Locked (${waitTxt})`));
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
    } catch (_err) {}
    wakeLock = null;
  }

  function isPeerConnected(pc) {
    if (!pc) return false;
    const iceOk = pc.iceConnectionState === "connected" || pc.iceConnectionState === "completed";
    const connOk = pc.connectionState === "connected";
    return iceOk || connOk;
  }

  function waitForIceGathering(pc, timeoutMs = 1800) {
    if (pc.iceGatheringState === "complete") return Promise.resolve();
    return new Promise((resolve) => {
      let done = false;
      const finish = () => {
        if (done) return;
        done = true;
        clearTimeout(timer);
        pc.removeEventListener("icegatheringstatechange", onState);
        pc.removeEventListener("icecandidate", onCandidate);
        resolve();
      };
      const onState = () => {
        if (pc.iceGatheringState === "complete") finish();
      };
      const onCandidate = (ev) => {
        if (!ev.candidate) finish();
      };
      const timer = setTimeout(finish, timeoutMs);
      pc.addEventListener("icegatheringstatechange", onState);
      pc.addEventListener("icecandidate", onCandidate);
    });
  }

  function waitForWebRtcConnected(pc, timeoutMs = 6500) {
    if (isPeerConnected(pc)) return Promise.resolve(true);
    return new Promise((resolve) => {
      let done = false;
      const finish = (ok) => {
        if (done) return;
        done = true;
        clearTimeout(timer);
        pc.removeEventListener("iceconnectionstatechange", onState);
        pc.removeEventListener("connectionstatechange", onState);
        resolve(ok);
      };
      const onState = () => {
        if (isPeerConnected(pc)) {
          finish(true);
          return;
        }
        if (
          pc.iceConnectionState === "failed" ||
          pc.iceConnectionState === "closed" ||
          pc.connectionState === "failed" ||
          pc.connectionState === "closed"
        ) {
          finish(false);
        }
      };
      const timer = setTimeout(() => finish(isPeerConnected(pc)), timeoutMs);
      pc.addEventListener("iceconnectionstatechange", onState);
      pc.addEventListener("connectionstatechange", onState);
    });
  }

  async function negotiateWebRtcCast(stream, label, pinVal) {
    if (typeof RTCPeerConnection !== "function") {
      throw new Error(
        tx(
          "Nettleseren støtter ikke sanntids WebRTC. Bruk oppdatert Chrome, Edge, Firefox eller Safari.",
          "Your browser does not support real-time WebRTC. Please use Chrome, Edge, Firefox, or Safari."
        )
      );
    }

    let pc = null;
    try {
      // Tom iceServers = 100 % direkte lokalt LAN / Møteroms-Wi-Fi uten eksterne STUN/TURN-servere
      pc = new RTCPeerConnection({ iceServers: [] });

      stream.getVideoTracks().forEach((vt) => {
        try {
          if ("contentHint" in vt) vt.contentHint = "detail";
        } catch (_e) {}
      });
      stream.getTracks().forEach((tr) => pc.addTrack(tr, stream));

      // Prioriter maskinvarevennlig H.264 først, deretter VP8 (unngå tung VP9/AV1 på Raspberry Pi)
      try {
        const caps = typeof RTCRtpSender !== "undefined" && RTCRtpSender.getCapabilities
          ? RTCRtpSender.getCapabilities("video")
          : null;
        if (caps && Array.isArray(caps.codecs)) {
          const pref = [
            ...caps.codecs.filter((c) => /video\/h264/i.test(c.mimeType)),
            ...caps.codecs.filter((c) => /video\/vp8/i.test(c.mimeType)),
            ...caps.codecs.filter((c) => /video\/rtx/i.test(c.mimeType)),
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

      // Balansert sanntidsprofil: skarp 1080p presentasjonstekst + jevn 30 fps video uten køoppbygging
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
      await waitForIceGathering(pc, 1800);

      const ans = await apiJson("/api/player/tv/webrtc/offer", "POST", {
        sdp: pc.localDescription?.sdp || offer.sdp,
        type: "offer",
        label,
        pin: pinVal,
      });

      if (!ans || !ans.ok || !ans.sdp) {
        throw new Error(tx("Mottok ugyldig WebRTC-svar fra TV-mottakeren.", "Received invalid WebRTC answer from TV receiver."));
      }

      castSessionToken = String(ans.cast_session_token || "");
      await pc.setRemoteDescription({ type: "answer", sdp: ans.sdp });

      const connected = await waitForWebRtcConnected(pc, 6500);
      if (!connected) {
        try {
          pc.close();
        } catch (_e) {}
        apiJson("/api/player/tv/screencast/stop", "POST", {}).catch(() => {});
        castSessionToken = "";
        throw new Error(
          tx(
            "Kunne ikke opprette direkte UDP-videokanal til TV-en på lokalnettet. Sjekk at enheten er på samme nettverk / Møteroms-Wi-Fi og at gjeste-Wi-Fi ikke blokkerer lokal UDP.",
            "Could not establish direct LAN UDP media path to the TV. Ensure your device is on the same network / Room Wi-Fi and client isolation does not block local UDP."
          )
        );
      }

      return { pc, status: ans.status };
    } catch (err) {
      if (pc) {
        try {
          pc.close();
        } catch (_e) {}
      }
      throw err;
    }
  }

  function syncUiState() {
    document.getElementById("cast-idle-actions")?.classList.toggle("hidden", castingActive);
    document.getElementById("cast-live-controls")?.classList.toggle("hidden", !castingActive);
    const pinInput = document.getElementById("cast-pin-input");
    const nameInput = document.getElementById("cast-presenter-name");
    if (pinInput && !castLockTimer) pinInput.disabled = castingActive || negotiating;
    if (nameInput) nameInput.disabled = castingActive || negotiating;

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
        : tx("Direktestrømmer skjerm og lyd i sanntid til TV-en...", "Streaming screen & audio live to the TV...");
    }
  }

  function isLikelyMobileDevice() {
    const ua = String(navigator.userAgent || "");
    if (/iPhone|iPad|iPod|Android/i.test(ua)) return true;
    if (/Macintosh/i.test(ua) && Number(navigator.maxTouchPoints || 0) > 1) return true;
    return false;
  }

  function updateCapabilityBanners() {
    const insecure =
      !window.isSecureContext &&
      window.location.protocol !== "https:" &&
      window.location.hostname !== "localhost" &&
      window.location.hostname !== "127.0.0.1";
    const hasDisplayMedia = Boolean(
      navigator.mediaDevices && typeof navigator.mediaDevices.getDisplayMedia === "function"
    );

    if (insecure) {
      document.getElementById("cast-https-box")?.classList.remove("hidden");
      document.getElementById("cast-mobile-guide-box")?.classList.add("hidden");
    } else if (!hasDisplayMedia || isLikelyMobileDevice()) {
      document.getElementById("cast-https-box")?.classList.add("hidden");
      if (!hasDisplayMedia) {
        document.getElementById("cast-mobile-guide-box")?.classList.remove("hidden");
      }
    }
  }

  async function startPresentation(ev) {
    if (ev) ev.preventDefault();
    if (castingActive || negotiating || castLockTimer) return;

    if (!navigator.mediaDevices || typeof navigator.mediaDevices.getDisplayMedia !== "function") {
      updateCapabilityBanners();
      if (!window.isSecureContext) {
        showToast(
          tx(
            "Bytt til https:// for å gi nettleseren tilgang til skjerm- og lydopptak.",
            "Switch to https:// to allow browser screen and audio capture."
          ),
          true
        );
      } else {
        document.getElementById("cast-mobile-guide-box")?.classList.remove("hidden");
        showToast(
          tx(
            "På mobil/nettbrett deler du skjerm direkte via AirPlay Skjermdublering (iOS) eller Cast (Android).",
            "On phone/tablet, share your screen directly via AirPlay Screen Mirroring (iOS) or Cast (Android)."
          ),
          true
        );
      }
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
    try {
      if (presenter) {
        window.localStorage.setItem(PRESENTER_STORAGE_KEY, presenter);
      } else {
        window.localStorage.removeItem(PRESENTER_STORAGE_KEY);
      }
    } catch (_e) {}

    const label = presenter
      ? tx(`Presentasjon: ${presenter}`, `Presentation: ${presenter}`)
      : tx("Møteromspresentasjon (Nettleser)", "Room Presentation (Browser)");

    let stream = null;
    const videoConstraints = {
      width: { ideal: 1920, max: 1920 },
      height: { ideal: 1080, max: 1080 },
      frameRate: { ideal: 30, max: 30 },
    };
    try {
      stream = await navigator.mediaDevices.getDisplayMedia({
        video: videoConstraints,
        audio: {
          echoCancellation: false,
          noiseSuppression: false,
          autoGainControl: false,
        },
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

    negotiating = true;
    setSubmitBusy(true, tx("Kobler til TV...", "Connecting to TV..."));
    syncUiState();

    try {
      const rtcRes = await negotiateWebRtcCast(stream, label, pinVal);
      negotiating = false;
      setSubmitBusy(false);

      activeStream = stream;
      activePeer = rtcRes.pc;
      castingActive = true;
      frozen = false;
      const hasAudio = stream.getAudioTracks().length > 0;
      const codecBadge = document.getElementById("cast-codec-badge");
      if (codecBadge) codecBadge.textContent = hasAudio ? "WebRTC + Lyd" : "WebRTC 1080p";
      startDurationTimer();
      await requestWakeLock();
      syncUiState();

      const handlePeerStateChange = () => {
        if (!castingActive || activePeer !== rtcRes.pc) return;
        const iceSt = rtcRes.pc.iceConnectionState;
        const connSt = rtcRes.pc.connectionState;

        if (iceSt === "connected" || iceSt === "completed" || connSt === "connected") {
          if (iceDisconnectGraceTimer) {
            clearTimeout(iceDisconnectGraceTimer);
            iceDisconnectGraceTimer = null;
          }
          return;
        }

        if (iceSt === "failed" || iceSt === "closed" || connSt === "failed" || connSt === "closed") {
          if (iceDisconnectGraceTimer) {
            clearTimeout(iceDisconnectGraceTimer);
            iceDisconnectGraceTimer = null;
          }
          showToast(tx("WebRTC-tilkoblingen til TV-en ble avsluttet.", "WebRTC connection to TV ended."), true);
          stopPresentation(true);
          return;
        }

        if ((iceSt === "disconnected" || connSt === "disconnected") && !iceDisconnectGraceTimer) {
          iceDisconnectGraceTimer = setTimeout(() => {
            iceDisconnectGraceTimer = null;
            if (!castingActive || activePeer !== rtcRes.pc) return;
            if (!isPeerConnected(rtcRes.pc)) {
              showToast(tx("Mistet nettverkskontakt med TV-en.", "Lost network connection to the TV."), true);
              stopPresentation(true);
            }
          }, 3800);
        }
      };

      rtcRes.pc.addEventListener("iceconnectionstatechange", handlePeerStateChange);
      rtcRes.pc.addEventListener("connectionstatechange", handlePeerStateChange);

      stream.getVideoTracks().forEach((tr) => {
        tr.addEventListener("ended", () => {
          if (castingActive) stopPresentation(true);
        });
      });

      showToast(tx("Sanntids WebRTC-presentasjon vises nå på TV!", "Real-time WebRTC presentation is now live on TV!"));
    } catch (err) {
      negotiating = false;
      setSubmitBusy(false);
      stream.getTracks().forEach((t) => t.stop());
      syncUiState();

      if (err && (err.code === "invalid_room_pin" || err.code === "room_pin_locked")) {
        requirePin = true;
        document.getElementById("cast-pin-group")?.classList.remove("hidden");
        document.getElementById("cast-pin-input")?.focus();
      }
      if (err && err.retryAfterSec > 0) {
        startCastLockoutCountdown(err.retryAfterSec);
      }
      showToast(err?.message || tx("Kunne ikke starte skjermdeling.", "Could not start screen sharing."), true);
    }
  }

  async function toggleFreezeFrame() {
    if (!castingActive) return;
    try {
      const res = await apiJson("/api/player/tv/control", "POST", { action: "toggle_pause" });
      frozen = Boolean(res.paused);
      if (activeStream) {
        // Deaktiver BÅDE video- og lydspor lokalt under frys så ingenting privat sendes over nettverket
        activeStream.getVideoTracks().forEach((t) => {
          t.enabled = !frozen;
        });
        activeStream.getAudioTracks().forEach((t) => {
          t.enabled = !frozen;
        });
      }
      syncUiState();
    } catch (err) {
      showToast(err.message, true);
    }
  }

  function sendKeepaliveStopOnUnload() {
    if (!castingActive && !castSessionToken) return;
    const tok = castSessionToken;
    castSessionToken = "";
    castingActive = false;
    try {
      const headers = {
        "Content-Type": "application/json",
        "X-CSRF-Token": csrfToken,
      };
      if (tok) headers["X-Cast-Session-Token"] = tok;
      fetch("/api/player/tv/screencast/stop", {
        method: "POST",
        credentials: "same-origin",
        keepalive: true,
        headers,
        body: JSON.stringify(tok ? { cast_session_token: tok } : {}),
      }).catch(() => {});
    } catch (_e) {}
  }

  async function stopPresentation(notifyServer = true) {
    const wasCasting = castingActive;
    castingActive = false;
    negotiating = false;
    frozen = false;
    if (iceDisconnectGraceTimer) {
      clearTimeout(iceDisconnectGraceTimer);
      iceDisconnectGraceTimer = null;
    }
    stopDurationTimer();
    releaseWakeLock();

    if (activePeer) {
      try {
        activePeer.close();
      } catch (_e) {}
      activePeer = null;
    }
    if (activeStream) {
      activeStream.getTracks().forEach((t) => t.stop());
      activeStream = null;
    }
    syncUiState();

    if (notifyServer && (wasCasting || castSessionToken)) {
      try {
        await apiJson("/api/player/tv/screencast/stop", "POST", {});
        if (requirePin) {
          const pinEl = document.getElementById("cast-pin-input");
          if (pinEl) pinEl.value = "";
        }
        showToast(tx("Presentasjon avsluttet.", "Presentation ended."));
      } catch (_e) {
        // Stille
      } finally {
        castSessionToken = "";
      }
    } else {
      castSessionToken = "";
    }
  }

  window.addEventListener("pagehide", () => {
    if (castingActive) {
      sendKeepaliveStopOnUnload();
      if (activePeer) {
        try {
          activePeer.close();
        } catch (_e) {}
        activePeer = null;
      }
      if (activeStream) {
        activeStream.getTracks().forEach((t) => t.stop());
        activeStream = null;
      }
    }
  });

  document.addEventListener("DOMContentLoaded", () => {
    // Fjern ?pin=XXXX fra adressefeltet så bokmerke / gjenåpning av fanen ikke sender utløpt PIN
    try {
      const curUrl = new URL(window.location.href);
      if (curUrl.searchParams.has("pin")) {
        const qpPin = (curUrl.searchParams.get("pin") || "").trim();
        const pinEl = document.getElementById("cast-pin-input");
        if (pinEl && !pinEl.value && /^[0-9]{4}$/.test(qpPin)) {
          pinEl.value = qpPin;
        }
        curUrl.searchParams.delete("pin");
        const cleanSearch = curUrl.searchParams.toString();
        const cleanHref = `${curUrl.pathname}${cleanSearch ? `?${cleanSearch}` : ""}${curUrl.hash}`;
        window.history.replaceState({}, "", cleanHref);
      }
    } catch (_e) {}

    // Gjenopprett sist brukte presentatørnavn fra localStorage
    try {
      const savedName = (window.localStorage.getItem(PRESENTER_STORAGE_KEY) || "").trim();
      const nameEl = document.getElementById("cast-presenter-name");
      if (savedName && nameEl && !nameEl.value) {
        nameEl.value = savedName.slice(0, 60);
      }
    } catch (_e) {}

    updateCapabilityBanners();

    document.getElementById("cast-switch-https-btn")?.addEventListener("click", () => {
      const httpsPort = window.location.port === "8080" ? ":8443" : "";
      window.location.href = `https://${window.location.hostname}${httpsPort}${window.location.pathname}${window.location.search}`;
    });

    window.addEventListener("midio:langchange", () => {
      syncUiState();
    });

    document.getElementById("cast-start-form")?.addEventListener("submit", startPresentation);
    document.getElementById("cast-freeze-btn")?.addEventListener("click", toggleFreezeFrame);
    document.getElementById("cast-stop-btn")?.addEventListener("click", () => stopPresentation(true));

    window.requestAnimationFrame(() => {
      setTimeout(dismissBootSplash, 140);
    });
  });
})();

/* Midio /cast – Dedikert 1-klikks møteromspresentasjon (Linux, Windows & Mac, 100 % 'self' CSP) */
(() => {
  "use strict";

  const csrfToken = document.querySelector('meta[name="csrf-token"]')?.getAttribute("content") || "";
  const root = document.getElementById("cast-app-root");
  let requirePin = root?.dataset.requirePin === "1";
  let activeStream = null;
  let activeRecorder = null;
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
      throw err;
    }
    return data;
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
      frameRate: { ideal: 30, max: 30 },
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

    try {
      await apiJson("/api/player/tv/screencast/start", "POST", {
        label,
        pin: pinVal,
      });
    } catch (err) {
      stream.getTracks().forEach((t) => t.stop());
      if (err.code === "invalid_room_pin") {
        requirePin = true;
        document.getElementById("cast-pin-group")?.classList.remove("hidden");
        document.getElementById("cast-pin-input")?.focus();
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
        ? { mimeType: chosenMime, videoBitsPerSecond: 3_500_000 }
        : { videoBitsPerSecond: 3_500_000 };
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

    let uploadChain = Promise.resolve();
    recorder.ondataavailable = (chunkEv) => {
      if (!castingActive || frozen || !chunkEv.data || chunkEv.data.size === 0) return;
      const blob = chunkEv.data;
      uploadChain = uploadChain.then(async () => {
        if (!castingActive || frozen) return;
        try {
          const resp = await fetch("/api/player/tv/screencast/chunk", {
            method: "POST",
            headers: {
              "X-CSRF-Token": csrfToken,
              "Content-Type": "application/octet-stream",
            },
            body: blob,
            credentials: "same-origin",
          });
          if (!resp.ok && (resp.status === 409 || resp.status === 403)) {
            const errData = await resp.json().catch(() => ({}));
            showToast(
              errData.error || tx("Tilkoblingen til TV-mottakeren ble brutt.", "Connection to TV receiver was lost."),
              true
            );
            stopPresentation(false);
          }
        } catch (_netErr) {
          // Tolerer kort nettverksglipp
        }
      });
    };

    stream.getVideoTracks().forEach((tr) => {
      tr.addEventListener("ended", () => {
        if (castingActive) stopPresentation(true);
      });
    });

    try {
      recorder.start(200);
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
